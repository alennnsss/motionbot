"""Админ-панель (мини-CRM) в браузере: http://localhost:8080

Пользователи, их видео, оплаты, выдача Pro, блокировка, заметки, сообщения и рассылка.
Работает внутри бота (тот же процесс), вход по паролю ADMIN_PASSWORD из .env.
"""

import asyncio
import json
import secrets
from datetime import date, datetime, timedelta
from html import escape

from aiohttp import web

import db
from config import ADMIN_PASSWORD

SESSIONS: set[str] = set()
bot = None  # бот передаётся из bot.py при запуске

CSS = """
*{box-sizing:border-box}body{margin:0;font:15px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;background:#f4f5f7;color:#1d1f24}
header{background:#1d1f24;color:#fff;padding:12px 20px;display:flex;gap:18px;align-items:center;flex-wrap:wrap}
header b{margin-right:12px}header a{color:#cfd3dc;text-decoration:none}header a:hover{color:#fff}
main{max-width:1150px;margin:0 auto;padding:20px}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px;margin-bottom:20px}
.card{background:#fff;border-radius:10px;padding:14px 16px;box-shadow:0 1px 2px #0001}
.card .n{font-size:26px;font-weight:700}.card .l{color:#6b7080;font-size:13px}
table{width:100%;border-collapse:collapse;background:#fff;border-radius:10px;overflow:hidden;box-shadow:0 1px 2px #0001;margin-bottom:20px}
th,td{padding:8px 10px;text-align:left;border-bottom:1px solid #eceef2;font-size:14px;vertical-align:top}
th{background:#fafbfc;color:#6b7080;font-weight:600}tr:hover td{background:#fafbff}
a{color:#2f6bff}.tag{display:inline-block;padding:1px 8px;border-radius:20px;font-size:12px;background:#eceef2}
.ok{background:#dff5e3;color:#16702b}.err{background:#fde2e1;color:#a4231c}.pro{background:#fff1c2;color:#7a5b00}
form.inline{display:inline-flex;gap:6px;align-items:center;margin:4px 12px 4px 0}
input,textarea,button{font:inherit;padding:7px 10px;border:1px solid #d4d7de;border-radius:8px}
button{background:#2f6bff;color:#fff;border:0;cursor:pointer}button.red{background:#d93025}
.box{background:#fff;border-radius:10px;padding:16px;box-shadow:0 1px 2px #0001;margin-bottom:20px}
.bars{display:flex;gap:4px;align-items:flex-end;height:120px}.bars div{flex:1;background:#2f6bff;border-radius:4px 4px 0 0;min-height:2px;position:relative}
.bars span{position:absolute;bottom:-20px;left:0;right:0;text-align:center;font-size:11px;color:#6b7080}
pre{white-space:pre-wrap;font-size:12px;margin:0;max-height:120px;overflow:auto}
"""


def page(title: str, body: str) -> web.Response:
    html = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} · MotionBot</title><style>{CSS}</style></head><body>
