import json
import sqlite3
from datetime import date, datetime, timedelta

import plans
from config import ADMIN_IDS, DB_PATH, LIMITS_ENABLED

conn = sqlite3.connect(DB_PATH, check_same_thread=False)
conn.row_factory = sqlite3.Row
conn.executescript(
    """
    CREATE TABLE IF NOT EXISTS users (
        user_id    INTEGER PRIMARY KEY,
        pro_until  TEXT,
        credits    INTEGER NOT NULL DEFAULT 0,
        used_today INTEGER NOT NULL DEFAULT 0,
        day        TEXT
    );
    CREATE TABLE IF NOT EXISTS user_words (
        user_id INTEGER,
        word    TEXT,
        PRIMARY KEY (user_id, word)
    );
    CREATE TABLE IF NOT EXISTS payments (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id    INTEGER,
        product    TEXT,
        stars      INTEGER,
        charge_id  TEXT,
        created    TEXT
    );
    CREATE TABLE IF NOT EXISTS videos (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id  INTEGER,
        created  TEXT,
        duration REAL,
        options  TEXT,
        status   TEXT,      -- queued / done / error
        error    TEXT,
        is_edit  INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS user_fixes (   -- исправления слов из правок клиента: «замени Маша на Магжан»
        user_id INTEGER,
        wrong   TEXT,
        right   TEXT,
        PRIMARY KEY (user_id, wrong)
    );
    CREATE TABLE IF NOT EXISTS sessions (   -- последний ролик клиента: правки работают и после перезапуска бота
        user_id INTEGER PRIMARY KEY,
        data    TEXT,       -- JSON, собирает и читает bot.save_session / bot.current
        saved   TEXT
    );
    CREATE TABLE IF NOT EXISTS user_templates (   -- свои шаблоны дизайна клиента
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        title   TEXT,
        data    TEXT        -- JSON с настройками templates.FIELDS
    );
    """
)

# новые колонки в users (для старых баз добавляем, если их нет)
_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
_new_free_at = "free_at" not in _cols
for _name, _type in [("username", "TEXT"), ("first_name", "TEXT"), ("created", "TEXT"), ("last_seen", "TEXT"),
                     ("blocked", "INTEGER DEFAULT 0"), ("note", "TEXT"),
                     ("free_used", "INTEGER NOT NULL DEFAULT 0"),
                     ("ref_by", "INTEGER"), ("ref_paid", "INTEGER NOT NULL DEFAULT 0"),
                     ("scratch", "INTEGER NOT NULL DEFAULT 0"),  # оплаченные видео с нуля
                     ("free_at", "TEXT")]:  # когда потрачено бесплатное видео: от этой даты считаем FREE_DAYS
    if _name not in _cols:
        conn.execute(f"ALTER TABLE users ADD COLUMN {_name} {_type}")
_cols = {r["name"] for r in conn.execute("PRAGMA table_info(videos)")}
for _name, _type in [("chat_id", "INTEGER"), ("charge", "TEXT DEFAULT ''"),  # чтобы после перезапуска вернуть попытку
                     ("file_id", "TEXT"),  # готовый ролик в Telegram, для «Мои ролики»
                     ("thumb_id", "TEXT")]:  # его обложка, для архива в приложении
    if _name not in _cols:
        conn.execute(f"ALTER TABLE videos ADD COLUMN {_name} {_type}")
if _new_free_at:  # у старых пользователей берём дату их бесплатного видео; если её нет, лимит обновится сразу
    conn.execute("UPDATE users SET free_at = (SELECT MAX(created) FROM videos v "
                 "WHERE v.user_id = users.user_id AND v.charge = 'free' AND v.status = 'done')")
conn.commit()


def get_user(user_id: int) -> sqlite3.Row:
    conn.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
    today = date.today().isoformat()
    # новый день — обнуляем счётчик
    conn.execute(
        "UPDATE users SET used_today = 0, day = ? WHERE user_id = ? AND (day IS NULL OR day != ?)",
        (today, user_id, today),
    )
    # прошло FREE_DAYS дней — бесплатное видео снова доступно
    renewed = (datetime.now() - timedelta(days=plans.FREE_DAYS)).isoformat(timespec="seconds")
    conn.execute("UPDATE users SET free_used = 0 WHERE user_id = ? AND free_used > 0 AND (free_at IS NULL OR free_at <= ?)",
                 (user_id, renewed))
    conn.commit()
    return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()


