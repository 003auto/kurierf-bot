# -*- coding: utf-8 -*-
"""
Telegram-бот «Курьер РФ» — независимый сервис подбора курьерских вакансий.
Стек: aiogram 3.x (async, long polling) + SQLite.

Сценарий:
    /start (с меткой рекламы) → приветствие и меню →
    короткая анкета (4 вопроса кнопками) →
    кнопка «Отправить анкету менеджеру»: открывает личку менеджера,
    где анкета уже вписана в поле сообщения — остаётся нажать «Отправить».

Аналитика:
    старт по метке → анкета заполнена в боте → отправил анкету в личку менеджера
    (личка считается через Telegram Business, бот подключается к аккаунту менеджера).

Запуск:
    pip install -r requirements.txt
    export BOT_TOKEN="123456:ABC..." HR_USERNAME="manager_nick"
    python bot.py
"""

import asyncio
import html
import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone, timedelta
from urllib.parse import quote

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import (
    TelegramForbiddenError,
    TelegramBadRequest,
    TelegramRetryAfter,
)
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart, Command, CommandObject
from aiogram.types import (
    BusinessConnection,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardRemove,
)

# ─────────────────────────── КОНФИГ ───────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
# Ник специалиста по подбору (без @) — для кнопки «Связаться со специалистом».
HR_USERNAME = os.getenv("HR_USERNAME", "").lstrip("@")
# Дублировать готовые анкеты в чат/группу (ID). Пусто = не дублировать
# (анкета и так приходит менеджеру в личку от самого соискателя).
LEADS_CHAT_ID = os.getenv("LEADS_CHAT_ID", "").strip()
# Ссылка на политику обработки персональных данных. Пусто = кнопка скрыта.
PRIVACY_URL = os.getenv("PRIVACY_URL", "").strip()
# Сайт сервиса. Пусто = кнопка скрыта.
SITE_URL = os.getenv("SITE_URL", "").strip()

# Кто может смотреть /stats и делать /broadcast (Telegram ID через запятую).
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
# Старый JSON со статистикой — только для разовой миграции в SQLite.
DATA_FILE = os.getenv("DATA_FILE", "stats.json")
# База SQLite. Держите её на Railway Volume, иначе данные сбрасываются при передеплое.
DB_FILE = os.getenv("DB_FILE") or (os.path.splitext(DATA_FILE)[0] + ".db")

BRAND = "Курьер РФ"
SLOGAN = "Твой город. Твой график. Твой выбор."

# ─────────────────────────── ТЕКСТЫ ───────────────────────────
INCOME_NOTE = (
    "ℹ️ Доход и условия зависят от работодателя, региона, графика "
    "и количества выполненных заказов."
)

WELCOME_TEXT = (
    "🚚 <b>КУРЬЕР РФ</b>\n\n"
    "👋 Добро пожаловать в «Курьер РФ»!\n\n"
    "Мы помогаем находить работу и подработку в сфере курьерской доставки по России.\n\n"
    "📝 Ответьте на 4 коротких вопроса — и отправьте готовую анкету менеджеру "
    "в один клик. Он подберёт подходящие вакансии в вашем городе.\n\n"
    "✅ Подбор вакансий бесплатный.\n\n"
    f"<i>{SLOGAN}</i>"
)

ABOUT_TEXT = (
    "ℹ️ <b>О «Курьер РФ»</b>\n\n"
    "«Курьер РФ» — независимый сервис подбора курьерских вакансий по России.\n\n"
    "Мы помогаем соискателям находить подходящие предложения в сфере доставки "
    "с учётом города, опыта, графика и желаемого дохода.\n\n"
    "Наша задача — сделать поиск работы простым и удобным.\n\n"
    "<b>Как это работает:</b>\n"
    "1. Вы отвечаете на 4 коротких вопроса в боте.\n"
    "2. Отправляете готовую анкету менеджеру в личку — одной кнопкой.\n"
    "3. Менеджер подбирает актуальные вакансии в вашем городе и отвечает вам.\n\n"
    "<i>«Курьер РФ» не является курьерской службой: мы помогаем найти работу "
    "у работодателей в сфере доставки. Подбор вакансий для соискателей бесплатный.</i>"
)

TERMS_TEXT = (
    "📋 <b>Условия работы</b>\n\n"
    "Конкретные условия определяет работодатель — специалист расскажет о них при подборе.\n\n"
    "• <b>График:</b> подработка или постоянная работа — подбираем под ваши пожелания.\n"
    "• <b>Доход:</b> зависит от работодателя, региона, графика и количества "
    "выполненных заказов. Мы не гарантируем трудоустройство или определённый заработок.\n"
    "• <b>Оформление:</b> по условиям конкретного работодателя.\n"
    "• <b>Возраст:</b> требования определяются работодателем и законодательством.\n"
    "• <b>Опыт:</b> есть вакансии и для тех, кто без опыта.\n\n"
    "🔒 На этапе анкеты мы не запрашиваем паспортные данные, банковские реквизиты "
    "и фото документов.\n\n"
    "✅ Подбор вакансий для соискателей бесплатный."
)

DIRECTIONS_TEXT = (
    "🧭 <b>Направления работы</b>\n\n"
    "Подбираем вакансии по четырём направлениям. Выберите, чтобы узнать подробнее:\n\n"
    f"<i>{INCOME_NOTE}</i>"
)

DIRECTIONS = [
    {
        "btn": "🚶 Пеший курьер",
        "text": (
            "🚶 <b>Пеший курьер</b>\n\n"
            "Доставка заказов пешком в пределах района: документы, посылки, "
            "продукты, готовая еда.\n\n"
            "<b>Кому подходит:</b> студентам, тем, кто без опыта, и тем, "
            "кто ищет подработку рядом с домом.\n"
            "<b>Что понадобится:</b> смартфон, ответственность, пунктуальность.\n"
            "<b>Транспорт:</b> не нужен."
        ),
    },
    {
        "btn": "🚴 Велокурьер",
        "text": (
            "🚴 <b>Велокурьер</b>\n\n"
            "Доставка на велосипеде или электросамокате по ближним и средним маршрутам.\n\n"
            "<b>Кому подходит:</b> тем, кто любит движение и хочет успевать больше заказов.\n"
            "<b>Что понадобится:</b> смартфон, велосипед или самокат.\n"
            "<b>Транспорт:</b> свой или арендный — зависит от работодателя."
        ),
    },
    {
        "btn": "🏍 Мотокурьер",
        "text": (
            "🏍 <b>Мотокурьер</b>\n\n"
            "Доставка на мотоцикле, скутере или мопеде по городу, в том числе "
            "по более длинным маршрутам.\n\n"
            "<b>Кому подходит:</b> тем, у кого есть мототранспорт и опыт вождения.\n"
            "<b>Что понадобится:</b> водительское удостоверение нужной категории "
            "(по требованиям работодателя)."
        ),
    },
    {
        "btn": "🚗 Автокурьер",
        "text": (
            "🚗 <b>Автокурьер</b>\n\n"
            "Доставка на автомобиле по городу и области: документы, посылки, "
            "крупные заказы.\n\n"
            "<b>Кому подходит:</b> водителям, которые хотят работать в доставке.\n"
            "<b>Что понадобится:</b> водительское удостоверение категории B; "
            "собственный автомобиль — если этого требует работодатель."
        ),
    },
]

PD_NOTE = (
    "🔒 <i>Отвечая на вопросы, вы соглашаетесь на обработку ответов в целях подбора "
    "вакансий. Паспорт, банковские данные и фото документов мы не запрашиваем. "
    "Удалить данные: /delete_data</i>"
)

READY_TEXT = (
    "✅ <b>Анкета готова!</b>\n\n"
    "{form}\n\n"
    "👇 Нажмите «📨 Отправить анкету менеджеру» — откроется чат с менеджером, "
    "анкета уже будет вписана в сообщение. Останется только нажать «Отправить» ➤\n\n"
    "Менеджер подберёт подходящие вакансии в вашем городе и ответит вам."
)