<header><b>🎬 MotionBot</b><a href="/">Обзор</a><a href="/users">Пользователи</a><a href="/videos">Видео</a>
<a href="/payments">Оплаты</a><a href="/broadcast">Рассылка</a><a href="/logout" style="margin-left:auto">Выйти</a></header>
<main><h2>{escape(title)}</h2>{body}</main></body></html>"""
    return web.Response(text=html, content_type="text/html")


def user_label(r) -> str:
    name = escape(r["first_name"] or "")
    uname = f" @{escape(r['username'])}" if r["username"] else ""
    return f'<a href="/user/{r["user_id"]}">{name or r["user_id"]}{uname}</a>'


def plan_tag(r) -> str:
    if r["blocked"]:
        return '<span class="tag err">заблокирован</span>'
    if r["pro_until"] and datetime.fromisoformat(r["pro_until"]) > datetime.now():
        return f'<span class="tag pro">Pro до {r["pro_until"][:10]}</span>'
    return '<span class="tag">Free</span>'


# ---------- вход ----------

@web.middleware
async def auth(request: web.Request, handler):
    if request.path in ("/login",) or request.cookies.get("mb_session") in SESSIONS:
        return await handler(request)
    raise web.HTTPFound("/login")


async def login(request: web.Request):
    error = ""
    if request.method == "POST":
        form = await request.post()
        if secrets.compare_digest(str(form.get("password", "")), ADMIN_PASSWORD):
            token = secrets.token_hex(16)
            SESSIONS.add(token)
            resp = web.HTTPFound("/")
            resp.set_cookie("mb_session", token, httponly=True, samesite="Strict", max_age=7 * 86400)
            raise resp
        error = '<p style="color:#d93025">Неверный пароль</p>'
    return page("Вход", f"""<form method="post" class="box" style="max-width:360px">{error}
        <p><input type="password" name="password" placeholder="Пароль из .env" autofocus style="width:100%"></p>
        <button>Войти</button></form>""")


async def logout(request: web.Request):
    SESSIONS.discard(request.cookies.get("mb_session"))
    raise web.HTTPFound("/login")


# ---------- обзор ----------

async def dashboard(request: web.Request):
    today = date.today().isoformat()
    week = (date.today() - timedelta(days=7)).isoformat()
    one = lambda sql, *a: db.query(sql, a)[0][0] or 0  # noqa: E731
    cards = [
        ("Пользователей", one("SELECT COUNT(*) FROM users")),
        ("Новых за 7 дней", one("SELECT COUNT(*) FROM users WHERE created >= ?", week)),
        ("Активны сегодня", one("SELECT COUNT(*) FROM users WHERE last_seen >= ?", today)),
        ("Pro сейчас", one("SELECT COUNT(*) FROM users WHERE pro_until > ?", datetime.now().isoformat())),
        ("Видео всего", one("SELECT COUNT(*) FROM videos WHERE is_edit = 0")),
        ("Видео сегодня", one("SELECT COUNT(*) FROM videos WHERE is_edit = 0 AND created >= ?", today)),
        ("Правок всего", one("SELECT COUNT(*) FROM videos WHERE is_edit = 1")),
        ("Ошибок за 7 дней", one("SELECT COUNT(*) FROM videos WHERE status = 'error' AND created >= ?", week)),
        ("Заработано ⭐", one("SELECT SUM(stars) FROM payments")),
        ("⭐ за 30 дней", one("SELECT SUM(stars) FROM payments WHERE created >= ?",
                              (date.today() - timedelta(days=30)).isoformat())),
    ]
    html = '<div class="cards">' + "".join(f'<div class="card"><div class="n">{n}</div><div class="l">{l}</div></div>'
                                           for l, n in cards) + "</div>"

    days = [(date.today() - timedelta(days=i)) for i in range(13, -1, -1)]
    counts = {r[0]: r[1] for r in db.query(
        "SELECT substr(created, 1, 10), COUNT(*) FROM videos WHERE created >= ? GROUP BY 1", (days[0].isoformat(),))}
    top = max(counts.values(), default=1) or 1
    bars = "".join(f'<div style="height:{counts.get(d.isoformat(), 0) / top * 100:.0f}%" '
                   f'title="{d:%d.%m}: {counts.get(d.isoformat(), 0)}"><span>{d:%d}</span></div>' for d in days)
    html += f'<div class="box"><b>Видео по дням (14 дней)</b><div class="bars" style="margin:14px 0 24px">{bars}</div></div>'
    html += "<h3>Последние видео</h3>" + videos_table(db.query(
        "SELECT v.*, u.username, u.first_name, u.user_id FROM videos v LEFT JOIN users u USING(user_id) "
        "ORDER BY v.id DESC LIMIT 10"))
    return page("Обзор", html)


def videos_table(rows) -> str:
    out = "<table><tr><th>#</th><th>Когда</th><th>Пользователь</th><th>Длина</th><th>Что</th><th>Статус</th></tr>"
    for r in rows:
        opts = json.loads(r["options"] or "{}")
        what = ", ".join(k for k in ("auto", "cut_silence", "subtitles", "music", "photos", "color", "cta") if opts.get(k))
        status = ('<span class="tag ok">готово</span>' if r["status"] == "done" else
                  f'<span class="tag err" title="{escape(r["error"] or "")}">ошибка</span>' if r["status"] == "error"
                  else '<span class="tag">в очереди</span>')
        kind = " ✏️" if r["is_edit"] else ""
        out += (f'<tr><td>{r["id"]}{kind}</td><td>{r["created"].replace("T", " ")[:16]}</td><td>{user_label(r)}</td>'
                f'<td>{(r["duration"] or 0):.0f} с</td><td>{escape(what)}</td><td>{status}</td></tr>')
    return out + "</table>"


# ---------- пользователи ----------

async def users(request: web.Request):
    q = request.query.get("q", "").strip()
    sql = ("SELECT u.*, (SELECT COUNT(*) FROM videos v WHERE v.user_id = u.user_id AND is_edit = 0) AS videos, "
           "(SELECT SUM(stars) FROM payments p WHERE p.user_id = u.user_id) AS stars FROM users u")
    args = ()
    if q:
        sql += " WHERE CAST(user_id AS TEXT) LIKE ? OR username LIKE ? OR first_name LIKE ?"
        args = (f"%{q}%",) * 3
    rows = db.query(sql + " ORDER BY last_seen DESC LIMIT 500", args)
    html = f'<form class="inline"><input name="q" value="{escape(q)}" placeholder="Имя, @username или ID"><button>Найти</button></form>'
    html += "<table><tr><th>Пользователь</th><th>ID</th><th>Тариф</th><th>Видео</th><th>Оплатил ⭐</th>" \
            "<th>Был</th><th>Заметка</th></tr>"
    for r in rows:
        html += (f'<tr><td>{user_label(r)}</td><td>{r["user_id"]}</td><td>{plan_tag(r)}</td><td>{r["videos"]}</td>'
                 f'<td>{r["stars"] or 0}</td><td>{(r["last_seen"] or "").replace("T", " ")[:16]}</td>'
                 f'<td>{escape(r["note"] or "")}</td></tr>')
    return page(f"Пользователи ({len(rows)})", html + "</table>")


async def user_detail(request: web.Request):
    uid = int(request.match_info["uid"])
    rows = db.query("SELECT * FROM users WHERE user_id = ?", (uid,))
    if not rows:
        raise web.HTTPNotFound()
    u = rows[0]
    msg = request.query.get("msg", "")
    html = f'<p style="color:#16702b">{escape(msg)}</p>' if msg else ""
    html += f"""<div class="box"><p><b>{escape(u["first_name"] or "")}</b> {("@" + escape(u["username"])) if u["username"] else ""}
      · ID {uid} · {plan_tag(u)} · разовых видео: {u["credits"]} · видео с нуля: {u["scratch"]} · бесплатных использовано: {u["free_used"]} · сегодня: {u["used_today"]}<br>
      Впервые: {(u["created"] or "")[:16].replace("T", " ")} · Был: {(u["last_seen"] or "")[:16].replace("T", " ")}</p>
      <form class="inline" method="post" action="/user/{uid}/pro"><input name="days" type="number" value="30" style="width:80px">
        <button>Выдать Pro (дней)</button></form>
      <form class="inline" method="post" action="/user/{uid}/credits"><input name="n" type="number" value="5" style="width:80px">
        <button>Добавить видео</button></form>
      <form class="inline" method="post" action="/user/{uid}/block">
        <button class="{"" if u["blocked"] else "red"}">{"Разблокировать" if u["blocked"] else "Заблокировать"}</button></form>
      <form method="post" action="/user/{uid}/note" style="margin-top:10px;display:flex;gap:6px">
        <input name="note" value="{escape(u["note"] or "")}" placeholder="Заметка о клиенте" style="flex:1"><button>Сохранить</button></form>
      <form method="post" action="/user/{uid}/message" style="margin-top:10px;display:flex;gap:6px">
        <input name="text" placeholder="Сообщение пользователю в Telegram" style="flex:1"><button>Отправить</button></form></div>"""
    words = db.get_words(uid)
    fixes = db.get_fixes(uid)
    if words or fixes:
        html += (f'<div class="box">📖 Словарь: {escape(", ".join(words)) or "—"}<br>'
                 f'✏️ Исправления: {escape(", ".join(f"{a} → {b}" for a, b in fixes)) or "—"}</div>')
    html += "<h3>Видео</h3>" + videos_table(db.query(
        "SELECT v.*, u.username, u.first_name, u.user_id FROM videos v LEFT JOIN users u USING(user_id) "
        "WHERE v.user_id = ? ORDER BY v.id DESC LIMIT 100", (uid,)))
    html += "<h3>Оплаты</h3>" + payments_table(db.query(
        "SELECT p.*, u.username, u.first_name, u.blocked, u.pro_until FROM payments p LEFT JOIN users u USING(user_id) "
        "WHERE p.user_id = ? ORDER BY p.id DESC", (uid,)))
    return page("Пользователь", html)


async def user_action(request: web.Request):
    uid, action = int(request.match_info["uid"]), request.match_info["action"]
    form = await request.post()
    msg = "Готово"
    if action == "pro":
        db.add_pro_days(uid, int(form.get("days") or 0))
        msg = f"Выдан Pro на {form.get('days')} дн."
    elif action == "credits":
        db.add_credits(uid, int(form.get("n") or 0))
        msg = f"Добавлено видео: {form.get('n')}"
    elif action == "block":
        db.set_blocked(uid, not db.is_blocked(uid))
        msg = "Заблокирован" if db.is_blocked(uid) else "Разблокирован"
    elif action == "note":
        db.set_note(uid, str(form.get("note", ""))[:500])
    elif action == "message":
        text = str(form.get("text", "")).strip()
        if text:
            try:
                await bot.send_message(uid, text)
                msg = "Сообщение отправлено"
            except Exception as e:
                msg = f"Не отправлено: {e}"
    raise web.HTTPFound(f"/user/{uid}?msg={msg}")


# ---------- видео, оплаты, рассылка ----------

async def videos(request: web.Request):
    only_errors = request.query.get("errors") == "1"
    rows = db.query("SELECT v.*, u.username, u.first_name, u.user_id FROM videos v LEFT JOIN users u USING(user_id) "
                    + ("WHERE v.status = 'error' " if only_errors else "") + "ORDER BY v.id DESC LIMIT 300")
    html = '<p><a href="/videos">Все</a> · <a href="/videos?errors=1">Только ошибки</a></p>' + videos_table(rows)
    if only_errors:
        html += "".join(f'<div class="box"><b>#{r["id"]}</b><pre>{escape(r["error"] or "")}</pre></div>' for r in rows[:30])
    return page("Видео", html)


def payments_table(rows) -> str:
    out = "<table><tr><th>Когда</th><th>Пользователь</th><th>Что</th><th>⭐</th><th>ID платежа</th></tr>"
    for r in rows:
        out += (f'<tr><td>{r["created"].replace("T", " ")[:16]}</td><td>{user_label(r)}</td><td>{escape(r["product"])}</td>'
                f'<td>{r["stars"]}</td><td style="font-size:12px">{escape(r["charge_id"] or "")}</td></tr>')
    return out + "</table>"


async def payments(request: web.Request):
    rows = db.query("SELECT p.*, u.username, u.first_name FROM payments p LEFT JOIN users u USING(user_id) "
                    "ORDER BY p.id DESC LIMIT 500")
    total = sum(r["stars"] or 0 for r in rows)
    return page(f"Оплаты · всего {total} ⭐", payments_table(rows))


async def broadcast(request: web.Request):
    result = ""
    if request.method == "POST":
        text = str((await request.post()).get("text", "")).strip()
        if text:
            sent = failed = 0
            for r in db.query("SELECT user_id FROM users WHERE COALESCE(blocked, 0) = 0"):
                try:
                    await bot.send_message(r["user_id"], text)
                    sent += 1
                except Exception:
                    failed += 1  # пользователь заблокировал бота
                await asyncio.sleep(0.05)  # Telegram разрешает ~30 сообщений в секунду
            result = f'<p style="color:#16702b">Отправлено: {sent}, не дошло: {failed}</p>'
    count = db.query("SELECT COUNT(*) FROM users WHERE COALESCE(blocked, 0) = 0")[0][0]
    return page("Рассылка", f"""{result}<form method="post" class="box">
        <p>Сообщение уйдёт всем пользователям бота ({count}), кроме заблокированных.</p>
        <textarea name="text" rows="6" style="width:100%" placeholder="Текст рассылки"></textarea>
        <p><button onclick="return confirm('Отправить всем?')">Отправить всем</button></p></form>""")


def create_app(telegram_bot) -> web.Application:
    global bot
    bot = telegram_bot
    app = web.Application(middlewares=[auth])
    app.add_routes([
        web.get("/login", login), web.post("/login", login), web.get("/logout", logout),
        web.get("/", dashboard), web.get("/users", users), web.get("/user/{uid}", user_detail),
        web.post("/user/{uid}/{action}", user_action), web.get("/videos", videos), web.get("/payments", payments),
        web.get("/broadcast", broadcast), web.post("/broadcast", broadcast),
    ])
    return app


async def start(telegram_bot, host: str, port: int):
    runner = web.AppRunner(create_app(telegram_bot))
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