def next_free(user: sqlite3.Row) -> str:
    """Когда обновится бесплатный лимит, например «18.12»."""
    return (datetime.fromisoformat(user["free_at"]) + timedelta(days=plans.FREE_DAYS)).strftime("%d.%m")


def is_pro(user: sqlite3.Row) -> bool:
    return bool(user["pro_until"]) and datetime.fromisoformat(user["pro_until"]) > datetime.now()


def is_paid(user_id: int) -> bool:
    """Купил разовое видео или Pro: таким можно присылать тяжёлые видео ссылкой."""
    if not LIMITS_ENABLED or user_id in ADMIN_IDS:
        return True
    user = get_user(user_id)
    return user["credits"] > 0 or is_pro(user)


def check_quota(user_id: int, duration: float) -> tuple[bool, str, str]:
    """Можно ли обработать видео. Возвращает (можно, причина_отказа, что_списать: "" / free / pro / credit)."""
    if not LIMITS_ENABLED or user_id in ADMIN_IDS:
        return True, "", ""
    user = get_user(user_id)
    if duration > plans.PRO_MAX_SEC:
        return False, f"Видео длиннее {plans.PRO_MAX_SEC // 60} минут, такие не обрабатываю.", ""
    if is_pro(user) and user["used_today"] < plans.PRO_DAILY:
        return True, "", "pro"
    if user["free_used"] < plans.FREE_VIDEOS and duration <= plans.FREE_MAX_SEC:
        return True, "", "free"
    if user["credits"] > 0:
        return True, "", "credit"

    if is_pro(user):
        reason = f"Лимит Pro на сегодня исчерпан ({plans.PRO_DAILY} видео)."
    elif not plans.FREE_VIDEOS:
        reason = f"Монтаж платный: одно видео — {plans.PRODUCTS['one']['stars']} ⭐, {plans.PRODUCTS['week']['title']} — {plans.PRODUCTS['week']['stars']} ⭐."
    elif user["free_used"] < plans.FREE_VIDEOS:
        reason = f"Бесплатное видео — до {plans.FREE_MAX_SEC} секунд."
    else:
        reason = f"Бесплатное видео уже использовано. Следующее будет доступно {next_free(user)}."
    return False, reason + " Купить Pro или разовое видео: /plans", ""


def check_scratch(user_id: int) -> tuple[bool, str, str]:
    """Видео с нуля оплачивается отдельно: Pro, бесплатное и разовые видео его не покрывают. Ответ как у check_quota."""
    if not LIMITS_ENABLED or user_id in ADMIN_IDS:
        return True, "", ""
    if get_user(user_id)["scratch"] > 0:
        return True, "", "scratch"
    return False, f"Видео с нуля стоит {plans.PRODUCTS['scratch']['stars']} ⭐. Купить: /plans", ""


_CHARGE_SQL = {  # что списать / вернуть за видео
    "free": ("free_used = free_used + 1", "free_used = MAX(free_used - 1, 0)"),
    "pro": ("used_today = used_today + 1", "used_today = MAX(used_today - 1, 0)"),
    "credit": ("credits = credits - 1", "credits = credits + 1"),
    "scratch": ("scratch = scratch - 1", "scratch = scratch + 1"),
}


def consume(user_id: int, charge: str):
    if charge:
        if charge == "free":  # срок идёт от первого бесплатного видео в периоде
            conn.execute("UPDATE users SET free_at = ? WHERE user_id = ? AND free_used = 0", (now(), user_id))
        conn.execute(f"UPDATE users SET {_CHARGE_SQL[charge][0]} WHERE user_id = ?", (user_id,))
        conn.commit()


def refund(user_id: int, charge: str):
    if charge:
        conn.execute(f"UPDATE users SET {_CHARGE_SQL[charge][1]} WHERE user_id = ?", (user_id,))
        conn.commit()


def add_pro_days(user_id: int, days: int):
    user = get_user(user_id)
    start = datetime.fromisoformat(user["pro_until"]) if is_pro(user) else datetime.now()
    until = start + timedelta(days=days)
    conn.execute("UPDATE users SET pro_until = ? WHERE user_id = ?", (until.isoformat(timespec="seconds"), user_id))
    conn.commit()


def add_credits(user_id: int, amount: int):
    get_user(user_id)
    conn.execute("UPDATE users SET credits = credits + ? WHERE user_id = ?", (amount, user_id))
    conn.commit()