# ─────────────────────────── АНКЕТА ───────────────────────────
# Только главное: остальное менеджер уточнит в переписке.
# city_text — ввод города вручную (подшаг city).
STEP_ORDER = ["city", "age", "format", "schedule"]

QUESTIONS = {
    "city": "В каком городе вы ищете работу?",
    "city_text": "Напишите название вашего города сообщением.",
    "age": ("Сколько вам лет?\n\n<i>Возрастные требования определяются условиями "
            "работодателя и законодательством.</i>"),
    "format": "Какой формат работы вам интересен?",
    "schedule": "Какой график вам подходит?",
}

OPTIONS = {
    "city": ["Москва", "Санкт-Петербург", "Екатеринбург", "Новосибирск",
             "Казань", "Нижний Новгород", "Краснодар", "✏️ Другой город"],
    "age": ["16–17", "18–25", "26–35", "36–45", "46 и старше"],
    "format": ["🚶 Пеший", "🚴 Вело", "🏍 Мото", "🚗 Авто", "🤔 Пока не знаю"],
    "schedule": ["Подработка", "Постоянная работа", "Пока не решил(а)"],
}
CITY_OTHER = len(OPTIONS["city"]) - 1

FIELD_LABELS = [
    ("city", "🏙 Город"),
    ("age", "🎂 Возраст"),
    ("format", "🚚 Формат"),
    ("schedule", "🕐 График"),
]

# Подписи шагов для статистики (где люди бросают анкету)
STEP_SHORT = {
    "city": "місто", "city_text": "місто", "age": "вік",
    "format": "формат", "schedule": "графік",
}


# ─────────────────────────── БАЗА ДАННЫХ ───────────────────────────
# users         — все, кто стартовал бота / писал HR / заполнял анкету. База для рассылки.
#                 started=1      — нажимал Start (боту можно писать)
#                 wrote_hr=1     — писал в личку специалиста (исключается из рассылки)
#                 lead_counted=1 — уже засчитан как лид лички (дедуп счётчиков)
#                 form_counted=1 — уже засчитан как анкета (дедуп счётчиков)
# total_counts  — счётчики за всё время {source: starts, forms, leads}
# daily_counts  — счётчики по дням (MSK)
# forms         — анкеты в процессе заполнения (шаг + ответы), переживают перезапуск бота
# applications  — отправленные анкеты (одна на пользователя, повторная перезаписывает)
# leads         — карточки лички (кто написал специалисту, первое сообщение, ответ)
# lead_msgs     — до 3 сообщений пользователя ПОСЛЕ первого ответа специалиста
# meta          — служебное: hr_id, флаг миграции и т.п.

