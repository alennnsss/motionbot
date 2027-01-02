"""Самопроверка приложения (Mini App): вход, загрузка частями, лимиты, монтаж, редактор субтитров, архив, оплата.
Без сети, на временной базе. Запуск: venv/bin/python tools/webapp_check.py"""

import asyncio
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

TOKEN = "42:TEST"
os.environ.update(DB_PATH=str(Path(tempfile.mkdtemp()) / "test.db"), LIMITS_ENABLED="true", BOT_TOKEN=TOKEN, ADMIN_IDS="900",
                  LOCAL_API_URL="", WEBAPP_URL="https://app.test")  # до импорта db и config
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import admin  # noqa: E402
import bot  # noqa: E402
import db  # noqa: E402
import editor  # noqa: E402
import subs  # noqa: E402
import webapp  # noqa: E402
from aiogram.types import Chat, Message, PhotoSize, Update, User, Video  # noqa: E402
from yarl import URL  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402


def login(uid: int, token: str = TOKEN, at: float | None = None) -> dict:
    data = {"auth_date": str(int(at or time.time())), "user": json.dumps({"id": uid, "first_name": f"U{uid}"})}
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret, "\n".join(f"{k}={v}" for k, v in sorted(data.items())).encode(), hashlib.sha256).hexdigest()
    return {"Authorization": "tma " + urlencode(data)}


def make_video(sec: int) -> bytes:
    path = Path(tempfile.mkdtemp()) / "v.mp4"
    editor.run([editor.FFMPEG, "-y", "-f", "lavfi", "-i", f"testsrc=size=360x640:rate=30:duration={sec}", "-f", "lavfi", "-i",
                f"sine=frequency=300:duration={sec}", "-pix_fmt", "yuv420p", "-shortest", str(path)])
    return path.read_bytes()


