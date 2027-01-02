"""Самопроверка: монтаж, прерванный перезапуском бота, возвращает попытку; старые зависшие записи только закрываются.
Работает на временной базе. Запуск: venv/bin/python tools/restart_check.py"""

import os
import sys
import tempfile
from pathlib import Path

os.environ["DB_PATH"] = str(Path(tempfile.mkdtemp()) / "test.db")  # до импорта db: настоящую базу не трогаем
os.environ["LIMITS_ENABLED"] = "true"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402

db.get_user(1)
db.consume(1, "free")
assert db.get_user(1)["free_used"] == 1
fresh = db.add_video(1, 30, "{}", False, chat_id=1, charge="free")
old = db.add_video(2, 30, "{}", False, chat_id=2, charge="free")
db.conn.execute("UPDATE videos SET created = '2020-01-01T00:00:00' WHERE id = ?", (old,))
done = db.add_video(3, 30, "{}", False)
db.finish_video(done)

rows = db.take_interrupted()
assert [r["id"] for r in rows] == [fresh], [dict(r) for r in rows]
assert rows[0]["charge"] == "free" and rows[0]["chat_id"] == 1
statuses = {r["id"]: r["status"] for r in db.conn.execute("SELECT id, status FROM videos")}
assert statuses == {fresh: "error", old: "error", done: "done"}, statuses
db.refund(1, rows[0]["charge"])
assert db.get_user(1)["free_used"] == 0
assert db.take_interrupted() == []  # второй перезапуск никого не предупреждает повторно

# последний ролик помним SESSION_DAYS дней
db.save_session(7, "{}")
assert db.load_session(7) == "{}"
db.conn.execute("UPDATE sessions SET saved = '2020-01-01T00:00:00'")
assert db.load_session(7) is None

# бесплатное видео: раз в FREE_DAYS дней
from datetime import datetime, timedelta  # noqa: E402

import plans  # noqa: E402


def used_days_ago(days):
    at = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    db.conn.execute("UPDATE users SET free_at = ? WHERE user_id = 5", (at,))


db.get_user(5)
plans.FREE_VIDEOS = 0
ok, reason, charge = db.check_quota(5, 30)
assert not ok and not charge and "Монтаж платный: одно видео — 90 ⭐" in reason, reason
db.conn.execute("UPDATE users SET credits = 1 WHERE user_id = 5")
assert db.check_quota(5, 30) == (True, "", "credit")  # купленное видео работает
db.conn.execute("UPDATE users SET credits = 0 WHERE user_id = 5")
plans.FREE_VIDEOS = 1
assert db.check_quota(5, 30)[2] == "free"
db.consume(5, "free")
ok, reason, _ = db.check_quota(5, 30)
assert not ok and (datetime.now() + timedelta(days=plans.FREE_DAYS)).strftime("%d.%m") in reason, reason
used_days_ago(plans.FREE_DAYS - 0.01)
assert not db.check_quota(5, 30)[0]
used_days_ago(plans.FREE_DAYS + 0.01)
assert db.check_quota(5, 30)[2] == "free"
db.consume(5, "free")  # новый срок пошёл от сегодняшнего видео, лимит не копится
assert not db.check_quota(5, 30)[0]
print("ok: прерванный монтаж возвращает попытку, старые записи закрыты, повтора нет; бесплатный лимит обновляется")