NO_SOURCE = "(без ссылки)"
MSK = timezone(timedelta(hours=3))  # трафик РФ → сутки по Москве
MAX_REPLIES = 3
BOT_USERNAME = ""  # заполняется при запуске (нужно для ссылок «Детальніше»)

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS users (
    user_id      INTEGER PRIMARY KEY,
    source       TEXT    NOT NULL,
    started      INTEGER NOT NULL DEFAULT 0,
    wrote_hr     INTEGER NOT NULL DEFAULT 0,
    lead_counted INTEGER NOT NULL DEFAULT 0,
    form_counted INTEGER NOT NULL DEFAULT 0,
    first_seen   TEXT,
    last_start   TEXT
);
CREATE TABLE IF NOT EXISTS total_counts (
    source TEXT PRIMARY KEY,
    starts INTEGER NOT NULL DEFAULT 0,
    forms  INTEGER NOT NULL DEFAULT 0,
    leads  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS daily_counts (
    day    TEXT NOT NULL,
    source TEXT NOT NULL,
    starts INTEGER NOT NULL DEFAULT 0,
    forms  INTEGER NOT NULL DEFAULT 0,
    leads  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, source)
);
CREATE TABLE IF NOT EXISTS forms (
    user_id    INTEGER PRIMARY KEY,
    step       TEXT NOT NULL,
    data       TEXT NOT NULL DEFAULT '{}',
    consent_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS applications (
    user_id    INTEGER PRIMARY KEY,
    name       TEXT,
    username   TEXT,
    source     TEXT,
    data       TEXT NOT NULL,
    consent_at TEXT,
    created_at TEXT,
    day        TEXT,
    updated_at TEXT,
    repeat     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS leads (
    user_id       INTEGER PRIMARY KEY,
    name          TEXT,
    username      TEXT,
    source        TEXT,
    phone         TEXT,
    first_at      TEXT,
    first_day     TEXT,
    first_text    TEXT,
    hr_replied_at TEXT,
    repeat        INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS lead_msgs (
    user_id INTEGER NOT NULL,
    n       INTEGER NOT NULL,
    text    TEXT,
    at      TEXT,
    PRIMARY KEY (user_id, n)
);
CREATE INDEX IF NOT EXISTS idx_leads_day ON leads(first_day);
CREATE INDEX IF NOT EXISTS idx_apps_day ON applications(day);
"""

_DB: sqlite3.Connection = None  # type: ignore


def _now() -> datetime:
    return datetime.now(MSK)


def _today() -> str:
    return _now().strftime("%Y-%m-%d")


def meta_get(key: str, default=None):
    row = _DB.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def meta_set(key: str, value):
    _DB.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, None if value is None else str(value)),
    )


def _bump_total(source: str, starts: int = 0, forms: int = 0, leads: int = 0):
    _DB.execute(
        "INSERT INTO total_counts(source, starts, forms, leads) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(source) DO UPDATE SET starts=starts+excluded.starts, "
        "forms=forms+excluded.forms, leads=leads+excluded.leads",
        (source, starts, forms, leads),
    )


def _bump_day(day: str, source: str, starts: int = 0, forms: int = 0, leads: int = 0):
    _DB.execute(
        "INSERT INTO daily_counts(day, source, starts, forms, leads) VALUES(?, ?, ?, ?, ?) "
        "ON CONFLICT(day, source) DO UPDATE SET starts=starts+excluded.starts, "
        "forms=forms+excluded.forms, leads=leads+excluded.leads",
        (day, source, starts, forms, leads),
    )


def _ensure_column(table: str, col: str, ddl: str):
    cols = {r["name"] for r in _DB.execute(f"PRAGMA table_info({table})")}
    if col not in cols:
        _DB.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def db_init(path: str = None):
    global _DB
    path = path or DB_FILE
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    _DB = sqlite3.connect(path)
    _DB.row_factory = sqlite3.Row
    _DB.execute("PRAGMA journal_mode=WAL")
    _DB.executescript(SCHEMA)
    # Колонки, которых не было в базах предыдущих версий
    _ensure_column("leads", "repeat", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column("users", "form_counted", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column("total_counts", "forms", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column("daily_counts", "forms", "INTEGER NOT NULL DEFAULT 0")
    _DB.commit()
    _migrate_json()


def _migrate_json():
    """Разовый перенос старого stats.json в SQLite (если файл есть).
    JSON не удаляется и не перезаписывается."""
    if meta_get("json_migrated"):
        return
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            old = json.load(f)
    except FileNotFoundError:
        with _DB:
            meta_set("json_migrated", "no_file")
        logging.info("Старого %s нет — миграция не нужна.", DATA_FILE)
        return
    except (json.JSONDecodeError, OSError) as e:
        logging.error("Не удалось прочитать %s, миграция пропущена: %s", DATA_FILE, e)
        return

    user_source = old.get("user_source") or {}
    counted = {str(u) for u in (old.get("counted") or [])}
    today_date = old.get("today_date") or ""

    with _DB:
        for src, n in (old.get("starts") or {}).items():
            _bump_total(src, starts=int(n))
        for src, n in (old.get("leads") or {}).items():
            _bump_total(src, leads=int(n))
        if today_date:
            for src, n in (old.get("today_starts") or {}).items():
                _bump_day(today_date, src, starts=int(n))
            for src, n in (old.get("today_leads") or {}).items():
                _bump_day(today_date, src, leads=int(n))
        for uid, src in user_source.items():
            c = 1 if str(uid) in counted else 0
            _DB.execute(
                "INSERT OR IGNORE INTO users(user_id, source, started, wrote_hr, lead_counted) "
                "VALUES(?, ?, 1, ?, ?)",
                (int(uid), src or NO_SOURCE, c, c),
            )
        for uid in counted - set(map(str, user_source)):
            _DB.execute(
                "INSERT OR IGNORE INTO users(user_id, source, started, wrote_hr, lead_counted) "
                "VALUES(?, ?, 0, 1, 1)",
                (int(uid), NO_SOURCE),
            )
        if old.get("hr_id"):
            meta_set("hr_id", old["hr_id"])
            meta_set("hr_connected", 1)
        meta_set("json_migrated", _now().isoformat(timespec="seconds"))

    logging.info("Миграция %s → %s: пользователей %d.", DATA_FILE, DB_FILE, len(user_source))


# ───────────── трекинг стартов ─────────────
def track_start(user_id: int, source: str):
    now = _now()
    at = now.isoformat(timespec="seconds")
    with _DB:
        _bump_total(source, starts=1)
        _bump_day(now.strftime("%Y-%m-%d"), source, starts=1)
        # last-touch: новая метка перезаписывает старую,
        # но голый /start без метки не затирает уже известный источник
        _DB.execute(
            "INSERT INTO users(user_id, source, started, first_seen, last_start) "
            "VALUES(?, ?, 1, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "source = CASE WHEN excluded.source != ? OR users.source = ? "
            "              THEN excluded.source ELSE users.source END, "
            "started = 1, last_start = excluded.last_start",
            (user_id, source, at, at, NO_SOURCE, NO_SOURCE),
        )


# ───────────── анкета: черновик в БД ─────────────
def form_get(uid: int):
    row = _DB.execute("SELECT * FROM forms WHERE user_id=?", (uid,)).fetchone()
    if row is None:
        return None
    try:
        data = json.loads(row["data"] or "{}")
    except json.JSONDecodeError:
        data = {}
    return {"step": row["step"], "data": data, "consent_at": row["consent_at"]}


def form_save(uid: int, step: str, data: dict, consent_at: str = None):
    """Сохраняет шаг и ответы. consent_at=None — оставить прежнее согласие."""
    with _DB:
        _DB.execute(
            "INSERT INTO forms(user_id, step, data, consent_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET step=excluded.step, data=excluded.data, "
            "consent_at=COALESCE(excluded.consent_at, forms.consent_at), "
            "updated_at=excluded.updated_at",
            (uid, step, json.dumps(data, ensure_ascii=False), consent_at,
             _now().isoformat(timespec="seconds")),
        )


def form_delete(uid: int):
    with _DB:
        _DB.execute("DELETE FROM forms WHERE user_id=?", (uid,))


def submit_application(uid: int, username: str = None, full_name: str = None):
    """Переносит анкету из черновика в applications и считает её в статистике.
    Возвращает (строка applications, is_update) или (None, False),
    если анкеты нет / она не дозаполнена."""
    form = form_get(uid)
    if not form or not all(form["data"].get(k) for k, _ in FIELD_LABELS):
        return None, False
    now = _now()
    at = now.isoformat(timespec="seconds")
    day = now.strftime("%Y-%m-%d")
    data = form["data"]
    with _DB:
        user = _DB.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
        source = user["source"] if user is not None else NO_SOURCE
        existing = _DB.execute("SELECT * FROM applications WHERE user_id=?", (uid,)).fetchone()
        payload = json.dumps(data, ensure_ascii=False)
        if existing is not None:
            # Повторная отправка — обновляем ответы, в счётчики не добавляем
            _DB.execute(
                "UPDATE applications SET name=?, username=?, data=?, consent_at=?, "
                "updated_at=? WHERE user_id=?",
                (full_name, username, payload, form["consent_at"], at, uid),
            )
        else:
            repeat = 1 if (user is not None and user["form_counted"]) else 0
            _DB.execute(
                "INSERT INTO applications(user_id, name, username, source, data, consent_at, "
                "created_at, day, updated_at, repeat) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (uid, full_name, username, source, payload, form["consent_at"],
                 at, day, at, repeat),
            )
            _DB.execute(
                "INSERT INTO users(user_id, source, started, form_counted, first_seen) "
                "VALUES(?, ?, 0, 1, ?) ON CONFLICT(user_id) DO UPDATE SET form_counted=1",
                (uid, source, at),
            )
            if not repeat:
                _bump_total(source, forms=1)
            _bump_day(day, source, forms=1)
            logging.info("Новая анкета: id=%s source=%s", uid, source)
        _DB.execute("DELETE FROM forms WHERE user_id=?", (uid,))
    app = _DB.execute("SELECT * FROM applications WHERE user_id=?", (uid,)).fetchone()
    return app, existing is not None


def delete_user_data(uid: int):
    """Отзыв согласия: удаляем анкету, черновик и карточку лички.
    Обезличенные счётчики статистики остаются."""
    with _DB:
        _DB.execute("DELETE FROM forms WHERE user_id=?", (uid,))
        _DB.execute("DELETE FROM applications WHERE user_id=?", (uid,))
        _DB.execute("DELETE FROM lead_msgs WHERE user_id=?", (uid,))
        _DB.execute("DELETE FROM leads WHERE user_id=?", (uid,))


# ───────────── трекинг лички специалиста (Telegram Business) ─────────────
_PHONE_RE = re.compile(r"\+?\d[\d\s\-()]{8,18}\d")


def _find_phone(text: str):
    for m in _PHONE_RE.finditer(text or ""):
        raw = m.group().strip()
        digits = re.sub(r"\D", "", raw)
        if (
            (len(digits) == 11 and digits[0] in "78")
            or (len(digits) == 10 and digits[0] == "9")
            or (raw.startswith("+") and 11 <= len(digits) <= 13)
        ):
            return raw
    return None


def _describe(m: Message) -> str:
    """Текст сообщения или метка для нетекстового."""
    if m.text:
        return m.text
    cap = f" {m.caption}" if m.caption else ""
    if m.voice:
        return "[голосове]"
    if m.video_note:
        return "[відеоповідомлення]"
    if m.photo:
        return "[фото]" + cap
    if m.video:
        return "[відео]" + cap
    if m.animation:
        return "[GIF]" + cap
    if m.audio:
        return "[аудіо]" + cap
    if m.document:
        return "[файл]" + cap
    if m.sticker:
        return f"[стікер {m.sticker.emoji or ''}]".replace(" ]", "]")
    if m.contact:
        return f"[контакт] {m.contact.phone_number}"
    if m.location:
        return "[локація]"
    return "[повідомлення]"


def handle_user_message(m: Message, now: datetime = None):
    """Сообщение пользователя в личку специалиста."""
    now = now or _now()
    uid = m.from_user.id
    at = now.isoformat(timespec="seconds")
    day = now.strftime("%Y-%m-%d")
    text = _describe(m)
    phone = m.contact.phone_number if m.contact else _find_phone(m.text or m.caption or "")
    name = m.from_user.full_name
    username = m.from_user.username

    with _DB:
        user = _DB.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
        lead = _DB.execute("SELECT * FROM leads WHERE user_id=?", (uid,)).fetchone()

        if lead is None:
            # repeat=1 — человек уже писал раньше (до сброса статистики).
            # Карточку и дневной счётчик даём, в «за всё время» повторно не добавляем.
            repeat = 1 if (user is not None and user["lead_counted"]) else 0
            source = user["source"] if user is not None else NO_SOURCE
            _DB.execute(
                "INSERT INTO leads(user_id, name, username, source, phone, "
                "first_at, first_day, first_text, repeat) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (uid, name, username, source, phone, at, day, text, repeat),
            )
            _DB.execute(
                "INSERT INTO users(user_id, source, started, wrote_hr, lead_counted, first_seen) "
                "VALUES(?, ?, 0, 1, 1, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET wrote_hr=1, lead_counted=1",
                (uid, source, at),
            )
            if not repeat:
                _bump_total(source, leads=1)
            _bump_day(day, source, leads=1)
            logging.info("%s лид: id=%s source=%s",
                         "Повторный" if repeat else "Новый", uid, source)
            return

        _DB.execute(
            "UPDATE leads SET name=?, username=?, phone=COALESCE(phone, ?) WHERE user_id=?",
            (name, username, phone, uid),
        )
        if lead["hr_replied_at"]:
            n = _DB.execute(
                "SELECT COUNT(*) AS c FROM lead_msgs WHERE user_id=?", (uid,)
            ).fetchone()["c"]
            if n < MAX_REPLIES:
                _DB.execute(
                    "INSERT INTO lead_msgs(user_id, n, text, at) VALUES(?, ?, ?, ?)",
                    (uid, n + 1, text, at),
                )


def handle_hr_message(chat_id: int, now: datetime = None):
    """Сообщение специалиста в чате с пользователем — фиксируем первый ответ."""
    at = (now or _now()).isoformat(timespec="seconds")
    with _DB:
        _DB.execute(
            "UPDATE leads SET hr_replied_at=? WHERE user_id=? AND hr_replied_at IS NULL",
            (at, chat_id),
        )


def broadcast_recipients() -> list:
    """Стартовали бота, но не писали специалисту в личку."""
    rows = _DB.execute(
        "SELECT user_id FROM users WHERE started=1 AND wrote_hr=0"
    ).fetchall()
    return [r["user_id"] for r in rows]


def reset_stats(scope: str):
    """scope='all' — обнулить статистику, анкеты и карточки; 'today' — только сегодняшнее.
    База для рассылки (users), черновики анкет и подключение HR НЕ трогаются."""
    with _DB:
        if scope == "all":
            _DB.execute("DELETE FROM total_counts")
            _DB.execute("DELETE FROM daily_counts")
            _DB.execute("DELETE FROM lead_msgs")
            _DB.execute("DELETE FROM leads")
            _DB.execute("DELETE FROM applications")
            _DB.execute("UPDATE users SET lead_counted=0, form_counted=0")
        else:
            day = _today()
            _DB.execute("DELETE FROM daily_counts WHERE day=?", (day,))
            _DB.execute(
                "DELETE FROM lead_msgs WHERE user_id IN "
                "(SELECT user_id FROM leads WHERE first_day=?)", (day,)
            )
            _DB.execute("DELETE FROM leads WHERE first_day=?", (day,))
            _DB.execute("DELETE FROM applications WHERE day=?", (day,))


# ─────────────────────────── ВЫВОД СТАТИСТИКИ (для админа) ───────────────────────────
PAGE_LIMIT = 3800  # лимит Telegram 4096, оставляем запас
IND1 = " " * 3
IND2 = " " * 8


def _cr(base: int, part: int) -> str:
    return f"{part / base * 100:.0f}%" if base else "—"


def _counts(s: int, f: int, l: int) -> str:
    return f"старт {s} · анкета {f} ({_cr(s, f)}) · личка {l} ({_cr(s, l)})"


def _short(text: str, n: int = 50) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _hm(at: str, base_day: str = None) -> str:
    dt = datetime.fromisoformat(at)
    if base_day and dt.strftime("%Y-%m-%d") != base_day:
        return dt.strftime("%d.%m %H:%M")
    return dt.strftime("%H:%M")


def _day_label(day: str) -> str:
    d = datetime.strptime(day, "%Y-%m-%d").date()
    today = _now().date()
    dm = d.strftime("%d.%m")
    if d == today:
        return f"Сьогодні, {dm}"
    if d == today - timedelta(days=1):
        return f"Вчора, {dm}"
    return d.strftime("%d.%m.%Y")


def _sort_sources(rows):
    # rows: (source, starts, forms, leads)
    return sorted(rows, key=lambda r: (r[0] == NO_SOURCE, -r[1], -r[2], -r[3], r[0]))


def _app_data(app) -> dict:
    try:
        return json.loads(app["data"] or "{}") if app is not None else {}
    except json.JSONDecodeError:
        return {}


def _person_segment(uid: int, app, lead, msgs) -> str:
    d = _app_data(app)
    name = html.escape((app["name"] if app is not None else None)
                       or (lead["name"] if lead is not None else None) or "Без імені")
    link = f"https://t.me/{BOT_USERNAME}?start=lead_{uid}"
    marks = (" 📝" if app is not None else "") + (" 💬" if lead is not None else "")
    if (app is not None and app["repeat"]) or (lead is not None and lead["repeat"]):
        marks += " 🔁"
    lines = [f'{IND1}👤 {name}{marks} · <a href="{link}">🔍 Детальніше</a>']
    if app is not None:
        lines.append(f"{IND2}📝 {html.escape(_short(d.get('city', ''), 25))} · "
                     f"{html.escape(d.get('format', ''))}")
    if lead is None:
        lines.append(f"{IND2}💬 анкету менеджеру ще не відправив")
    elif not lead["hr_replied_at"]:
        lines.append(f"{IND2}⏳ менеджер ще не відповів")
    elif not msgs:
        lines.append(f"{IND2}↩️ менеджер відповів, юзер ще не писав")
    else:
        for i, mm in enumerate(msgs, 1):
            lines.append(f"{IND2}{i}. {html.escape(_short(mm['text']))}")
    return "\n".join(lines)


def _paginate(header: str, blocks: list) -> list:
    """blocks: [[title, seg, seg, ...], ...]. Блок метки не разрывается,
    если помещается на страницу; иначе делится по людям."""
    pages, cur = [], []
    base = len(header) + 2
    cur_len = base

    for block in blocks:
        btxt = "\n".join(block)
        if cur and cur_len + len(btxt) + 2 > PAGE_LIMIT:
            pages.append(cur)
            cur, cur_len = [], base
        if base + len(btxt) > PAGE_LIMIT:
            title, part = block[0], [block[0]]
            for seg in block[1:]:
                if len(part) > 1 and base + len("\n".join(part + [seg])) > PAGE_LIMIT:
                    pages.append(["\n".join(part)])
                    part = [title + " <i>(продовження)</i>"]
                part.append(seg)
            cur, cur_len = ["\n".join(part)], base + len("\n".join(part))
            continue
        cur.append(btxt)
        cur_len += len(btxt) + 2

    if cur or not pages:
        pages.append(cur)
    return pages


def render_day(day: str, page: int = 0):
    rows = _DB.execute(
        "SELECT source, starts, forms, leads FROM daily_counts "
        "WHERE day=? AND (starts>0 OR forms>0 OR leads>0)", (day,)
    ).fetchall()
    stats = {r["source"]: (r["starts"], r["forms"], r["leads"]) for r in rows}

    leads = {r["user_id"]: r for r in _DB.execute(
        "SELECT * FROM leads WHERE first_day=? ORDER BY first_at", (day,))}
    apps = {r["user_id"]: r for r in _DB.execute(
        "SELECT * FROM applications WHERE day=? ORDER BY created_at", (day,))}

    # Люди дня, сгруппированные по метке, в порядке первого действия
    people = {}
    for uid in set(leads) | set(apps):
        ld, ap = leads.get(uid), apps.get(uid)
        src = (ap["source"] if ap is not None else ld["source"]) or NO_SOURCE
        t = min(x for x in [ld["first_at"] if ld is not None else None,
                            ap["created_at"] if ap is not None else None] if x)
        people.setdefault(src, []).append((t, uid))
        stats.setdefault(src, (0, 0, 0))

    tot = [sum(v[i] for v in stats.values()) for i in range(3)]

    header_lines = [f"📅 <b>{_day_label(day)} (МСК)</b>"]
    if not meta_get("hr_connected"):
        header_lines.append("⚠️ HR Business не підключений — личка не рахується")
    header_lines.append(f"📊 <b>Разом:</b> {_counts(*tot)}")
    header = "\n".join(header_lines)

    blocks = []
    ordered = _sort_sources([(src, *v) for src, v in stats.items()])
    for src, s, f, l in ordered:
        block = [f"🏷 <code>{html.escape(src)}</code> — {_counts(s, f, l)}"]
        for _, uid in sorted(people.get(src, [])):
            msgs = _DB.execute(
                "SELECT * FROM lead_msgs WHERE user_id=? ORDER BY n", (uid,)
            ).fetchall()
            block.append(_person_segment(uid, apps.get(uid), leads.get(uid), msgs))
        blocks.append(block)

    pages = _paginate(header, blocks)
    page = max(0, min(page, len(pages) - 1))
    body = "\n\n".join(pages[page]) if pages[page] else "Даних за цей день немає."
    pager = f"\n\n<i>Сторінка {page + 1}/{len(pages)}</i>" if len(pages) > 1 else ""
    legend = "\n\n<i>📝 анкета · 💬 написав у особисті · 🔁 вже був раніше</i>"
    text = f"{header}\n\n{body}{pager}{legend}"

    kb = []
    if len(pages) > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="◀️", callback_data=f"st:d:{day}:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{len(pages)}", callback_data="st:noop"))
        if page < len(pages) - 1:
            nav.append(InlineKeyboardButton(text="▶️", callback_data=f"st:d:{day}:{page + 1}"))
        kb.append(nav)

    d = datetime.strptime(day, "%Y-%m-%d").date()
    first_row = _DB.execute("SELECT MIN(day) AS d FROM daily_counts").fetchone()
    first_day = first_row["d"] if first_row and first_row["d"] else None
    day_nav = []
    if first_day and day > first_day:
        prev = (d - timedelta(days=1)).strftime("%Y-%m-%d")
        day_nav.append(InlineKeyboardButton(
            text=f"◀️ {(d - timedelta(days=1)).strftime('%d.%m')}",
            callback_data=f"st:d:{prev}:0"))
    if day < _today():
        nxt = (d + timedelta(days=1)).strftime("%Y-%m-%d")
        day_nav.append(InlineKeyboardButton(
            text=f"{(d + timedelta(days=1)).strftime('%d.%m')} ▶️",
            callback_data=f"st:d:{nxt}:0"))
    if day_nav:
        kb.append(day_nav)

    kb.append([
        InlineKeyboardButton(text="📅 За день ✓" if day == _today() else "📅 Сьогодні",
                             callback_data=f"st:d:{_today()}:0"),
        InlineKeyboardButton(text="🗓 За весь час", callback_data="st:a"),
    ])
    return text, InlineKeyboardMarkup(inline_keyboard=kb)


def render_all():
    rows = _DB.execute(
        "SELECT source, starts, forms, leads FROM total_counts "
        "WHERE starts>0 OR forms>0 OR leads>0"
    ).fetchall()
    ordered = _sort_sources([(r["source"], r["starts"], r["forms"], r["leads"]) for r in rows])
    tot = [sum(r[i] for r in ordered) for i in (1, 2, 3)]
    hr_ok = "✅ підключений" if meta_get("hr_connected") else "❌ не підключений (личка не рахується)"

    lines = [
        "🗓 <b>За весь час</b>",
        f"HR Business: {hr_ok}",
        f"📊 <b>Разом:</b> {_counts(*tot)}",
        "",
    ]
    if ordered:
        for src, s, f, l in ordered:
            lines.append(f"🏷 <code>{html.escape(src)}</code> — {_counts(s, f, l)}")
    else:
        lines.append("Поки немає даних.")

    # Где бросают анкету
    drafts = _DB.execute("SELECT step, COUNT(*) AS c FROM forms GROUP BY step").fetchall()
    if drafts:
        order = ["city", "city_text", "age", "format", "schedule"]
        agg = {}
        for r in drafts:
            k = STEP_SHORT.get(r["step"], r["step"])
            agg[k] = agg.get(k, 0) + r["c"]
        seen, parts = set(), []
        for st in order:
            k = STEP_SHORT.get(st, st)
            if k in agg and k not in seen:
                parts.append(f"{k} {agg[k]}")
                seen.add(k)
        lines += ["", f"🧩 Незавершені анкети (крок, де зупинились): {' · '.join(parts)}"]

    lines += ["", f"📣 База для розсилки: <b>{len(broadcast_recipients())}</b> "
                  f"(стартували, але не писали в особисті)"]
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3990] + "\n…"
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📅 За день", callback_data=f"st:d:{_today()}:0"),
        InlineKeyboardButton(text="🗓 За весь час ✓", callback_data="st:a"),
    ]])
    return text, kb


def application_lines(app) -> list:
    d = _app_data(app)
    return [f"{label}: {html.escape(str(d.get(key) or '—'))}" for key, label in FIELD_LABELS]


def render_lead_card(user_id: int):
    """Карточка человека: анкета + переписка в личке специалиста."""
    app = _DB.execute("SELECT * FROM applications WHERE user_id=?", (user_id,)).fetchone()
    ld = _DB.execute("SELECT * FROM leads WHERE user_id=?", (user_id,)).fetchone()
    if app is None and ld is None:
        return None
    msgs = _DB.execute(
        "SELECT * FROM lead_msgs WHERE user_id=? ORDER BY n", (user_id,)
    ).fetchall()
    d = _app_data(app)
    name = html.escape((app["name"] if app is not None else None)
                       or (ld["name"] if ld is not None else None) or "Без імені")
    uname = (ld["username"] if ld is not None else None) or (app["username"] if app is not None else None)
    chat_link = f"https://t.me/{uname}" if uname else f"tg://user?id={user_id}"
    source = (app["source"] if app is not None else ld["source"]) or NO_SOURCE

    lines = [
        f"👤 <b>{name}</b>" + (f" (@{html.escape(uname)})" if uname else " (без ніка)"),
        f'🔗 <a href="{chat_link}">Відкрити чат</a> · ID <code>{user_id}</code>',
        f"🏷 Мітка: <code>{html.escape(source)}</code>",
        "",
    ]
    if app is not None:
        lines.append(f"📝 <b>Анкета</b> ({_hm(app['updated_at'] or app['created_at'])}, "
                     f"{datetime.fromisoformat(app['created_at']).strftime('%d.%m')}):")
        lines += application_lines(app)
        if app["consent_at"]:
            lines.append(f"🔒 Почав відповідати (згода на обробку ПД): "
                         f"{datetime.fromisoformat(app['consent_at']).strftime('%d.%m.%Y %H:%M')}")
        if app["repeat"]:
            lines.append("🔁 Анкету вже заповнював раніше — у «За весь час» повторно не враховано")
        lines.append("")
    else:
        lines += ["📝 Анкету не заповнював", ""]

    if ld is not None:
        base_day = ld["first_day"]
        lines.append(f"📞 Телефон з листування: "
                     f"{html.escape(ld['phone']) if ld['phone'] else 'не вказано'}")
        if ld["repeat"]:
            lines.append("🔁 Вже писав раніше — у «За весь час» повторно не враховано")
        lines += [
            f"💬 Перше повідомлення в особисті ({_hm(ld['first_at'])}, "
            f"{datetime.fromisoformat(ld['first_at']).strftime('%d.%m')}):",
            f"«{html.escape(_short(ld['first_text'], 600))}»",
            "",
        ]
        if ld["hr_replied_at"]:
            lines.append(f"↩️ Менеджер відповів: {_hm(ld['hr_replied_at'], base_day)}")
            lines.append("")
            lines.append("<b>Повідомлення після відповіді:</b>")
            for i in range(1, MAX_REPLIES + 1):
                mm = next((x for x in msgs if x["n"] == i), None)
                if mm:
                    lines.append(f"{i}. ({_hm(mm['at'], base_day)}) "
                                 f"{html.escape(_short(mm['text'], 900))}")
                else:
                    lines.append(f"{i}. — очікуємо")
        else:
            lines.append("⏳ Менеджер ще не відповів")
    else:
        lines.append("💬 Анкету менеджеру в особисті ще не відправив")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Закрити", callback_data="lc:close")],
    ])
    return "\n".join(lines), kb


# ─────────────────────────── КЛАВИАТУРЫ ───────────────────────────
def hr_url(prefill: str) -> str:
    # safe='' — кодируем АБСОЛЮТНО все символы (включая / ( ) ),
    # иначе Telegram ломает резолв username и выдаёт «пользователь не существует»
    return f"https://t.me/{HR_USERNAME}?text={quote(prefill, safe='')}"


def btn_specialist(prefill: str = None) -> InlineKeyboardButton:
    prefill = prefill or "Здравствуйте! Хочу подобрать курьерскую вакансию."
    return InlineKeyboardButton(text="💬 Связаться со специалистом", url=hr_url(prefill))


def btn_home() -> InlineKeyboardButton:
    return InlineKeyboardButton(text="🏠 В меню", callback_data="m:home")


def kb_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Подобрать вакансию", callback_data="m:form")],
        [InlineKeyboardButton(text="🧭 Направления работы", callback_data="m:dirs")],
        [InlineKeyboardButton(text="📋 Условия работы", callback_data="m:terms")],
        [InlineKeyboardButton(text="ℹ️ О компании", callback_data="m:about")],
        [btn_specialist()],
    ])


def kb_back_menu(extra: list = None) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="📝 Подобрать вакансию", callback_data="m:form")]]
    rows += extra or []
    rows.append([btn_home()])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_about() -> InlineKeyboardMarkup:
    extra = []
    if SITE_URL:
        extra.append([InlineKeyboardButton(text="🌐 Наш сайт", url=SITE_URL)])
    if PRIVACY_URL:
        extra.append([InlineKeyboardButton(text="📄 Политика обработки данных", url=PRIVACY_URL)])
    return kb_back_menu(extra)


def kb_directions() -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=d["btn"], callback_data=f"m:dir:{i}")]
            for i, d in enumerate(DIRECTIONS)]
    rows.append([InlineKeyboardButton(text="📝 Подобрать вакансию", callback_data="m:form")])
    rows.append([btn_home()])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_direction_detail() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Подобрать вакансию", callback_data="m:form")],
        [InlineKeyboardButton(text="⬅️ К направлениям", callback_data="m:dirs")],
        [btn_home()],
    ])


def kb_ready(form_text: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📨 Отправить анкету менеджеру", url=hr_url(form_text))],
        [InlineKeyboardButton(text="✏️ Изменить ответы", callback_data="f:restart")],
        [btn_home()],
    ])


# ─────────────────────────── ЭКРАНЫ АНКЕТЫ ───────────────────────────
def _progress(step: str) -> str:
    base = "city" if step == "city_text" else step
    i = STEP_ORDER.index(base) + 1
    return f"<i>Вопрос {i} из {len(STEP_ORDER)}</i>\n\n"


def _prev_step(step: str):
    if step == "city_text":
        return "city"
    i = STEP_ORDER.index(step)
    return STEP_ORDER[i - 1] if i > 0 else None


def _next_step(step: str):
    """Следующий шаг или None, если анкета заполнена."""
    if step == "city_text":
        return "age"
    i = STEP_ORDER.index(step)
    return STEP_ORDER[i + 1] if i + 1 < len(STEP_ORDER) else None


def render_step(step: str):
    """Текст и inline-клавиатура шага."""
    rows = []
    if step in OPTIONS:
        opts = OPTIONS[step]
        two = all(len(o) <= 18 for o in opts)
        btns = [InlineKeyboardButton(text=o, callback_data=f"f:a:{step}:{i}")
                for i, o in enumerate(opts)]
        rows += [btns[i:i + 2] for i in range(0, len(btns), 2)] if two else [[b] for b in btns]
    nav = []
    if _prev_step(step):
        nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data="f:back"))
    nav.append(InlineKeyboardButton(text="✖️ Отменить", callback_data="f:cancel"))
    rows.append(nav)
    if step == "city" and PRIVACY_URL:
        rows.append([InlineKeyboardButton(text="📄 Политика обработки данных", url=PRIVACY_URL)])
    text = _progress(step) + QUESTIONS[step]
    if step == "city":
        text += "\n\n" + PD_NOTE
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def _plain(v: str) -> str:
    """Убирает эмодзи в начале варианта ответа («🚗 Авто» → «Авто»)."""
    return re.sub(r"^[^\wА-Яа-яЁё]+", "", v or "").strip()


def form_message(data: dict) -> str:
    """Готовое первое сообщение менеджеру (вписывается в поле ввода)."""
    lines = ["Здравствуйте! Хочу подобрать курьерскую вакансию.", "", "Анкета:"]
    lines += [f"{label.split(' ', 1)[1]}: {_plain(str(data.get(key) or '—'))}"
              for key, label in FIELD_LABELS]
    return "\n".join(lines)


def form_preview(data: dict) -> str:
    return "\n".join(f"{label}: {html.escape(str(data.get(key) or '—'))}"
                     for key, label in FIELD_LABELS)


# ─────────────────────────── ХЕНДЛЕРЫ ───────────────────────────
dp = Dispatcher()


def _is_admin(uid: int) -> bool:
    return bool(ADMIN_IDS) and uid in ADMIN_IDS


async def safe_edit(call: CallbackQuery, text: str, kb=None):
    try:
        await call.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    except TelegramBadRequest:
        # «message is not modified» или сообщение слишком старое — шлём новое
        try:
            await call.message.answer(text, reply_markup=kb, disable_web_page_preview=True)
        except TelegramBadRequest:
            pass


async def show_menu(target):
    if isinstance(target, CallbackQuery):
        await safe_edit(target, WELCOME_TEXT, kb_menu())
        await target.answer()
    else:
        await target.answer(WELCOME_TEXT, reply_markup=kb_menu())


@dp.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject):
    args = (command.args or "").strip()

    # Ссылка «Детальніше» из /stats — карточка человека (только админу, без трекинга)
    if args.startswith("lead_"):
        if _is_admin(message.from_user.id):
            try:
                await message.delete()
            except TelegramBadRequest:
                pass
            uid = args[5:]
            card = render_lead_card(int(uid)) if uid.isdigit() else None
            if card is None:
                await message.answer("Картку не знайдено (можливо, статистику скинули).")
            else:
                text, kb = card
                await message.answer(text, reply_markup=kb, disable_web_page_preview=True)
            return
        args = ""

    source = args[:64] or NO_SOURCE
    track_start(message.from_user.id, source)
    await show_menu(message)


@dp.message(Command("menu"))
@dp.message(Command("reset"))
async def cmd_menu(message: Message):
    await message.answer("🏠", reply_markup=ReplyKeyboardRemove())
    await show_menu(message)


@dp.message(Command("delete_data"))
async def cmd_delete_data(message: Message):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Да, удалить мои данные", callback_data="dd:yes")],
        [InlineKeyboardButton(text="✖️ Отмена", callback_data="m:home")],
    ])
    await message.answer(
        "🔒 <b>Отзыв согласия и удаление данных</b>\n\n"
        "Мы удалим вашу анкету и ответы из бота. Если вы уже общались со специалистом, "
        "напишите ему, чтобы он тоже удалил ваши данные у себя.\n\nУдалить?",
        reply_markup=kb,
    )


@dp.callback_query(F.data == "dd:yes")
async def cb_delete_data(call: CallbackQuery):
    delete_user_data(call.from_user.id)
    await safe_edit(call, "✅ Ваши данные удалены из бота. Согласие отозвано.",
                    InlineKeyboardMarkup(inline_keyboard=[[btn_home()]]))
    await call.answer()


# ───────────── меню ─────────────
@dp.callback_query(F.data.startswith("m:"))
async def cb_menu(call: CallbackQuery):
    parts = call.data.split(":")
    action = parts[1]
    if action == "home":
        await show_menu(call)
        return
    if action == "about":
        await safe_edit(call, ABOUT_TEXT, kb_about())
    elif action == "terms":
        await safe_edit(call, TERMS_TEXT, kb_back_menu())
    elif action == "dirs":
        await safe_edit(call, DIRECTIONS_TEXT, kb_directions())
    elif action == "dir" and len(parts) > 2 and parts[2].isdigit() \
            and int(parts[2]) < len(DIRECTIONS):
        d = DIRECTIONS[int(parts[2])]
        await safe_edit(call, f"{d['text']}\n\n<i>{INCOME_NOTE}</i>", kb_direction_detail())
    elif action == "form":
        await begin_form(call)
        return
    else:
        await safe_edit(call, WELCOME_TEXT, kb_menu())
    await call.answer()


async def begin_form(call: CallbackQuery):
    form_save(call.from_user.id, "city", {})
    text, kb = render_step("city")
    await safe_edit(call, text, kb)
    await call.answer()


# ───────────── анкета ─────────────
async def go_step(target, uid: int, step, data: dict, consent_at: str = None):
    """Переход на шаг (или финал, если step=None).
    target — CallbackQuery (редактируем сообщение) или Message (шлём новое)."""
    if step is None:
        await finish_form(target, uid, data, consent_at)
        return
    form_save(uid, step, data, consent_at=consent_at)
    text, kb = render_step(step)
    if isinstance(target, CallbackQuery):
        await safe_edit(target, text, kb)
    else:
        await target.answer(text, reply_markup=kb)


async def finish_form(target, uid: int, data: dict, consent_at: str = None):
    """Анкета заполнена: сохраняем, считаем и показываем кнопку в личку менеджера."""
    form_save(uid, "done", data, consent_at=consent_at)
    user = target.from_user
    app, is_update = submit_application(uid, user.username, user.full_name)
    if app is None:  # не должно случаться — на всякий случай начинаем заново
        await go_step(target, uid, "city", {})
        return
    text = READY_TEXT.format(form=form_preview(data))
    kb = kb_ready(form_message(data))
    if isinstance(target, CallbackQuery):
        await safe_edit(target, text, kb)
    else:
        await target.answer(text, reply_markup=kb)
    await notify_chat(target.bot, app, is_update)


@dp.callback_query(F.data.startswith("f:"))
async def cb_form(call: CallbackQuery):
    uid = call.from_user.id
    parts = call.data.split(":")
    action = parts[1]

    if action == "cancel":
        form_delete(uid)
        await safe_edit(call, "Анкета отменена. Вернуться к ней можно в любой момент 🙂\n\n"
                        + WELCOME_TEXT, kb_menu())
        await call.answer()
        return

    if action == "restart":
        form_save(uid, "city", {})
        await go_step(call, uid, "city", {})
        await call.answer()
        return

    form = form_get(uid)
    if form is None or form["step"] not in QUESTIONS:
        await call.answer("Анкета уже не активна — начните заново из меню.")
        await safe_edit(call, WELCOME_TEXT, kb_menu())
        return
    step, data = form["step"], form["data"]
    # Первый ответ = согласие с уведомлением об обработке данных
    consent = form["consent_at"] or _now().isoformat(timespec="seconds")

    if action == "back":
        prev = _prev_step(step)
        if prev:
            await go_step(call, uid, prev, data, consent)
        await call.answer()
        return

    if action == "a" and len(parts) == 4:
        q, idx = parts[2], parts[3]
        if q != step or q not in OPTIONS or not idx.isdigit() or int(idx) >= len(OPTIONS[q]):
            await call.answer("Эта кнопка устарела — ответьте на текущий вопрос.")
            await go_step(call, uid, step, data)
            return
        i = int(idx)
        if q == "city" and i == CITY_OTHER:
            await go_step(call, uid, "city_text", data, consent)
        else:
            data[q] = OPTIONS[q][i]
            await go_step(call, uid, _next_step(q), data, consent)
        await call.answer()
        return

    await call.answer()


async def notify_chat(bot: Bot, app, is_update: bool = False):
    """Дублирует готовую анкету в чат LEADS_CHAT_ID (если задан)."""
    if not LEADS_CHAT_ID:
        return
    try:
        chat = int(LEADS_CHAT_ID)
    except ValueError:
        logging.error("LEADS_CHAT_ID должен быть числом, сейчас: %r", LEADS_CHAT_ID)
        return
    uid = app["user_id"]
    uname = app["username"]
    who = (f'<a href="https://t.me/{html.escape(uname)}">@{html.escape(uname)}</a>'
           if uname else f'<a href="tg://user?id={uid}">открыть профиль</a>')
    status = "🔄 <b>Обновлённая анкета</b>" if is_update else "📝 <b>Новая анкета</b>"
    text = "\n".join(
        [f"{status} · {BRAND}", "",
         f"👤 {html.escape(app['name'] or 'Без имени')} · {who} · ID <code>{uid}</code>"]
        + application_lines(app)
        + [f"🏷 Метка: <code>{html.escape(app['source'] or NO_SOURCE)}</code>", "",
           "<i>Соискатель получил кнопку отправить эту анкету менеджеру в личку.</i>"]
    )
    try:
        await bot.send_message(chat, text, disable_web_page_preview=True)
    except Exception as e:  # noqa: BLE001 — анкета уже в БД, дубль не критичен
        logging.error("Не удалось отправить анкету в чат %s: %s", chat, e)


# ───────────── статистика и админ-команды ─────────────
@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    uid = message.from_user.id
    if not ADMIN_IDS:
        await message.answer(
            "🔒 Команда <code>/stats</code> закрыта.\n"
            "Добавьте свой ID в переменную <code>ADMIN_IDS</code> и передеплойте.\n\n"
            f"Ваш Telegram ID: <code>{uid}</code>"
        )
        return
    if uid not in ADMIN_IDS:
        return  # молча игнорируем чужих
    text, kb = render_day(_today(), 0)
    await message.answer(text, reply_markup=kb, disable_web_page_preview=True)


@dp.message(Command("chat_id"))
async def cmd_chat_id(message: Message):
    """Подсказка ID чата — чтобы прописать LEADS_CHAT_ID (работает и в группе)."""
    if not _is_admin(message.from_user.id):
        return
    await message.answer(f"ID этого чата: <code>{message.chat.id}</code>")


@dp.callback_query(F.data.startswith("st:"))
async def cb_stats(call: CallbackQuery):
    if not _is_admin(call.from_user.id):
        await call.answer()
        return
    parts = call.data.split(":")
    if parts[1] == "noop":
        await call.answer()
        return
    if parts[1] == "a":
        text, kb = render_all()
    else:
        day = parts[2]
        page = int(parts[3]) if len(parts) > 3 else 0
        text, kb = render_day(day, page)
    try:
        await call.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    except TelegramBadRequest:
        pass  # «message is not modified» — повторное нажатие той же кнопки
    await call.answer()


@dp.callback_query(F.data == "lc:close")
async def cb_lead_close(call: CallbackQuery):
    try:
        await call.message.delete()
    except TelegramBadRequest:
        pass
    await call.answer()


@dp.message(Command("reset_stats"))
async def cmd_reset_stats(message: Message):
    if not _is_admin(message.from_user.id):
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Обнулить ВСЁ", callback_data="rs:all")],
        [InlineKeyboardButton(text="📅 Только сегодня", callback_data="rs:today")],
        [InlineKeyboardButton(text="✖️ Отмена", callback_data="rs:cancel")],
    ])
    await message.answer(
        "⚠️ <b>Сброс статистики.</b> Действие необратимо.\n"
        "Удалятся счётчики, отправленные анкеты и карточки лички за выбранный период.\n"
        "Подключение HR (Business) и база для рассылки сохранятся.\n\n"
        "Что обнулить?",
        reply_markup=kb,
    )


@dp.callback_query(F.data.startswith("rs:"))
async def cb_reset_stats(call: CallbackQuery):
    if not _is_admin(call.from_user.id):
        await call.answer()
        return
    action = call.data.split(":")[1]
    if action == "cancel":
        await call.message.edit_text("✖️ Сброс отменён.")
    elif action == "all":
        reset_stats("all")
        await call.message.edit_text("🗑 Статистика полностью обнулена. База для рассылки сохранена.")
    elif action == "today":
        reset_stats("today")
        await call.message.edit_text("📅 Сегодняшняя статистика обнулена. Данные за всё время сохранены.")
    await call.answer()


# ───────────── рассылка (стартовали, но не написали специалисту) ─────────────
_PENDING_BROADCAST = {}  # {admin_id: {"text": str, "recipients": [uid, ...]}}


def kb_broadcast_cta() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Подобрать вакансию", callback_data="m:form")],
        [btn_specialist()],
    ])


@dp.message(Command("broadcast"))
async def cmd_broadcast(message: Message, command: CommandObject):
    uid = message.from_user.id
    if not _is_admin(uid):
        return
    text = (command.args or "").strip()
    if not text:
        await message.answer(
            "📣 <b>Рассылка</b>\n\n"
            "Использование: <code>/broadcast текст сообщения</code>\n\n"
            "Отправится всем, кто нажал «Начать», но не написал специалисту. "
            "К сообщению добавятся кнопки «Подобрать вакансию» и «Связаться со специалистом».\n"
            "Можно использовать HTML: &lt;b&gt;жирный&lt;/b&gt;."
        )
        return
    recipients = broadcast_recipients()
    if not recipients:
        await message.answer("Нет получателей: все, кто стартовал, уже написали специалисту (или стартов ещё нет).")
        return
    _PENDING_BROADCAST[uid] = {"text": text, "recipients": recipients}
    preview = text if len(text) <= 500 else text[:500] + "…"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"✅ Отправить ({len(recipients)})", callback_data="bc:send")],
        [InlineKeyboardButton(text="✖️ Отмена", callback_data="bc:cancel")],
    ])
    await message.answer(
        f"📣 <b>Проверьте рассылку</b>\n"
        f"Получателей: <b>{len(recipients)}</b>\n\n"
        f"<b>Текст:</b>\n{preview}",
        reply_markup=kb,
    )


@dp.callback_query(F.data.startswith("bc:"))
async def cb_broadcast(call: CallbackQuery, bot: Bot):
    uid = call.from_user.id
    if not _is_admin(uid):
        await call.answer()
        return
    action = call.data.split(":")[1]
    pending = _PENDING_BROADCAST.get(uid)

    if action == "cancel":
        _PENDING_BROADCAST.pop(uid, None)
        await call.message.edit_text("✖️ Рассылка отменена.")
        await call.answer()
        return

    if action == "send":
        if not pending:
            await call.message.edit_text("Сессия истекла. Запустите /broadcast заново.")
            await call.answer()
            return
        _PENDING_BROADCAST.pop(uid, None)
        recipients = pending["recipients"]
        text = pending["text"]
        await call.message.edit_text(f"📤 Отправка {len(recipients)} получателям… Подождите.")
        await call.answer()

        sent = failed = 0
        for u in recipients:
            try:
                await bot.send_message(int(u), text, reply_markup=kb_broadcast_cta())
                sent += 1
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
                try:
                    await bot.send_message(int(u), text, reply_markup=kb_broadcast_cta())
                    sent += 1
                except Exception:
                    failed += 1
            except (TelegramForbiddenError, TelegramBadRequest):
                failed += 1  # заблокировал бота / удалил аккаунт
            except Exception:
                failed += 1
            await asyncio.sleep(0.05)  # ~20 сообщений/сек, под лимитом Telegram

        await bot.send_message(
            uid,
            f"✅ <b>Рассылка завершена.</b>\n"
            f"Доставлено: {sent}\n"
            f"Не доставлено: {failed} (заблокировали бота / удалили аккаунт)"
        )


# ───────────────────── TELEGRAM BUSINESS (личка специалиста) ─────────────────────
@dp.business_connection()
async def on_business_connection(conn: BusinessConnection):
    """Специалист подключил/отключил бота к своему аккаунту в настройках Business."""
    with _DB:
        meta_set("hr_id", conn.user.id)
        meta_set("hr_connected", 1 if conn.is_enabled else None)
    logging.info("Business %s. HR id=%s",
                 "подключён" if conn.is_enabled else "отключён", conn.user.id)


@dp.business_message()
async def on_business_message(message: Message):
    """Сообщение в личке специалиста (входящее или исходящее)."""
    if message.from_user is None:
        return
    logging.info("business_message: from=%s chat=%s",
                 message.from_user.id, message.chat.id)
    hr_id = meta_get("hr_id")
    # В личном чате chat.id = собеседник. Если автор не собеседник — это пишет специалист.
    is_hr = (
        message.from_user.id != message.chat.id
        or (hr_id is not None and message.from_user.id == int(hr_id))
    )
    if is_hr:
        handle_hr_message(message.chat.id)
        return
    if message.from_user.is_bot:
        return
    handle_user_message(message)


# ───────────── анкета: текстовые ответы (регистрируется ПОСЛЕДНИМ) ─────────────
@dp.message(F.chat.type == "private")
async def on_private_text(message: Message):
    uid = message.from_user.id
    text = (message.text or "").strip()
    if text.startswith("/"):
        await message.answer("Не знаю такой команды 🙂", reply_markup=ReplyKeyboardRemove())
        await show_menu(message)
        return

    form = form_get(uid)
    step = form["step"] if form else None
    data = form["data"] if form else {}

    if step == "city_text" and text:
        if not (2 <= len(text) <= 60) or not re.search(r"[A-Za-zА-Яа-яЁё]", text):
            await message.answer("Пожалуйста, напишите название города.")
            return
        data["city"] = text
        await go_step(message, uid, "age", data,
                      form["consent_at"] or _now().isoformat(timespec="seconds"))
        return

    if step in OPTIONS:
        await message.answer("Пожалуйста, выберите вариант кнопкой ниже 👇")
        await go_step(message, uid, step, data)
        return

    await show_menu(message)


@dp.callback_query()
async def cb_fallback(call: CallbackQuery):
    """Кнопки из старых версий бота — просто открываем меню."""
    await call.answer()
    await safe_edit(call, WELCOME_TEXT, kb_menu())


# ─────────────────────────── ЗАПУСК ───────────────────────────
async def main():
    global BOT_USERNAME
    logging.basicConfig(level=logging.INFO)
    if not BOT_TOKEN:
        raise SystemExit("❌ Не задан BOT_TOKEN (env var). См. .env.example")
    if not HR_USERNAME:
        raise SystemExit("❌ Не задан HR_USERNAME (ник специалиста без @)")
    db_init()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    me = await bot.get_me()
    BOT_USERNAME = me.username
    logging.info("Бот @%s запущен, база: %s", BOT_USERNAME, DB_FILE)
    # ВАЖНО: явно указываем business-апдейты, иначе Telegram их не присылает
    # и личка (business_message) не считается.
    await dp.start_polling(
        bot,
        allowed_updates=[
            "message",
            "callback_query",
            "business_connection",
            "business_message",
            "edited_business_message",
            "deleted_business_messages",
        ],
    )


if __name__ == "__main__":
    asyncio.run(main())