async def main():
    sent = []

    async def fake(method, *a, **k):
        name = type(method).__name__
        sent.append((name, method))
        if name == "CreateInvoiceLink":
            return "https://t.me/$inv"
        if name.startswith("Send"):
            thumb = PhotoSize(file_id="THUMB", file_unique_id="t", width=1, height=1)
            video = Video(file_id="DONE", file_unique_id="d", width=1, height=1, duration=5, thumbnail=thumb) if name == "SendVideo" else None
            return Message(message_id=1, date=0, chat=Chat(id=1, type="private"), video=video).as_(bot.bot)
        return True
    type(bot.bot).__call__ = lambda self, method, request_timeout=None: fake(method)
    webapp.CHUNK_MB = 1
    bot.ai.available = lambda *a, **k: False
    client = TestClient(TestServer(webapp.create_app(bot, admin.create_app(bot.bot))))  # как на Railway: один порт с админкой
    await client.start_server()

    async def call(uid, method, path, status=200, **kw):
        r = await client.request(method, path, headers=login(uid), **kw)
        body = await r.json()
        assert r.status == status, (path, r.status, body)
        return body

    async def send(uid, data, status=200):
        for at in range(0, len(data), 1 << 20):
            last = at + (1 << 20) >= len(data)
            body = await call(uid, "POST", f"/api/upload?offset={at}&size={len(data)}", status if last else 200, data=data[at:at + (1 << 20)])
        return body

    async def next_job():
        await bot.handle_job(bot.queue.get_nowait())
        bot.queue.task_done()

    # вход: без подписи, с чужим токеном и со старой подписью не пускаем; страница и файлы открыты всем
    for headers in ({}, {"Authorization": "tma x"}, login(1, "43:OTHER"), login(1, at=time.time() - 2 * 86400)):
        assert (await client.get("/api/state", headers=headers)).status == 401, headers
    assert (await client.get("/app/")).status == 200 and (await client.get("/app/app.js")).status == 200
    assert (await client.get("/previews/expert.mp4")).status == 200
    for path in ("/app/%2e%2e/config.py", "/app/..%2fconfig.py", "/music/%2e%2e/bot.py"):
        r = await client.get(URL(path, encoded=True), allow_redirects=False)
        assert r.status in (302, 403, 404) and b"import" not in await r.read(), (path, r.status)
    # админка на том же порту закрыта паролем, вход в приложение её не открывает
    for path in ("/", "/users", "/videos", "/payments", "/broadcast", "/user/1", "/app/../users", "/app/%2e%2e/users", "/api/%2e%2e/users", "/users/"):
        r = await client.get(URL(path, encoded=True), headers=login(1), allow_redirects=False)
        assert r.status in (302, 401, 403, 404), (path, r.status)
    assert (await client.get("/users", headers=login(900), allow_redirects=False)).headers["Location"] == "/login"
    assert (await client.post("/user/1/pro", allow_redirects=False)).status == 302
    db.touch_user(8, None, "B")
    db.set_blocked(8, True)
    await call(8, "GET", "/api/state", 403)
    catalog = await call(1, "GET", "/api/catalog")
    assert len(catalog["templates"]) == len(bot.templates.TEMPLATES) and all((bot.PREVIEWS_DIR / "templates" / f"{t['key']}.mp4").exists() for t in catalog["templates"])

    # без бесплатных видео: страница знает, что грузить нельзя, и сервер не примет; купившему можно
    webapp.plans.FREE_VIDEOS = 0
    u = (await call(70, "GET", "/api/state"))["user"]
    assert not u["can_upload"] and not u["free_left"] and not u["next_free"], u
    assert (await call(70, "GET", "/api/catalog"))["free"] == ""
    await call(70, "POST", "/api/upload?offset=0&size=10", 402, data=b"x")
    db.conn.execute("UPDATE users SET credits = 1 WHERE user_id = 70")
    assert (await call(70, "GET", "/api/state"))["user"]["can_upload"]
    webapp.plans.FREE_VIDEOS = 1  # остальное проверяем с бесплатным видео

    # загрузка: слишком тяжёлое, не видео, не с того места; обрыв посередине продолжается
    await call(1, "POST", f"/api/upload?offset=0&size={300 << 20}", 413, data=b"x")
    await send(1, b"#EXTM3U\n#EXTINF:1,\nfile:///etc/passwd\n", 415)
    await call(1, "POST", "/api/upload?offset=5&size=10", 410, data=b"x")
    await call(1, "POST", "/api/upload?offset=zz&size=10", 400, data=b"x")
    video = make_video(6)
    pad = video + b"\0\0\0\0" * 300_000  # больше одной части
    await call(1, "POST", f"/api/upload?offset=0&size={len(pad)}", data=pad[:1 << 20])
    body = await call(1, "POST", f"/api/upload?offset=0&size={len(pad) + 1}", data=pad[:1 << 20])  # начал заново другой файл
    assert body["offset"] == 1 << 20
    body = await call(1, "POST", f"/api/upload?offset=7&size={len(pad) + 1}", 409, data=b"x")
    assert body["offset"] == 1 << 20  # страница продолжит отсюда
    body = await send(1, video)
    assert abs(body["session"]["duration"] - 6) < 0.3 and body["session"]["cost"] == "Бесплатное видео" and not webapp.uploads, body
    await send(2, make_video(61), 402)  # бесплатно — до 60 секунд
    assert bot.current(2) is None

    # монтаж: шаблон, свои настройки поверх, мусор от страницы не проходит; ролик монтируется по-настоящему
    s = bot.current(1)
    (s.workdir / "words_input_x.json").touch()
    words = [[0.2, 0.8, " привет"], [0.8, 1.4, " всем"], [2.4, 3.0, " это"], [3.0, 3.6, " тест"]]
    editor._cached_words = lambda *a: [list(w) for w in words]
    await call(1, "POST", "/api/montage", 404, json={"template": "nope"})
    body = await call(1, "POST", "/api/montage", json={"template": "hype", "options": {
        "hook_text": "Привет", "aspect": "9:16", "sub_font": "../x", "custom_music": "/etc/passwd", "cta": False, "sub_pos": "center"}})
    o = s.options
    assert body["session"]["busy"] and (o.template, o.sub_anim, o.aspect, o.cta, o.sub_pos) == ("Хайп", "pop", "9:16", False, "center")
    assert o.sub_font == "Montserrat Black" and not o.custom_music and "sub_font" in o.locked
    assert db.get_user(1)["free_used"] == 1
    await call(1, "POST", "/api/montage", 409, json={})  # второе нажатие
    await call(1, "POST", f"/api/upload?offset=0&size=10", 409, data=b"x")
    await next_job()
    body = (await call(1, "GET", "/api/state"))["session"]
    assert body["has_result"] and body["can_edit_subs"] and not body["error"], (body, s.error)

    # архив: свой ролик видно и он проматывается, чужой не отправить, подделать ссылку нельзя
    [item] = await call(1, "GET", "/api/videos")
    assert item["template"] == "Хайп" and item["thumb"]
    r = await client.get(item["video"], headers={"Range": "bytes=0-99"})
    assert r.status == 206 and len(await r.read()) == 100
    r = await client.head(item["video"] + "&dl=1")  # кнопка «Сохранить»: Telegram требует оба заголовка
    assert r.status == 200 and r.headers["Content-Disposition"] == f'attachment; filename="motionbot-{item["id"]}.mp4"'
    assert r.headers["Access-Control-Allow-Origin"] == "https://web.telegram.org"
    assert "Content-Disposition" not in (await client.head(item["video"])).headers
    assert (await client.get(item["video"].replace("sig=", "sig=0"))).status == 403
    assert (await client.get(item["thumb"].replace("thumb", "video"))).status == 403
    assert await call(2, "GET", "/api/videos") == []
    await call(2, "POST", f"/api/videos/{item['id']}/send", 404)
    sent.clear()
    await call(1, "POST", f"/api/videos/{item['id']}/send")
    assert [n for n, _ in sent] == ["SendVideo"]

    # редактор: слово, выделение, новая строка, удаление; правка бесплатная
    lines = (await call(1, "GET", "/api/subs"))["lines"]
    assert [[w[2] for w in ln] for ln in lines] == [["привет", "всем"], ["это", "тест"]], lines
    await call(2, "GET", "/api/subs", 409)
    rows = [{"i": 0, "t0": 0.2, "t1": 1.4, "text": "Салем всем", "marks": [0]}, {"i": -1, "t0": 4, "t1": 5, "text": "новая строка", "marks": []}]
    await call(1, "POST", "/api/subs", 400, json={"lines": [{"t0": "x"}]})
    assert not s.busy
    await call(1, "POST", "/api/subs", json={"lines": rows, "options": {"sub_hl_color": "red", "sub_pos": "bottom"}})
    await next_job()
    ass = (s.workdir / "subs.ass").read_text(encoding="utf-8")
    assert "САЛЕМ" in ass and "НОВАЯ" in ass and "ТЕСТ" not in ass and not s.error, (ass[-900:], s.error)
    assert db.get_user(1)["free_used"] == 1 and s.lines["lines"][0][0] == [0.2, 0.8, "Салем", True], s.lines
    # правка словом в чате ложится поверх ручных; смена обрезки их сбрасывает и говорит об этом
    await bot.apply_text(s, "замени новая на другая")
    await next_job()
    assert "ДРУГАЯ" in (s.workdir / "subs.ass").read_text(encoding="utf-8"), s.lines
    s.options.sub_words = 1
    await bot.start_job(s)
    await next_job()
    assert [len(ln) for ln in s.lines["lines"]] == [1, 1, 1, 1] and s.lines["lines"][0][0][3] is True, s.lines
    s.options.trim_end = 1
    await bot.start_job(s)
    sent.clear()
    await next_job()
    assert any("без ручных правок" in (getattr(m, "caption", "") or "") for _, m in sent) and not s.options.sub_lines, s.error
    # все строки удалены — субтитров нет; сброс возвращает автоматические
    await call(1, "POST", "/api/subs", json={"lines": []})
    await next_job()
    assert not s.options.subtitles and s.lines["lines"] == []
    await call(1, "POST", "/api/subs", json={"reset": True})
    await next_job()
    assert s.options.subtitles and len(s.lines["lines"]) > 1

    # время строк: наложения и мусор
    old = [[[0, 1, "а", ""], [1, 2, "б", "joy"]]]
    got = subs.edited_lines([{"i": 0, "t0": 0, "t1": 2, "text": "в г", "marks": [1]}, {"i": 9, "t0": 1.5, "t1": 3, "text": "д", "marks": []},
                             {"i": 0, "t0": 5, "t1": 5, "text": "нет"}, {"i": 0, "t0": 6, "t1": float("nan"), "text": "нет"}, {"i": 0, "t0": 7, "t1": 8, "text": " "}], old)
    assert got == [[[0, 1, "в", ""], [1, 2, "г", "joy"]], [[2, 3, "д", ""]]], got

    # свой шаблон: сохранить, увидеть, применить, удалить; чужой недоступен
    body = await call(1, "POST", "/api/templates", json={"title": "  Мой  "})
    [mine] = body["my_templates"]
    assert mine["title"] == "Мой" and mine["options"]["sub_hl_color"] == "red"
    options = editor.EditOptions()
    assert not bot.use_template(2, options, f"my:{mine['id']}") and bot.use_template(1, options, f"my:{mine['id']}")
    assert options.sub_hl_color == "red" and options.template == "Мой"
    await call(2, "DELETE", f"/api/templates/{mine['id']}")
    assert (await call(1, "DELETE", f"/api/templates/{mine['id']}"))["my_templates"] == []

    # «ИИ сам» не трогает то, что задал шаблон
    options = editor.EditOptions()
    bot.use_template(1, options, "expert")
    editor.auto_setup(s.workdir / "input.mp4", s.workdir, options, 6, False, lambda t: None, [])
    assert options.sub_anim == "clean" and options.sub_font == "Inter Tight" and options.hook_style == "behind" and options.auto == "done"

    # приложение открывается из чата: /start, /app и кнопка меню
    for n, text in enumerate(("/start", "/app", bot.BTN_APP)):
        sent.clear()
        user = User(id=1, is_bot=False, first_name="A")
        await bot.dp.feed_update(bot.bot, Update(update_id=n, message=Message(message_id=n + 1, date=0, chat=Chat(id=1, type="private"), from_user=user, text=text)))
        assert sent[-1][1].reply_markup.inline_keyboard[0][0].web_app.url == "https://app.test/app/?tab=make", (text, sent)
    assert any(k.text == bot.BTN_APP for row in bot.MENU.keyboard for k in row)

    # счёт и повторная доставка одной оплаты
    assert (await call(1, "POST", "/api/invoice/one", json={}))["link"]
    await call(1, "POST", "/api/invoice/nope", 404, json={})
    assert db.save_payment(1, "one", 90, "ch") and not db.save_payment(1, "one", 90, "ch")

    # ролик, начатый до обновления бота, открывается (новых полей в нём нет); перезапуск стёр загруженное видео
    data = json.loads(db.load_session(1))
    for k in ("lines", "video_id"):
        data.pop(k)
    data["options"].pop("sub_lines")
    db.save_session(1, json.dumps(data))
    bot.shutil.rmtree(s.workdir)
    bot.sessions.clear()
    s = bot.current(1)
    assert s and s.has_result and not s.lines
    assert not (await call(1, "GET", "/api/state"))["session"]["can_edit_subs"]
    await bot.start_job(s)
    sent.clear()
    await next_job()
    assert any("Загрузи его ещё раз" in (getattr(m, "text", "") or "") and not m.reply_markup for _, m in sent), sent
    bot.shutil.rmtree(s.workdir, ignore_errors=True)
    await client.close()
    print("ok: вход, загрузка частями, шаблоны, монтаж, редактор субтитров, архив, оплата")


asyncio.run(main())