def add_scratch(user_id: int, amount: int):
    get_user(user_id)
    conn.execute("UPDATE users SET scratch = scratch + ? WHERE user_id = ?", (amount, user_id))
    conn.commit()


def save_payment(user_id: int, product: str, stars: int, charge_id: str) -> bool:
    """False — эта оплата уже записана: после сбоя Telegram присылает то же сообщение ещё раз."""
    if conn.execute("SELECT 1 FROM payments WHERE charge_id = ?", (charge_id,)).fetchone():
        return False
    conn.execute(
        "INSERT INTO payments (user_id, product, stars, charge_id, created) VALUES (?, ?, ?, ?, ?)",
        (user_id, product, stars, charge_id, datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()
    return True


# ---------- словарь имён и слов для распознавания речи ----------

def get_words(user_id: int) -> list[str]:
    return [r["word"] for r in conn.execute("SELECT word FROM user_words WHERE user_id = ? ORDER BY rowid", (user_id,))]


def add_words(user_id: int, words: list[str]):
    conn.executemany("INSERT OR IGNORE INTO user_words (user_id, word) VALUES (?, ?)",
                     [(user_id, w.strip()) for w in words if w.strip()])
    conn.commit()


def del_word(user_id: int, word: str):
    conn.execute("DELETE FROM user_words WHERE user_id = ? AND lower(word) = lower(?)", (user_id, word))
    conn.commit()


# ---------- для админ-панели (CRM) ----------

def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def touch_user(user_id: int, username: str | None, first_name: str | None):
    """Запоминаем пользователя и время последней активности."""
    get_user(user_id)
    conn.execute("UPDATE users SET username = ?, first_name = ?, last_seen = ?, created = COALESCE(created, ?) "
                 "WHERE user_id = ?", (username, first_name, now(), now(), user_id))
    conn.commit()


def is_blocked(user_id: int) -> bool:
    row = conn.execute("SELECT blocked FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return bool(row and row["blocked"])


def set_blocked(user_id: int, blocked: bool):
    conn.execute("UPDATE users SET blocked = ? WHERE user_id = ?", (int(blocked), user_id))
    conn.commit()


def set_note(user_id: int, note: str):
    conn.execute("UPDATE users SET note = ? WHERE user_id = ?", (note, user_id))
    conn.commit()


def add_video(user_id: int, duration: float, options: str, is_edit: bool, chat_id: int = 0, charge: str = "") -> int:
    cur = conn.execute("INSERT INTO videos (user_id, created, duration, options, status, is_edit, chat_id, charge) "
                       "VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)",
                       (user_id, now(), duration, options, int(is_edit), chat_id, charge))
    conn.commit()
    return cur.lastrowid


def take_interrupted() -> list[sqlite3.Row]:
    """Видео, которые стояли в очереди или монтировались, когда бот перезапустился (их уже не доделать):
    помечает ошибкой и отдаёт недавние, чтобы предупредить людей и вернуть попытку."""
    since = (datetime.now() - timedelta(hours=6)).isoformat(timespec="seconds")
    rows = conn.execute("SELECT * FROM videos WHERE status = 'queued' AND created >= ?", (since,)).fetchall()
    conn.execute("UPDATE videos SET status = 'error', error = 'прервано: бот перезапустился' WHERE status = 'queued'")
    conn.commit()
    return rows


def finish_video(video_id: int, error: str | None = None, file_id: str | None = None, options: str | None = None,
                 thumb_id: str | None = None):
    """options — настройки после монтажа: в них видно, что выбрал ИИ."""
    conn.execute("UPDATE videos SET status = ?, error = ?, file_id = ?, thumb_id = ?, options = COALESCE(?, options) WHERE id = ?",
                 ("error" if error else "done", error, file_id, thumb_id, options, video_id))
    conn.commit()


def last_options(user_id: int) -> dict:
    """Настройки последнего готового ролика, для «Как в прошлом ролике»."""
    row = conn.execute("SELECT options FROM videos WHERE user_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
                       (user_id,)).fetchone()
    return json.loads(row["options"] or "{}") if row else {}


def my_videos(user_id: int, limit: int = 10) -> list[sqlite3.Row]:
    return query("SELECT * FROM videos WHERE user_id = ? AND file_id IS NOT NULL ORDER BY id DESC LIMIT ?", (user_id, limit))


# ---------- свои шаблоны дизайна ----------

MAX_TEMPLATES = 10


def user_templates(user_id: int) -> list[sqlite3.Row]:
    return query("SELECT * FROM user_templates WHERE user_id = ? ORDER BY id DESC", (user_id,))


def add_template(user_id: int, title: str, data: str) -> bool:
    """False — уже сохранено MAX_TEMPLATES."""
    if len(user_templates(user_id)) >= MAX_TEMPLATES:
        return False
    conn.execute("INSERT INTO user_templates (user_id, title, data) VALUES (?, ?, ?)", (user_id, title, data))
    conn.commit()
    return True


def del_template(user_id: int, template_id: int):
    conn.execute("DELETE FROM user_templates WHERE user_id = ? AND id = ?", (user_id, template_id))
    conn.commit()


# ---------- реферальная программа ----------

def set_referrer(user_id: int, ref_by: int):
    """Запоминаем, кто пригласил. Только один раз и только тех, кто ещё не делал видео."""
    conn.execute("UPDATE users SET ref_by = ? WHERE user_id = ? AND user_id != ? AND ref_by IS NULL "
                 "AND EXISTS (SELECT 1 FROM users WHERE user_id = ?) "
                 "AND NOT EXISTS (SELECT 1 FROM videos WHERE user_id = ?)", (ref_by, user_id, ref_by, ref_by, user_id))
    conn.commit()


def reward_referrer(user_id: int) -> int | None:
    """Друг сделал ролик: один раз начисляет награду пригласившему и возвращает его id."""
    cur = conn.execute("UPDATE users SET ref_paid = 1 WHERE user_id = ? AND ref_by IS NOT NULL AND ref_paid = 0", (user_id,))
    if not cur.rowcount:
        return None
    ref_by = get_user(user_id)["ref_by"]
    add_credits(ref_by, plans.REF_CREDITS)
    return ref_by


def get_fixes(user_id: int) -> list[tuple[str, str]]:
    return [(r["wrong"], r["right"]) for r in conn.execute("SELECT wrong, right FROM user_fixes WHERE user_id = ?",
                                                           (user_id,))]


def add_fix(user_id: int, wrong: str, right: str):
    conn.execute("INSERT OR REPLACE INTO user_fixes (user_id, wrong, right) VALUES (?, ?, ?)", (user_id, wrong, right))
    conn.commit()


SESSION_DAYS = 7  # сколько дней помним последний ролик для правок


def save_session(user_id: int, data: str):
    conn.execute("INSERT OR REPLACE INTO sessions (user_id, data, saved) VALUES (?, ?, ?)", (user_id, data, now()))
    conn.execute("DELETE FROM sessions WHERE saved < ?", ((datetime.now() - timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds"),))
    conn.commit()


def load_session(user_id: int) -> str | None:
    since = (datetime.now() - timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
    row = conn.execute("SELECT data FROM sessions WHERE user_id = ? AND saved >= ?", (user_id, since)).fetchone()
    return row["data"] if row else None


def drop_session(user_id: int):
    conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    conn.commit()


def query(sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    return conn.execute(sql, args).fetchall()


def stats() -> list[tuple[str, int]]:
    """Главные цифры бота: [(подпись, число)] — для админ-панели и /stats в Telegram."""
    today = date.today().isoformat()
    week = (date.today() - timedelta(days=7)).isoformat()
    month = (date.today() - timedelta(days=30)).isoformat()
    one = lambda sql, *a: query(sql, a)[0][0] or 0  # noqa: E731
    return [
        ("Пользователей", one("SELECT COUNT(*) FROM users")),
        ("Новых за 7 дней", one("SELECT COUNT(*) FROM users WHERE created >= ?", week)),
        ("Активны сегодня", one("SELECT COUNT(*) FROM users WHERE last_seen >= ?", today)),
        ("Pro сейчас", one("SELECT COUNT(*) FROM users WHERE pro_until > ?", datetime.now().isoformat())),
        ("Видео всего", one("SELECT COUNT(*) FROM videos WHERE is_edit = 0")),
        ("Видео сегодня", one("SELECT COUNT(*) FROM videos WHERE is_edit = 0 AND created >= ?", today)),
        ("Правок всего", one("SELECT COUNT(*) FROM videos WHERE is_edit = 1")),
        ("Ошибок за 7 дней", one("SELECT COUNT(*) FROM videos WHERE status = 'error' AND created >= ?", week)),
        ("Заработано ⭐", one("SELECT SUM(stars) FROM payments")),
        ("⭐ за 30 дней", one("SELECT SUM(stars) FROM payments WHERE created >= ?", month)),
    ]
