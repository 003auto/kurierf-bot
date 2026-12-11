# -*- coding: utf-8 -*-
"""
Telegram-бот подбора вакансий — Курьер РФ (доход в месяц)
Стек: aiogram 3.x (async) + SQLite

Запуск:
    pip install -r requirements.txt
    export BOT_TOKEN="123456:ABC..."
    python bot.py

Хранилище: SQLite (DB_FILE). По умолчанию путь берётся из DATA_FILE
с расширением .db (DATA_FILE=/data/stats.json -> /data/stats.db).
При первом запуске старый stats.json автоматически переносится в базу,
сам JSON-файл не удаляется и не изменяется (остаётся резервной копией).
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
)

# ─────────────────────────── КОНФИГ ───────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
HR_USERNAME = os.getenv("HR_USERNAME", "")  # обязательно задать
SITE_URL = os.getenv("SITE_URL", "")  # пусто = кнопка «Перейти на сайт» скрыта

# Кто может смотреть /stats (Telegram ID через запятую). Пусто = закрыто для всех.
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
# Старый JSON со статистикой — нужен только для разовой миграции в SQLite.
DATA_FILE = os.getenv("DATA_FILE", "stats.json")
# База SQLite. Держи её на Railway Volume, иначе данные сбрасываются при передеплое.
DB_FILE = os.getenv("DB_FILE") or (os.path.splitext(DATA_FILE)[0] + ".db")

# ─────────────────────────── ДАННЫЕ ───────────────────────────
# Должности. Оплата — ориентировочный доход в месяц (нижняя граница, «от»).
# full  — для текста и сообщения HR
# short — для кнопки
# pay   — доход в месяц
# desc  — детальное описание (нейтральное, безопасное для модерации)
POSITIONS = [
    {
        "full": "🚶 Пеший формат",
        "short": "🚶 Пеший",
        "pay": "от 70 000 ₽",
        "desc": (
            "🚶 <b>Пеший формат</b>\n"
            "💰 Доход: <b>от 70 000 ₽</b> в месяц\n\n"
            "📋 <b>Обязанности:</b>\n"
            "• доставка заказов пешком в пределах района\n"
            "• передача отправлений получателям\n\n"
            "🕐 <b>График:</b> гибкий, вы выбираете удобные смены\n\n"
            "✅ <b>Что предлагаем:</b>\n"
            "• стабильные выплаты\n"
            "• поддержку на старте, опыт не требуется\n"
            "• подходит студентам и для подработки\n\n"
            "📌 <b>Требования:</b>\n"
            "• гражданство РФ\n"
            "• знание русского языка\n"
            "• возраст от 16 лет\n"
            "• ответственность и пунктуальность\n\n<i>ℹ️ Указан ориентировочный доход в месяц. Размер оплаты зависит от региона, количества смен и выполненных заказов.</i>"
        ),
    },
    {
        "full": "🚴 Вело формат",
        "short": "🚴 Вело",
        "pay": "от 80 000 ₽",
        "desc": (
            "🚴 <b>Вело формат (велосипед / самокат)</b>\n"
            "💰 Доход: <b>от 80 000 ₽</b> в месяц\n\n"
            "📋 <b>Обязанности:</b>\n"
            "• доставка заказов на велосипеде или самокате\n"
            "• работа по ближним и средним маршрутам\n\n"
            "🕐 <b>График:</b> гибкий, смены на выбор\n\n"
            "✅ <b>Что предлагаем:</b>\n"
            "• стабильные выплаты\n"
            "• больше заказов в часы пик\n"
            "• опыт не требуется\n\n"
            "📌 <b>Требования:</b>\n"
            "• гражданство РФ\n"
            "• знание русского языка\n"
            "• возраст от 16 лет\n\n<i>ℹ️ Указан ориентировочный доход в месяц. Размер оплаты зависит от региона, количества смен и выполненных заказов.</i>"
        ),
    },
    {
        "full": "🏍 Мото формат",
        "short": "🏍 Мото",
        "pay": "от 90 000 ₽",
        "desc": (
            "🏍 <b>Мото формат</b>\n"
            "💰 Доход: <b>от 90 000 ₽</b> в месяц\n\n"
            "📋 <b>Обязанности:</b>\n"
            "• быстрая доставка заказов по городу\n"
            "• работа по расширенным маршрутам\n\n"
            "🕐 <b>График:</b> гибкий, смены на выбор\n\n"
            "✅ <b>Что предлагаем:</b>\n"
            "• больше заказов за смену за счёт скорости доставки\n"
            "• стабильный поток заказов\n\n"
            "📌 <b>Требования:</b>\n"
            "• гражданство РФ\n"
            "• знание русского языка\n"
            "• возраст от 18 лет\n"
            "• водительское удостоверение нужной категории\n\n<i>ℹ️ Указан ориентировочный доход в месяц. Размер оплаты зависит от региона, количества смен и выполненных заказов.</i>"
        ),
    },
    {
        "full": "🚗 Авто формат",
        "short": "🚗 Авто",
        "pay": "от 100 000 ₽",
        "desc": (
            "🚗 <b>Авто формат</b>\n"
            "💰 Доход: <b>от 100 000 ₽</b> в месяц\n\n"
            "📋 <b>Обязанности:</b>\n"
            "• доставка заказов по городу и области\n"
            "• работа с документами и посылками\n\n"
            "🕐 <b>График:</b> гибкий, смены на выбор\n\n"
            "✅ <b>Что предлагаем:</b>\n"
            "• стабильный доход и поток заказов\n"
            "• компенсация оговаривается с менеджером\n\n"
            "📌 <b>Требования:</b>\n"
            "• гражданство РФ\n"
            "• знание русского языка\n"
            "• возраст от 18 лет\n"
            "• водительское удостоверение\n\n<i>ℹ️ Указан ориентировочный доход в месяц. Размер оплаты зависит от региона, количества смен и выполненных заказов.</i>"
        ),
    },
]


# ─────────────────────────── БАЗА ДАННЫХ ───────────────────────────
# users         — все, кто стартовал бота / писал HR. База для рассылки.
#                 started=1      — нажимал Start (боту можно писать)
#                 wrote_hr=1     — писал HR (навсегда, для исключения из рассылки)
#                 lead_counted=1 — уже засчитан как лид (дедуп счётчиков)
# total_counts  — счётчики за всё время {source: starts, leads}
# daily_counts  — счётчики по дням (MSK)
# leads         — карточки лидов (кто написал HR, первое сообщение, ответ HR)
# lead_msgs     — до 3 сообщений пользователя ПОСЛЕ первого ответа HR
# meta          — служебное: hr_id, флаг миграции и т.п.

NO_SOURCE = "(без ссылки)"
MSK = timezone(timedelta(hours=3))  # трафик РФ → считаем сутки по Москве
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
    first_seen   TEXT,
    last_start   TEXT
);
CREATE TABLE IF NOT EXISTS total_counts (
    source TEXT PRIMARY KEY,
    starts INTEGER NOT NULL DEFAULT 0,
    leads  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS daily_counts (
    day    TEXT NOT NULL,
    source TEXT NOT NULL,
    starts INTEGER NOT NULL DEFAULT 0,
    leads  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, source)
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


def _bump_total(source: str, starts: int = 0, leads: int = 0):
    _DB.execute(
        "INSERT INTO total_counts(source, starts, leads) VALUES(?, ?, ?) "
        "ON CONFLICT(source) DO UPDATE SET starts=starts+excluded.starts, "
        "leads=leads+excluded.leads",
        (source, starts, leads),
    )


def _bump_day(day: str, source: str, starts: int = 0, leads: int = 0):
    _DB.execute(
        "INSERT INTO daily_counts(day, source, starts, leads) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(day, source) DO UPDATE SET starts=starts+excluded.starts, "
        "leads=leads+excluded.leads",
        (day, source, starts, leads),
    )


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
    # Доп. колонки для баз, созданных предыдущей версией
    cols = {r["name"] for r in _DB.execute("PRAGMA table_info(leads)")}
    if "repeat" not in cols:
        _DB.execute("ALTER TABLE leads ADD COLUMN repeat INTEGER NOT NULL DEFAULT 0")
    _DB.commit()
    _migrate_json()


def _migrate_json():
    """Разовый перенос старого stats.json в SQLite.
    JSON не удаляется и не перезаписывается — остаётся резервной копией."""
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
        # Флаг НЕ ставим: если файл починят, миграция выполнится при следующем запуске.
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
        # Стартовавшие — база для рассылки
        for uid, src in user_source.items():
            c = 1 if str(uid) in counted else 0
            _DB.execute(
                "INSERT OR IGNORE INTO users(user_id, source, started, wrote_hr, lead_counted) "
                "VALUES(?, ?, 1, ?, ?)",
                (int(uid), src or NO_SOURCE, c, c),
            )
        # Писали HR, но бота не стартовали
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

    logging.info(
        "Миграция %s → %s: пользователей %d, из них писали HR %d.",
        DATA_FILE, DB_FILE, len(user_source), len(counted),
    )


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


# ───────────── трекинг лички (Telegram Business) ─────────────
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
    """Сообщение пользователя в личку HR."""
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
            # repeat=1 — человек уже писал HR раньше (до обновления бота или до
            # сброса дня). Карточку и дневной счётчик даём, а в «за всё время»
            # повторно не добавляем — он там уже учтён.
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

        # Лид уже есть — обновляем имя/ник и, если появился, телефон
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
    """Сообщение HR в чате с пользователем — фиксируем первый ответ."""
    at = (now or _now()).isoformat(timespec="seconds")
    with _DB:
        _DB.execute(
            "UPDATE leads SET hr_replied_at=? WHERE user_id=? AND hr_replied_at IS NULL",
            (at, chat_id),
        )


def broadcast_recipients() -> list:
    """Стартовали бота, но не писали HR."""
    rows = _DB.execute(
        "SELECT user_id FROM users WHERE started=1 AND wrote_hr=0"
    ).fetchall()
    return [r["user_id"] for r in rows]


def reset_stats(scope: str):
    """scope='all' — обнулить статистику и карточки; 'today' — только сегодняшнее.
    База для рассылки (users) и подключение HR НЕ трогаются."""
    with _DB:
        if scope == "all":
            _DB.execute("DELETE FROM total_counts")
            _DB.execute("DELETE FROM daily_counts")
            _DB.execute("DELETE FROM lead_msgs")
            _DB.execute("DELETE FROM leads")
            _DB.execute("UPDATE users SET lead_counted=0")
        else:
            day = _today()
            _DB.execute("DELETE FROM daily_counts WHERE day=?", (day,))
            _DB.execute(
                "DELETE FROM lead_msgs WHERE user_id IN "
                "(SELECT user_id FROM leads WHERE first_day=?)", (day,)
            )
            _DB.execute("DELETE FROM leads WHERE first_day=?", (day,))


# ─────────────────────────── ВЫВОД СТАТИСТИКИ ───────────────────────────
PAGE_LIMIT = 3800  # лимит Telegram 4096, оставляем запас
IND1 = "\u00a0" * 3
IND2 = "\u00a0" * 8


def _cr(s: int, l: int) -> str:
    return f"{l / s * 100:.0f}%" if s else "—"


def _counts(s: int, l: int) -> str:
    return f"старт {s} / личка {l} / CR {_cr(s, l)}"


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
    return sorted(rows, key=lambda r: (r[0] == NO_SOURCE, -r[1], -r[2], r[0]))


def _lead_segment(lead, msgs) -> str:
    name = html.escape(lead["name"] or "Без імені")
    link = f"https://t.me/{BOT_USERNAME}?start=lead_{lead['user_id']}"
    mark = " 🔁" if lead["repeat"] else ""
    lines = [f'{IND1}👤 {name}{mark} · <a href="{link}">🔍 Детальніше</a>']
    if not lead["hr_replied_at"]:
        lines.append(f"{IND2}⏳ менеджер ще не відповів")
    elif not msgs:
        lines.append(f"{IND2}↩️ менеджер відповів, юзер ще не писав")
    else:
        for i, mm in enumerate(msgs, 1):
            lines.append(f"{IND2}{i}. {html.escape(_short(mm['text']))}")
    return "\n".join(lines)


def _paginate(header: str, blocks: list) -> list:
    """blocks: [[title, seg, seg, ...], ...]. Блок ссылки не разрывается,
    если помещается на страницу; иначе делится по пользователям."""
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
        "SELECT source, starts, leads FROM daily_counts "
        "WHERE day=? AND (starts>0 OR leads>0)", (day,)
    ).fetchall()
    stats = {r["source"]: (r["starts"], r["leads"]) for r in rows}
    leads = _DB.execute(
        "SELECT * FROM leads WHERE first_day=? ORDER BY first_at", (day,)
    ).fetchall()
    by_src = {}
    for ld in leads:
        by_src.setdefault(ld["source"] or NO_SOURCE, []).append(ld)
        stats.setdefault(ld["source"] or NO_SOURCE, (0, 0))

    tot_s = sum(v[0] for v in stats.values())
    tot_l = sum(v[1] for v in stats.values())

    header_lines = [f"📅 <b>{_day_label(day)} (МСК)</b>"]
    if not meta_get("hr_connected"):
        header_lines.append("⚠️ HR Business не підключений — личка не рахується")
    header_lines.append(f"📊 <b>Разом:</b> {_counts(tot_s, tot_l)}")
    header = "\n".join(header_lines)

    blocks = []
    ordered = _sort_sources([(src, s, l) for src, (s, l) in stats.items()])
    for src, s, l in ordered:
        block = [f"🏷 <code>{html.escape(src)}</code> — {_counts(s, l)}"]
        for ld in by_src.get(src, []):
            msgs = _DB.execute(
                "SELECT * FROM lead_msgs WHERE user_id=? ORDER BY n", (ld["user_id"],)
            ).fetchall()
            block.append(_lead_segment(ld, msgs))
        blocks.append(block)

    pages = _paginate(header, blocks)
    page = max(0, min(page, len(pages) - 1))
    body = "\n\n".join(pages[page]) if pages[page] else "Даних за цей день немає."
    pager = f"\n\n<i>Сторінка {page + 1}/{len(pages)}</i>" if len(pages) > 1 else ""
    text = f"{header}\n\n{body}{pager}"

    # Клавиатура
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
        "SELECT source, starts, leads FROM total_counts WHERE starts>0 OR leads>0"
    ).fetchall()
    ordered = _sort_sources([(r["source"], r["starts"], r["leads"]) for r in rows])
    tot_s = sum(r[1] for r in ordered)
    tot_l = sum(r[2] for r in ordered)
    hr_ok = "✅ підключений" if meta_get("hr_connected") else "❌ не підключений (личка не рахується)"

    lines = [
        "🗓 <b>За весь час</b>",
        f"HR Business: {hr_ok}",
        f"📊 <b>Разом:</b> {_counts(tot_s, tot_l)}",
        "",
    ]
    if ordered:
        for src, s, l in ordered:
            lines.append(f"🏷 <code>{html.escape(src)}</code> — {_counts(s, l)}")
    else:
        lines.append("Поки немає даних.")
    lines += ["", f"📣 База для розсилки: <b>{len(broadcast_recipients())}</b> "
                  f"(стартували, але не писали HR)"]
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3990] + "\n…"
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📅 За день", callback_data=f"st:d:{_today()}:0"),
        InlineKeyboardButton(text="🗓 За весь час ✓", callback_data="st:a"),
    ]])
    return text, kb


def render_lead_card(user_id: int):
    ld = _DB.execute("SELECT * FROM leads WHERE user_id=?", (user_id,)).fetchone()
    if ld is None:
        return None
    msgs = _DB.execute(
        "SELECT * FROM lead_msgs WHERE user_id=? ORDER BY n", (user_id,)
    ).fetchall()
    name = html.escape(ld["name"] or "Без імені")
    uname = ld["username"]
    chat_link = f"https://t.me/{uname}" if uname else f"tg://user?id={user_id}"
    base_day = ld["first_day"]

    lines = [
        f"👤 <b>{name}</b>" + (f" (@{html.escape(uname)})" if uname else " (без ніка)"),
        f'🔗 <a href="{chat_link}">Відкрити чат</a> · ID <code>{user_id}</code>',
        f"📞 {html.escape(ld['phone']) if ld['phone'] else 'не вказано'}",
        f"🏷 Мітка: <code>{html.escape(ld['source'] or NO_SOURCE)}</code>",
    ]
    if ld["repeat"]:
        lines.append("🔁 Вже писав HR раніше — у «За весь час» повторно не враховано")
    lines += [
        f"💬 Перше повідомлення ({_hm(ld['first_at'])}, {datetime.fromisoformat(ld['first_at']).strftime('%d.%m')}):",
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
                lines.append(f"{i}. ({_hm(mm['at'], base_day)}) {html.escape(_short(mm['text'], 900))}")
            else:
                lines.append(f"{i}. — очікуємо")
    else:
        lines.append("⏳ Менеджер ще не відповів")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Закрити", callback_data="lc:close")],
    ])
    return "\n".join(lines), kb


# ─────────────────────────── ТЕКСТЫ ───────────────────────────
START_TEXT = (
    "🚚 <b>Курьер РФ</b> — курьерская служба доставки документов и посылок.\n\n"
    "💼 Открыт набор специалистов логистической службы.\n"
    "📦 Доставка документов и небольших отправлений.\n"
    "💰 Гибкий график. Можно без опыта.\n\n"
    "👇 <b>Выберите подходящий формат работы ниже.</b>"
)

ABOUT_TEXT = (
    "ℹ️ <b>О компании «Курьер РФ»</b>\n\n"
    "Курьерская служба доставки документов и посылок.\n\n"
    "<b>Чем занимаемся:</b>\n"
    "• курьерская доставка «от двери до двери»\n"
    "• доставка документов и небольших отправлений\n"
    "• доставка посылок по городу и области\n\n"
    "<b>Почему с нами удобно:</b>\n"
    "• гибкий график — смены на выбор\n"
    "• можно без опыта, поддержка на старте\n"
    "• пеший, вело, мото и авто форматы работы"
)


# ─────────────────────────── КЛАВИАТУРЫ ───────────────────────────
def kb_positions() -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=f"{p['short']} — {p['pay']}",
                                  callback_data=f"pos:{i}")]
            for i, p in enumerate(POSITIONS)]
    rows.append([InlineKeyboardButton(text="ℹ️ О компании", callback_data="about")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_about() -> InlineKeyboardMarkup:
    rows = []
    if SITE_URL:
        rows.append([InlineKeyboardButton(text="🌐 Перейти на сайт", url=SITE_URL)])
    rows.append([InlineKeyboardButton(text="⬅️ Назад к вакансиям", callback_data="back_start")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_position_detail(prefill: str) -> InlineKeyboardMarkup:
    # safe='' — кодируем АБСОЛЮТНО все символы (включая / ( ) ),
    # иначе Telegram ломает резолв username и выдаёт «пользователь не существует»
    hr_url = f"https://t.me/{HR_USERNAME}?text={quote(prefill, safe='')}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✍️ Связаться с менеджером", url=hr_url)],
        [InlineKeyboardButton(text="⬅️ Назад к вакансиям", callback_data="back_start")],
    ])


# ─────────────────────────── ХЕНДЛЕРЫ ───────────────────────────
dp = Dispatcher()


def _is_admin(uid: int) -> bool:
    return bool(ADMIN_IDS) and uid in ADMIN_IDS


async def show_start(target: Message | CallbackQuery):
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(START_TEXT, reply_markup=kb_positions())
        await target.answer()
    else:
        await target.answer(START_TEXT, reply_markup=kb_positions())


@dp.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject):
    args = (command.args or "").strip()

    # Ссылка «Детальніше» из /stats — открываем карточку лида (только админу, без трекинга)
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
    await show_start(message)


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
        return  # только админ
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Обнулить ВСЁ", callback_data="rs:all")],
        [InlineKeyboardButton(text="📅 Только сегодня", callback_data="rs:today")],
        [InlineKeyboardButton(text="✖️ Отмена", callback_data="rs:cancel")],
    ])
    await message.answer(
        "⚠️ <b>Сброс статистики.</b> Действие необратимо.\n"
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


# ───────────────────── РАССЫЛКА (тем, кто стартовал, но не написал HR) ─────────────────────
_PENDING_BROADCAST = {}  # {admin_id: {"text": str, "recipients": [uid, ...]}}


def kb_broadcast_cta() -> InlineKeyboardMarkup:
    # safe='' — кодируем все символы, иначе Telegram ломает резолв username
    prefill = "Здравствуйте! Я по поводу вакансии."
    hr_url = f"https://t.me/{HR_USERNAME}?text={quote(prefill, safe='')}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✍️ Связаться с менеджером", url=hr_url)],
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
            "Отправится всем, кто нажал «Начать», но не написал HR. "
            "К сообщению добавится кнопка «Связаться с менеджером».\n"
            "Можно использовать HTML: &lt;b&gt;жирный&lt;/b&gt;."
        )
        return
    recipients = broadcast_recipients()
    if not recipients:
        await message.answer("Нет получателей: все, кто стартовал, уже написали HR (или стартов ещё нет).")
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
            await asyncio.sleep(0.05)  # ~20 сообщений/сек, безопасно под лимитом

        await bot.send_message(
            uid,
            f"✅ <b>Рассылка завершена.</b>\n"
            f"Доставлено: {sent}\n"
            f"Не доставлено: {failed} (заблокировали бота / удалили аккаунт)"
        )


@dp.message(Command("reset"))
async def cmd_reset(message: Message):
    await show_start(message)


@dp.callback_query(F.data == "back_start")
async def cb_back_start(call: CallbackQuery):
    await show_start(call)


@dp.callback_query(F.data == "about")
async def cb_about(call: CallbackQuery):
    await call.message.edit_text(ABOUT_TEXT, reply_markup=kb_about(),
                                 disable_web_page_preview=True)
    await call.answer()


@dp.callback_query(F.data.startswith("pos:"))
async def cb_position(call: CallbackQuery):
    pos = POSITIONS[int(call.data.split(":")[1])]
    prefill = (
        f"Здравствуйте! Хочу на вакансию «{pos['full']}» ({pos['pay']}/мес)."
    )
    await call.message.edit_text(pos["desc"], reply_markup=kb_position_detail(prefill))
    await call.answer()


# ───────────────────── TELEGRAM BUSINESS (личка HR) ─────────────────────
@dp.business_connection()
async def on_business_connection(conn: BusinessConnection):
    """HR подключил/отключил бота к своему аккаунту в настройках Business."""
    with _DB:
        meta_set("hr_id", conn.user.id)
        meta_set("hr_connected", 1 if conn.is_enabled else None)
    logging.info("Business %s. HR id=%s",
                 "подключён" if conn.is_enabled else "отключён", conn.user.id)


@dp.business_message()
async def on_business_message(message: Message):
    """Сообщение в личке HR (входящее или исходящее)."""
    if message.from_user is None:
        return
    logging.info("business_message: from=%s chat=%s",
                 message.from_user.id, message.chat.id)
    hr_id = meta_get("hr_id")
    # В личном чате chat.id = собеседник. Если автор не собеседник — это пишет HR.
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


# ─────────────────────────── ЗАПУСК ───────────────────────────
async def main():
    global BOT_USERNAME
    logging.basicConfig(level=logging.INFO)
    if not BOT_TOKEN:
        raise SystemExit("❌ Не задан BOT_TOKEN (env var). См. .env.example")
    if not HR_USERNAME:
        raise SystemExit("❌ Не задан HR_USERNAME (ник менеджера без @)")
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
