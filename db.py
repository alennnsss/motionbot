import sqlite3
from datetime import date, datetime, timedelta

import plans
from config import DB_PATH, LIMITS_ENABLED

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
    """
)


def get_user(user_id: int) -> sqlite3.Row:
    conn.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
    today = date.today().isoformat()
    # новый день — обнуляем счётчик
    conn.execute(
        "UPDATE users SET used_today = 0, day = ? WHERE user_id = ? AND (day IS NULL OR day != ?)",
        (today, user_id, today),
    )
    conn.commit()
    return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()


def is_pro(user: sqlite3.Row) -> bool:
    return bool(user["pro_until"]) and datetime.fromisoformat(user["pro_until"]) > datetime.now()


def check_quota(user_id: int, duration: float) -> tuple[bool, str, bool]:
    """Можно ли обработать видео. Возвращает (можно, причина_отказа, списать_кредит)."""
    if not LIMITS_ENABLED:
        return True, "", False
    user = get_user(user_id)
    pro = is_pro(user)
    daily = plans.PRO_DAILY if pro else plans.FREE_DAILY
    max_sec = plans.PRO_MAX_SEC if pro else plans.FREE_MAX_SEC

    if duration > plans.PRO_MAX_SEC:
        return False, f"Видео длиннее {plans.PRO_MAX_SEC // 60} минут, такие не обрабатываю.", False

    fits_plan = duration <= max_sec and user["used_today"] < daily
    if fits_plan:
        return True, "", False
    if user["credits"] > 0:
        return True, "", True

    if duration > max_sec:
        reason = f"На бесплатном тарифе видео до {max_sec} секунд."
    else:
        reason = f"Лимит на сегодня исчерпан ({daily} видео)."
    return False, reason + " Купить Pro или разовое видео: /plans", False


def consume(user_id: int, use_credit: bool):
    if use_credit:
        conn.execute("UPDATE users SET credits = credits - 1 WHERE user_id = ?", (user_id,))
    else:
        conn.execute("UPDATE users SET used_today = used_today + 1 WHERE user_id = ?", (user_id,))
    conn.commit()


def refund(user_id: int, use_credit: bool):
    if use_credit:
        conn.execute("UPDATE users SET credits = credits + 1 WHERE user_id = ?", (user_id,))
    else:
        conn.execute("UPDATE users SET used_today = MAX(used_today - 1, 0) WHERE user_id = ?", (user_id,))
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


def save_payment(user_id: int, product: str, stars: int, charge_id: str):
    conn.execute(
        "INSERT INTO payments (user_id, product, stars, charge_id, created) VALUES (?, ?, ?, ?, ?)",
        (user_id, product, stars, charge_id, datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()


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
