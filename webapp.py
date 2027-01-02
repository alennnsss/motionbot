"""Приложение в Telegram (Mini App): загрузка видео, шаблоны, архив, редактор субтитров, новости, баланс.

Страница лежит в app/, здесь её API. Работает внутри бота (тот же процесс) и только если задан WEBAPP_URL.
Кто пришёл, узнаём из подписи Telegram (initData): без неё API не отвечает.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import shutil
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiogram.types import LabeledPrice
from aiogram.utils.web_app import safe_parse_webapp_init_data
from aiohttp import web

import ai
import db
import editor
import news
import plans
import styles
import subs
import templates
from config import ADMIN_IDS, BASE_DIR, BOT_TOKEN, FONTS_DIR, MUSIC_DIR, PREVIEWS_DIR, WORK_DIR, WORKERS

log = logging.getLogger("motionbot.app")
core = None  # модуль bot.py: он запущен как __main__, поэтому передаёт себя сам, а не импортируется

APP_DIR = BASE_DIR / "app"
MEDIA_DIR = WORK_DIR / "media"  # копии готовых роликов для просмотра
MEDIA_KEEP = 40  # сколько роликов держать: около 15 МБ каждый
CHUNK_MB = 2  # видео приходит частями: обрыв связи не начинает загрузку заново; с телефона 8 МБ шли больше минуты
LOGIN_HOURS = 24
_touched: dict[int, float] = {}  # пользователь → когда последний раз записали, что он заходил
# что можно менять из приложения; значения проверяет ai._valid, как и ответы ИИ
OPTIONS = {"cut_silence", "remove_fillers", "audio_clean", "subtitles", "music", "music_track", "music_volume", "sfx", "ai_plan",
           "facts", "term_images", "hook", "hook_text", "cta", "cta_text", "color", "aspect", "max_len", "language", "sub_lang",
           "reframe", *templates.FIELDS}
VIDEO_HEADS = (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")  # mp4 и mov; webm и mkv узнаём по EBML


def fail(status: int, text: str, **extra) -> web.Response:
    return web.json_response({"error": text, **extra}, status=status)


PATHS = ("/app/", "/api/", "/media/", "/fonts/", "/previews/", "/music/")  # всё остальное на общем порту — админ-панель


@web.middleware
async def auth(request: web.Request, handler):
    if not request.path.startswith(PATHS):
        return await handler(request)
    if request.path.startswith("/api/"):
        try:
            data = safe_parse_webapp_init_data(BOT_TOKEN, request.headers.get("Authorization", "").removeprefix("tma "))
            if not data.user or datetime.now(timezone.utc) - data.auth_date > timedelta(hours=LOGIN_HOURS):
                raise ValueError("старый вход")
        except (ValueError, KeyError, TypeError):
            return fail(401, "Вход устарел. Закрой приложение и открой его из бота ещё раз.")
        user = data.user
        if time.time() - _touched.get(user.id, 0) > 60:  # страница спрашивает состояние раз в 3 секунды: писать на диск каждый раз незачем
            _touched[user.id] = time.time()
            db.touch_user(user.id, user.username, user.first_name)
        if db.is_blocked(user.id):
            return fail(403, "Доступ закрыт. Напиши в поддержку: /support")
        request["uid"] = user.id
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except (ValueError, KeyError, TypeError, OverflowError, AttributeError) as e:  # кривой запрос, а не сбой сервера
        log.warning("Запрос %s не разобран: %r", request.path, e)
        return fail(400, "Не получилось прочитать запрос. Обнови приложение.")


# ---------- состояние ----------

def media_link(kind: str, video_id: int) -> str:
    """Тег <video> не умеет слать подпись Telegram, поэтому ссылка подписана сама и живёт 6 часов."""
    until = int(time.time() // 3600 + 6) * 3600  # ровный час: ссылка не меняется при каждом обновлении экрана
    return f"/media/{kind}/{video_id}?until={until}&sig={_sign(kind, video_id, until)}"


def _sign(kind: str, video_id: int, until: int) -> str:
    return hmac.new(BOT_TOKEN.encode(), f"media:{kind}:{video_id}:{until}".encode(), hashlib.sha256).hexdigest()[:32]


def cost_text(s) -> tuple[bool, str]:
    """Что спишется за монтаж — показываем до нажатия кнопки."""
    if s.has_result:
        return True, "Правки бесплатные"
    ok, reason, charge = db.check_scratch(s.user_id) if s.script else db.check_quota(s.user_id, s.duration)
    names = {"free": "Бесплатное видео", "pro": "Входит в Pro", "credit": "Спишется 1 видео с баланса",
             "scratch": "Спишется 1 видео с нуля", "": "Бесплатно"}
    return ok, names[charge] if ok else reason.replace(" Купить Pro или разовое видео: /plans", "").replace(" Купить: /plans", "")


def session_state(uid: int) -> dict | None:
    s = core.current(uid)
    if not s:
        return None
    ok, cost = cost_text(s)
    place = next((i for i, x in enumerate(core.queue._queue) if x is s), None)
    step = s.step if place is None else f"Видео в очереди, перед тобой: {place + WORKERS}"  # ждут те, кому не хватило сборщика
    return {
        "busy": s.busy, "step": step, "error": s.error, "has_result": s.has_result, "duration": s.duration, "script": bool(s.script),
        "template": s.options.template, "options": {k: getattr(s.options, k) for k in sorted(OPTIONS)},
        "can_start": ok, "cost": cost, "video": media_link("video", s.video_id) if s.has_result and not s.busy else "",
        "can_edit_subs": bool(s.has_result and s.lines and not s.busy),
    }


def user_state(uid: int) -> dict:
    u = db.get_user(uid)
    free = max(plans.FREE_VIDEOS - u["free_used"], 0)
    return {
        "admin": uid in ADMIN_IDS, "pro_until": u["pro_until"][:10] if db.is_pro(u) else "", "used_today": u["used_today"],
        "free_left": free, "next_free": "" if free or not plans.FREE_VIDEOS else db.next_free(u), "credits": u["credits"], "scratch": u["scratch"],
        "can_upload": free > 0 or db.is_paid(uid),
        "max_mb": plans.LINK_MAX_MB if db.is_paid(uid) else plans.APP_FREE_MB,
    }


def state(uid: int) -> dict:
    return {"user": user_state(uid), "session": session_state(uid),
            "my_templates": [{"id": r["id"], "title": r["title"], "options": json.loads(r["data"])} for r in db.user_templates(uid)]}


async def get_state(request: web.Request):
    return web.json_response(state(request["uid"]))


async def get_catalog(request: web.Request):
    """Всё, что не меняется: шаблоны, стили, шрифты, треки, тарифы, новости."""
    return web.json_response({
        "chunk": CHUNK_MB * 1024 * 1024,
        "templates": [{"key": k, "title": t, "about": about, "options": o} for k, (t, about, o) in templates.TEMPLATES.items()],
        "presets": [{"key": k, "title": t.split(" ", 1)[1], "options": o} for k, (t, o) in subs.PRESETS.items()],
        "anims": [{"key": k, "title": v.split(" ", 1)[1] if k != "none" else v} for k, v in subs.ANIMATION_NAMES.items()],
        "fonts": [{"title": t, "file": f, "bold": name in styles.BOLD} for t, name, f in styles.FONTS],
        "colors": [{"title": t, "key": k, "hex": h} for t, k, h in styles.COLORS],
        "tracks": [{"key": p.name, "title": p.stem.split(" ", 1)[-1]} for p in editor.music_tracks()],
        "plans": [{"key": k, "title": p["title"], "about": p["description"], "stars": p["stars"]} for k, p in plans.PRODUCTS.items()],
        "free": f"{plans.FREE_VIDEOS} видео до {plans.FREE_MAX_SEC} секунд раз в {plans.FREE_DAYS} дней" if plans.FREE_VIDEOS else "",
        "news": [{"date": d, "title": t, "items": i} for d, t, i in news.NEWS],
        "features": [{"title": t, "about": a} for t, a in news.FEATURES],
    })


# ---------- загрузка видео ----------

uploads: dict[int, dict] = {}  # пользователь → {"dir", "size", "got", "busy", "at"}


def drop_upload(uid: int):
    up = uploads.pop(uid, None)
    if up:
        shutil.rmtree(up["dir"], ignore_errors=True)


async def upload(request: web.Request):
    """Одна часть видео: ?offset=сколько уже отправлено&size=весь файл. Не с того места — 409 и правильное место."""
    uid, offset, size = request["uid"], int(request.query["offset"]), int(request.query["size"])
    s = core.current(uid)
    if s and s.busy:
        return fail(409, "Прошлое видео ещё монтируется. Дождись его и загрузи новое.")
    if offset == 0:
        ok, reason, _ = db.check_quota(uid, 0)
        if not ok:
            return fail(402, reason.replace(" Купить Pro или разовое видео: /plans", ""))
        max_mb = user_state(uid)["max_mb"]
        if not 0 < size <= max_mb * 1024 * 1024:
            return fail(413, f"Видео тяжелее {max_mb} МБ. " + ("Сожми его и попробуй снова." if db.is_paid(uid) else
                                                               f"Для купивших видео или Pro — до {plans.LINK_MAX_MB} МБ."))
        for other in [u for u, up in uploads.items() if u == uid or time.time() - up["at"] > 3600]:
            drop_upload(other)
        if shutil.disk_usage(WORK_DIR).free < size * 3:
            return fail(507, "На сервере сейчас мало места. Попробуй через несколько минут.")
        uploads[uid] = {"dir": core.new_workdir(), "size": size, "got": 0, "busy": False, "at": time.time()}
    up = uploads.get(uid)
    if not up or up["size"] != size:
        return fail(410, "Загрузка прервалась, начни её заново.")
    if up["busy"] or offset != up["got"]:
        return fail(409, "Часть уже получена", offset=up["got"])
    path = up["dir"] / "input.part"
    up["busy"], up["at"] = True, time.time()
    try:
        got = offset
        with open(path, "r+b" if path.exists() else "wb") as f:
            f.seek(offset)  # оборванная часть перезапишется
            async for data in request.content.iter_chunked(256 * 1024):
                got += len(data)
                if got > size or got - offset > CHUNK_MB * 1024 * 1024:
                    return fail(413, "Часть видео больше заявленной")
                f.write(data)
        up["got"] = got
    finally:
        up["busy"] = False
    if got < size:
        return web.json_response({"offset": got})

    uploads.pop(uid, None)  # файл целиком здесь, дальше это обычный ролик
    workdir = up["dir"]
    try:
        with open(path, "rb") as f:
            head = f.read(8)
        if head[4:8] not in VIDEO_HEADS and head[:4] != b"\x1aE\xdf\xa3":  # плейлист под видом видео заставил бы ffmpeg читать чужие файлы
            raise ValueError("не видео")
        path.rename(workdir / "input.mp4")
        duration = await asyncio.to_thread(editor.get_duration, workdir / "input.mp4")
        await asyncio.to_thread(editor.frame_sizes, workdir / "input.mp4", "orig")
    except Exception as e:
        log.warning("Загруженный файл не открылся: %s", e)
        shutil.rmtree(workdir, ignore_errors=True)
        return fail(415, "Этот файл не открывается как видео. Подойдут MP4, MOV и WebM.")
    ok, reason, _ = db.check_quota(uid, duration)
    s = core.current(uid)
    if not ok or (s and s.busy):  # пока грузилось, человек запустил монтаж в чате
        shutil.rmtree(workdir, ignore_errors=True)
        return fail(409 if ok else 402, "Прошлое видео ещё монтируется." if ok else
                    reason.replace(" Купить Pro или разовое видео: /plans", ""))
    core.open_session(uid, uid, core.UPLOAD, duration, workdir)
    return web.json_response(state(uid))


# ---------- монтаж ----------

def set_options(options, values: dict):
    for k, v in values.items():
        if k in OPTIONS and (value := ai._valid(k, v, getattr(options, k))) is not None:
            setattr(options, k, value)


async def montage(request: web.Request):
    """{"template": ключ, "options": {...}, "auto": true — остальное решит ИИ}"""
    uid, data = request["uid"], await request.json()
    s = core.current(uid)
    if not s:
        return fail(409, "Сначала загрузи видео.")
    if s.busy:
        return fail(409, "Это видео уже монтируется.")
    ok, cost = cost_text(s)
    if not ok:
        return fail(402, cost)
    s.stop_waiting()
    if data.get("template") and not core.use_template(uid, s.options, str(data["template"])):
        return fail(404, "Этого шаблона больше нет. Выбери другой.")
    set_options(s.options, data.get("options") or {})
    s.options.auto = "run" if data.get("auto") else "done" if s.options.auto == "done" else ""
    if core.nothing_chosen(s.options):
        return fail(400, "Ничего не выбрано. Включи хотя бы одну настройку.")
    await core.start_job(s)
    return web.json_response(state(uid))


async def add_template(request: web.Request):
    uid, title = request["uid"], str((await request.json())["title"]).strip()[:30]
    s = core.current(uid)
    if not s or not s.has_result:
        return fail(409, "Сначала сделай ролик: сохранится его вид.")
    if not title:
        return fail(400, "Напиши название шаблона.")
    if not core.save_template(s, title):
        return fail(409, f"Можно хранить до {db.MAX_TEMPLATES} шаблонов. Удали лишний.")
    return web.json_response(state(uid))


async def del_template(request: web.Request):
    db.del_template(request["uid"], int(request.match_info["id"]))
    return web.json_response(state(request["uid"]))


# ---------- редактор субтитров ----------

async def get_subs(request: web.Request):
    s = core.current(request["uid"])
    if not s or not s.has_result or not s.lines:
        return fail(409, "Субтитры можно править у последнего готового ролика.")
    return web.json_response({"lines": s.lines["lines"], "duration": s.lines["duration"], "edited": bool(s.options.sub_lines)})


async def save_subs(request: web.Request):
    """{"lines": [{"i", "t0", "t1", "text", "marks"}], "options": {...}} или {"reset": true} — вернуть автоматические."""
    uid, data = request["uid"], await request.json()
    s = core.current(uid)
    if not s or not s.has_result or not s.lines:
        return fail(409, "Субтитры можно править у последнего готового ролика.")
    if s.busy:
        return fail(409, "Ролик ещё монтируется, подожди.")
    lines = []
    if not data.get("reset"):
        rows = data["lines"]
        if len(rows) > 1000 or any(len(str(r["text"])) > 300 for r in rows):
            return fail(400, "Слишком длинные субтитры. Раздели длинные строки.")
        lines = subs.edited_lines([r for r in rows if float(r["t0"]) < s.lines["duration"]], s.lines["lines"])
    o = s.options
    set_options(o, data.get("options") or {})
    o.sub_lines, o.sub_lines_key = lines, s.lines["key"]
    o.subtitles = bool(lines or data.get("reset"))  # удалили все строки — значит, субтитры не нужны
    s.stop_waiting()
    await core.start_job(s)
    return web.json_response(state(uid))


# ---------- архив ----------

async def get_videos(request: web.Request):
    return web.json_response([{
        "id": r["id"], "created": r["created"], "duration": r["duration"], "is_edit": bool(r["is_edit"]),
        "template": json.loads(r["options"] or "{}").get("template", ""),
        "thumb": media_link("thumb", r["id"]) if r["thumb_id"] else "", "video": media_link("video", r["id"]),
    } for r in db.my_videos(request["uid"], 60)])


async def send_video(request: web.Request):
    """Ролик — в чат с ботом: оттуда его можно сохранить и переслать."""
    uid = request["uid"]
    rows = db.query("SELECT file_id FROM videos WHERE id = ? AND user_id = ? AND file_id IS NOT NULL",
                    (int(request.match_info["id"]), uid))
    if not rows:
        return fail(404, "Этого ролика уже нет.")
    try:
        await core.send_ready(uid, rows[0]["file_id"])
    except Exception as e:
        log.warning("Ролик не ушёл в чат user=%s: %s", uid, e)
        return fail(502, "Telegram не принял ролик. Проверь, что бот не заблокирован, и попробуй ещё раз.")
    return web.json_response({"ok": True})


def keep_video(video_id: int, src: Path):
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, MEDIA_DIR / f"{video_id}.mp4")
    for old in sorted(MEDIA_DIR.glob("*.mp4"), key=lambda p: p.stat().st_mtime)[:-MEDIA_KEEP]:
        old.unlink(missing_ok=True)


async def media(request: web.Request):
    kind, video_id, until = request.match_info["kind"], int(request.match_info["id"]), int(request.query["until"])
    if until < time.time() or not hmac.compare_digest(_sign(kind, video_id, until).encode(), request.query["sig"].encode()):
        return fail(403, "Ссылка устарела. Обнови приложение.")
    ext, column = (".mp4", "file_id") if kind == "video" else (".jpg", "thumb_id")
    path = MEDIA_DIR / f"{video_id}{ext}"
    if not path.exists():
        rows = db.query(f"SELECT {column} AS f FROM videos WHERE id = ?", (video_id,))
        if not rows or not rows[0]["f"]:
            raise web.HTTPNotFound()
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        part = MEDIA_DIR / f"{uuid.uuid4().hex}.part"
        try:
            await core.bot.download(rows[0]["f"], destination=part)
            part.rename(path)
        except Exception as e:  # тяжелее 20 МБ Telegram боту не отдаёт: страница предложит отправить ролик в чат
            log.info("Ролик %s не скачался для просмотра: %s", video_id, e)
            part.unlink(missing_ok=True)
            raise web.HTTPNotFound()
    headers = {"Cache-Control": "private, max-age=3600"}
    if "dl" in request.query:  # этих заголовков требует Telegram, чтобы сохранить файл на телефон (downloadFile)
        headers |= {"Content-Disposition": f'attachment; filename="motionbot-{video_id}{ext}"',
                    "Access-Control-Allow-Origin": "https://web.telegram.org"}
    return web.FileResponse(path, headers=headers)


# ---------- оплата ----------

async def invoice(request: web.Request):
    """Счёт в звёздах: оплату примет обычный обработчик бота (on_paid)."""
    key = request.match_info["key"]
    p = plans.PRODUCTS.get(key)
    if not p:
        return fail(404, "Такого тарифа нет.")
    if key == "scratch" and not await asyncio.to_thread(core.scratch.ready):
        return fail(503, core.SCRATCH_OFF)
    link = await core.bot.create_invoice_link(title=p["title"], description=p["description"], payload=key, currency="XTR",
                                              prices=[LabeledPrice(label=p["title"], amount=p["stars"])])
    return web.json_response({"link": link})


async def index(request: web.Request):
    return web.FileResponse(APP_DIR / "index.html", headers={"Cache-Control": "no-cache"})


def create_app(bot_module, app: web.Application | None = None) -> web.Application:
    """app — админ-панель, если у них один порт (на Railway у сервиса один адрес)."""
    global core
    core = bot_module
    app = app or web.Application()
    app.middlewares.append(auth)
    app.add_routes([
        web.get("/app/", index), web.get("/api/state", get_state), web.get("/api/catalog", get_catalog),
        web.post("/api/upload", upload), web.post("/api/montage", montage),
        web.post("/api/templates", add_template), web.delete("/api/templates/{id}", del_template),
        web.get("/api/subs", get_subs), web.post("/api/subs", save_subs),
        web.get("/api/videos", get_videos), web.post("/api/videos/{id}/send", send_video),
        web.post("/api/invoice/{key}", invoice), web.get("/media/{kind:video|thumb}/{id}", media),
        web.static("/app", APP_DIR), web.static("/fonts", FONTS_DIR), web.static("/previews", PREVIEWS_DIR / "templates"),
        web.static("/music", MUSIC_DIR),
    ])
    return app


async def start(bot_module, port: int, app: web.Application | None = None):
    runner = web.AppRunner(create_app(bot_module, app))
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
