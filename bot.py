import asyncio
import html
import json
import logging
import os
import re
import resource
import shutil
import sys
import time
import uuid
from urllib.parse import quote
from dataclasses import asdict, dataclass, field
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (BotCommand, BotCommandScopeChat, CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, LabeledPrice, MenuButtonDefault, MenuButtonWebApp, Message, PreCheckoutQuery,
                           ReactionTypeEmoji, ReplyKeyboardMarkup, WebAppInfo)

import admin
import ai
import db
import edits
import editor
import news
import photos
import plans
import scratch
import styles
import subs
import templates
import titles
import webapp
import website
from config import ADMIN_HOST, ADMIN_IDS, ADMIN_PASSWORD, ADMIN_PORT, BOT_TOKEN, DICTIONARY_FILE, PREVIEWS_DIR, LOCAL_API_URL, MAX_DOWNLOAD_MB, MAX_UPLOAD_MB, WEBAPP_PORT, WEBAPP_URL, WORK_DIR, WORKERS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("motionbot")

if not BOT_TOKEN:
    raise SystemExit("Не задан BOT_TOKEN. Скопируй .env.example в .env и впиши токен от @BotFather.")

session = AiohttpSession(api=TelegramAPIServer.from_base(LOCAL_API_URL, is_local=True)) if LOCAL_API_URL else None
bot = Bot(BOT_TOKEN, session=session)
dp = Dispatcher()


@dp.update.outer_middleware()
async def track_users(handler, event, data):
    """Каждое сообщение: запоминаем пользователя для CRM и не пускаем заблокированных."""
    user = data.get("event_from_user")
    if user:
        db.touch_user(user.id, user.username, user.first_name)
        if db.is_blocked(user.id):
            return None
    return await handler(event, data)
b = InlineKeyboardButton


@dataclass
class Session:
    """Последнее видео пользователя: настройки, опрос, папка с исходником (нужна для правок)."""
    user_id: int
    chat_id: int
    file_id: str
    duration: float  # при склейке — общая длина всех видео
    workdir: Path
    extra: list = field(default_factory=list)  # file_id следующих видео: склеиваем с первым по порядку
    options: editor.EditOptions = field(default_factory=editor.EditOptions)
    quiz: list = field(default_factory=list)  # оставшиеся вопросы опроса
    awaiting_music: bool = False  # ждём ссылку или аудиофайл
    awaiting_photos: str = ""  # "user" — ждём фото от клиента, "web" — ждём, что искать
    awaiting_color: bool = False  # ждём свой цвет субтитров (HEX)
    awaiting_ref: str = ""  # "intro" / "cta" — ждём картинку-пример слайда
    screen: str = ""  # открытая группа меню (ключ GROUPS), пусто = главный экран
    awaiting_text: str = ""  # "hook" / "cta" — ждём свой текст заголовка или финального слайда
    charge: str = ""  # что списали за видео (db.check_quota), чтобы вернуть при ошибке
    has_result: bool = False  # ролик уже был готов, дальше идут правки
    busy: bool = False
    video_id: int = 0
    script: dict = field(default_factory=dict)  # сценарий видео с нуля (scratch.clean); пусто = клиент прислал своё видео
    brief: str = ""  # описание, по которому написан сценарий
    sources: list = field(default_factory=list)  # все видео ролика по порядку: file_id или ссылка; из них соберём исходник заново
    files: dict = field(default_factory=dict)  # присланное к ролику: путь → file_id или ссылка
    pending: list = field(default_factory=list)  # правки, присланные во время монтажа
    lines: dict = field(default_factory=dict)  # субтитры готового ролика для редактора: {"key", "duration", "lines"}
    step: str = ""  # что бот делает сейчас и чем кончился сбой — показывает приложение
    error: str = ""
    rerun: bool = False  # настройки изменились во время монтажа: после него смонтировать ещё раз

    def stop_waiting(self):
        """Выходим из всех вопросов на главный экран."""
        self.quiz, self.awaiting_music, self.awaiting_color = [], False, False
        self.awaiting_photos = self.awaiting_text = self.awaiting_ref = self.screen = ""


sessions: dict[int, Session] = {}
queue: asyncio.Queue[Session] = asyncio.Queue()
SAVED = ("chat_id", "file_id", "duration", "script", "brief", "sources", "files", "has_result", "lines", "video_id")
UPLOAD = "upload"  # вместо file_id: видео загружено через приложение, заново его взять негде


def save_session(s: Session):
    """Запоминаем ролик в базе: после перезапуска или чистки диска правка скачает исходник заново сама."""
    data = {k: getattr(s, k) for k in SAVED} | {"workdir": str(s.workdir), "options": asdict(s.options)}
    db.save_session(s.user_id, json.dumps(data, ensure_ascii=False))


def current(user_id: int) -> Session | None:
    """Ролик, с которым человек работает: из памяти, а если бот перезапускался — из базы."""
    if user_id in sessions:
        return sessions[user_id]
    try:
        data = json.loads(db.load_session(user_id) or "null")
        if not data:
            return None
        options = editor.EditOptions()
        for k, v in data["options"].items():  # настройки могли измениться с обновлением бота: чужие пропускаем
            kinds = {type(v), type(getattr(options, k, None))}
            if len(kinds) == 1 or kinds == {int, float}:
                setattr(options, k, v)
        options.replacements = [tuple(r) for r in options.replacements]
        s = Session(user_id=user_id, options=options, workdir=Path(data["workdir"]), extra=data["sources"][1:],
                    **{k: data[k] for k in SAVED if k in data})  # роликам до обновления новых полей не хватает
        s.workdir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        log.warning("Ролик user=%s не восстановился: %s", user_id, e)
        return None
    sessions[user_id] = s
    return s


class SourceLost(RuntimeError):
    """Исходника больше нет, повтор не поможет."""


async def fetch(source: str, dst: Path):
    """Файл по file_id или ссылке. Сначала во временный: оборванная загрузка не должна сойти за готовую при повторе."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_suffix(".part")
    if source == UPLOAD:
        raise SourceLost("Видео загружали через приложение, и оно уже удалено с сервера. Загрузи его ещё раз.")
    if not source.startswith("http"):
        await bot.download(source, destination=part)
        part.rename(dst)
        return
    await asyncio.to_thread(website.check_public, source)
    await asyncio.to_thread(editor.download_video_link, source, part, plans.LINK_MAX_MB)
    part.rename(dst)


async def restore_files(s: Session):
    """Фото, музыка, логотип и примеры, которых нет на диске: скачиваем заново, найденные в интернете ищем ещё раз."""
    for path, source in s.files.items():
        path = Path(path)
        if path.exists():
            continue
        try:
            if path.name.startswith("custom_music") and source.startswith("http"):
                found = await asyncio.to_thread(editor.download_audio_link, source, s.workdir)
                s.options.custom_music = str(found)
            elif path.suffix == ".jpg":
                raw = path.with_suffix(".raw")
                await fetch(source, raw)
                await asyncio.to_thread(photos.to_jpg, raw, path)
                raw.unlink(missing_ok=True)
            else:
                await fetch(source, path)
        except Exception as e:
            log.warning("Файл %s не восстановился: %s", path.name, e)
    lost = [f for f in s.options.photo_files if not Path(f[0]).exists()]
    if lost and s.options.photo_source == "auto":  # их подбирал ИИ по речи — подберёт снова
        s.options.photo_files = [f for f in s.options.photo_files if f not in lost]
        return
    for i, f in enumerate(lost):  # shortcut: фото с сайта клиента без подписи не вернутся; вернём, если хранить их адреса
        if f[1]:
            found = await asyncio.to_thread(photos.search_photos, f[1], 1, s.workdir / "photos", 200 + i, editor.photo_pick(f[1]))
            f[0] = str(found[0]) if found else f[0]


# ---------- Опрос: вопросы, которые задаём после включения опции ----------

CTA_TEXTS = [
    "Подписывайся, дальше ещё интереснее",
    "Ссылка в профиле",
    "Пиши «ХОЧУ» в директ",
]
PHOTO_STYLE_Q = ("photo_style", "🖼 Как показывать картинки поверх видео?",
                 [("🃏 Карточка сверху", "card"), ("⬆️ Верхняя половина кадра", "top"), ("🖥 На весь экран", "full")])
SUB_DETAILS = {"sub_size",  # решает готовый стиль; шрифт и цвет спрашиваем всегда
               "sub_pos", "sub_style", "sub_anim", "sub_hl_color", "sub_words"}


COLOR_Q = ("sub_color", "🎨 А какого цвета буквы? Пример на картинке. «Пропустить» — оставить цвет стиля.",
           [(f"{i}. {name}", key) for i, (name, key, _) in enumerate(styles.COLORS, 1)] + [("🎨 Свой цвет", "custom")],
           PREVIEWS_DIR / "colors.png")


def subtitle_details() -> list:
    """Шрифт, потом цвет, потом детали для ручной настройки (их не спрашиваем, если выбран готовый стиль)."""
    return [
        ("sub_font", "🔤 Какой шрифт? Пример на картинке. «Пропустить» — оставить шрифт стиля.",
         [(f"{i}. {title}", title) for i, (title, _, _) in enumerate(styles.FONTS, 1)],
         PREVIEWS_DIR / "fonts.png"),
        COLOR_Q,
        ("sub_size", "🔠 Какой размер текста?",
         [("Маленький", "S"), ("Средний", "M"), ("Большой", "L"), ("Огромный", "XL")]),
        ("sub_pos", "📍 Где разместить субтитры?",
         [("⬇️ Снизу", "bottom"), ("⏺ По центру", "center"), ("⬆️ Сверху", "top")]),
        ("sub_style", "🔡 Какие буквы?", [("Обычные", "outline"), ("КАПСОМ", "caps")]),
        ("sub_anim", "🎬 Как появляются слова? Все варианты на видео.",
         [(f"{i}. {subs.ANIMATION_NAMES[a]}", a) for i, a in enumerate(subs.ANIMATIONS, 1)],
         PREVIEWS_DIR / "animations.mp4"),
        ("sub_hl_color", "🖍 Цвет подсветки (текущее и важные слова)?",
         [("🟡 Жёлтый", "yellow"), ("🟢 Зелёный", "green"), ("🟠 Оранжевый", "orange"), ("🩷 Розовый", "pink"),
          ("🔵 Голубой", "cyan"), ("🔴 Красный", "red")]),
        ("sub_words", "📝 Сколько слов показывать за раз?",
         [("1 слово (динамично)", 1), ("2–3 слова", 3), ("До 4 слов (спокойно)", 4)]),
    ]



def title_answers(kind: dict) -> list:
    return ([("🤖 Выбери сам", "auto")] + [(f"{i}. {title}", key) for i, (key, (title, _)) in enumerate(kind.items(), 1)]
            + [("🖼 Как на моём фото", "custom")])


def questions_for(option: str) -> list:
    """Список вопросов: (поле настроек, текст вопроса, [(подпись кнопки, значение), ...])"""
    if option == "subtitles":
        return [
            ("sub_preset", "✨ Выбери готовый стиль (пример на картинке) или настрой всё сам.",
             [(title, key) for key, (title, _) in subs.PRESETS.items()] + [("⚙️ Настрою сам", "manual")],
             PREVIEWS_DIR / "styles.png"),
            *subtitle_details(),
            ("sub_keywords", "✨ Выделять важные слова цветом? (делает ИИ)",
             [("✅ Да", True), ("Нет", False)]),
            ("language", "🗣 На каком языке говорят в видео?",
             [("Определить сам", "auto"), ("Русский", "ru"), ("Қазақша", "kk")]),
            ("sub_lang", "🌐 Перевести субтитры? (делает ИИ)",
             [("Нет, как говорят", ""), ("🇷🇺 На русский", "ru"), ("🇰🇿 Қазақшаға", "kk"), ("🇬🇧 На английский", "en")]),
        ]
    if option == "term_images":
        return [PHOTO_STYLE_Q]
    if option == "hook":
        return [("hook_text", "🪝 Заголовок в первые секунды цепляет зрителя, чтобы он не пролистал. Какой поставить?",
                 [("🤖 Придумай сам", ""), ("✍️ Напишу свой", "custom")]),
                ("hook_style", "🎬 Как показать заголовок? Все варианты на видео. Для вариантов с фото найду картинку сам или возьму твою.",
                 title_answers(titles.INTROS), PREVIEWS_DIR / "intros.mp4")]
    if option == "cta":
        return [
            ("cta_text", "🎬 Что написать на финальном слайде?\n\nЛоготип: пришли картинку с подписью «лого» — поставлю над текстом.",
             [("🤖 Придумай по ролику", "")] + [(t, t) for t in CTA_TEXTS] + [("✍️ Свой текст", "custom")]),
            ("cta_style", "🏁 Как показать финал? Все варианты на видео.", title_answers(titles.OUTROS), PREVIEWS_DIR / "outros.mp4"),
            ("cta_bg", "🎨 Цвет фона слайда?",
             [("⚫ Чёрный", "black"), ("⚪ Белый", "white"), ("🟡 Жёлтый", "yellow"), ("🔵 Синий", "blue"),
              ("🟣 Фиолетовый", "purple"), ("🔴 Красный", "red")]),
        ]
    if option == "music":
        tracks = [(f"🎵 {i}. {p.stem.split(' ', 1)[-1]}", p.name) for i, p in enumerate(editor.music_tracks(), 1)]
        return [
            ("music_track", "🎵 Какую музыку поставить?",
             [("🤖 ИИ подберёт под ролик", "ai")] + tracks + [("🎲 Случайную", "random"), ("🔗 Свою: ссылка или файл", "custom")]),
            ("music_volume", "🔊 Насколько громко?", [("Тихо", "low"), ("Средне", "mid"), ("Громко", "high")]),
        ]
    if option == "sfx":
        sounds = [(f"💨 {i}. {p.stem.split(' ', 1)[-1]}", p.name) for i, p in enumerate(editor.sfx_tracks(), 1)]
        return [
            ("sfx_track", "💨 Какой вжух ставить, когда появляется фото? ИИ может сам выбрать звук и расставить "
             "вжухи по смыслу речи, даже без фото.", [("🤖 ИИ сделает сам", "ai")] + sounds + [("🎲 Случайный", "random")]),
            ("sfx_volume", "🔊 Насколько громко?", [("Тихо", "low"), ("Средне", "mid"), ("Громко", "high")]),
        ]
    if option == "photos":
        return [
            ("photo_mode", "🖼 Как показывать фото?",
             [("Поверх видео (всплывают)", "overlay"), ("За человеком (на пару секунд)", "background"),
              ("🔀 Вперемешку: за человеком, на весь экран, карточкой, сверху", "mix")]),
            PHOTO_STYLE_Q,
            ("photo_source", "📥 Откуда взять фото?",
             [("📤 Пришлю сам", "user"), ("🔎 Найду по твоим словам", "web"), ("🤖 Подберу по смыслу речи (ИИ)", "auto")]),
        ]
    if option == "color":
        return [("color_preset", "🎨 Какой цвет картинки?",
                 [("✨ Ярко и сочно", "bright"), ("🌅 Тёплый", "warm"), ("❄️ Холодный", "cold"),
                  ("🎬 Как в кино", "cinema"), ("⚫ Чёрно-белый", "bw")])]
    return []


# ---------- Клавиатуры ----------

BTN_GO, BTN_BALANCE, BTN_VIDEOS = "▶️ Начать монтаж", "👛 Баланс", "🎞 Мои ролики"
BTN_REF, BTN_SUPPORT = "🎁 Реф. программа", "🎧 Поддержка"
BTN_SCRATCH = f"✨ Видео с нуля · {plans.PRODUCTS['scratch']['stars']} ⭐"
BTN_APP = "📱 Приложение"
MENU_BUTTONS = {BTN_GO, BTN_APP, BTN_SCRATCH, BTN_BALANCE, BTN_VIDEOS, BTN_REF, BTN_SUPPORT}
MENU = ReplyKeyboardMarkup(  # постоянное меню под полем ввода
    keyboard=[[KeyboardButton(text=BTN_GO, style="primary")],
              *([[KeyboardButton(text=BTN_APP)]] if WEBAPP_URL else []),  # обычная кнопка: web_app отсюда не передаёт, кто вошёл
              [KeyboardButton(text=BTN_SCRATCH)],
              [KeyboardButton(text=BTN_BALANCE, style="success"), KeyboardButton(text=BTN_VIDEOS, style="primary")],
              [KeyboardButton(text=BTN_REF), KeyboardButton(text=BTN_SUPPORT)]],
    resize_keyboard=True, is_persistent=True, input_field_placeholder="Пришли видео или напиши правку")


def plans_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[b(text=f"{p['title']} — {p['stars']} ⭐", callback_data=f"buy:{key}")]
                                                 for key, p in plans.PRODUCTS.items()])


def onoff(flag: bool) -> str:
    return "✅" if flag else "▫️"


# Меню: на первом экране только главное, остальное по группам
LABELS = {
    "music": "🎵 Музыка", "sfx": "💨 Звуковые эффекты (вжухи)", "audio_clean": "🎙 Чистый звук",
    "ai_plan": "🎬 Перебивки по смыслу (ИИ)", "facts": "🗓 Даты, цифры и названия (ИИ)",
    "term_images": "🧠 Картинки к словам (Python, Алматы…)", "photos": "🖼 Мои фото или поиск",
    "hook": "🪝 Заголовок или начальный слайд", "cta": "🏁 Финальный слайд", "fades": "✨ Плавное начало и конец",
    "cut_silence": "✂️ Убрать паузы", "remove_fillers": "🧹 Убрать «э-э», «ну»", "smart_cut": "🤖 Оставить лучший момент",
    "color": "🎨 Цветокоррекция", "punch": "🔍 Менять крупность кадра", "reframe": "🎯 Кадр по человеку (горизонтальное видео)",
}
GROUPS = {
    "sound": ("🎵 Звук", ["music", "sfx", "audio_clean"]),
    "pics": ("🖼 Картинки", ["ai_plan", "facts", "term_images", "photos"]),
    "slides": ("🎬 Начало и конец", ["hook", "cta", "fades"]),
    "clean": ("✂️ Чистка и кадр", ["cut_silence", "remove_fillers", "smart_cut", "color", "punch", "reframe"]),
}


def group_button(o: editor.EditOptions, key: str) -> InlineKeyboardButton:
    title, names = GROUPS[key]
    on = sum(bool(getattr(o, n)) for n in names)
    return b(text=f"{title} ✅ {on}" if on else f"{title} ›", callback_data=f"menu:{key}")


def group_menu(o: editor.EditOptions, key: str) -> InlineKeyboardMarkup:
    rows = [[b(text=f"{onoff(getattr(o, n))} {LABELS[n]}", callback_data=f"opt:{n}")] for n in GROUPS[key][1]]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, [b(text="← Назад", callback_data="menu:")]])


def main_menu(o: editor.EditOptions, again: bool = False) -> InlineKeyboardMarkup:
    """again — есть прошлый ролик, можно повторить его стиль."""
    aspect = "оригинал" if o.aspect == "orig" else o.aspect
    length = f"до {o.max_len} сек" if o.max_len else "полностью"
    fast = [] if o.auto == "done" else [[b(text="🤖 ИИ смонтирует всё сам", callback_data="auto", style="primary")]]
    if again:
        fast.append([b(text="🔁 Как в прошлом ролике", callback_data="again")])
    return InlineKeyboardMarkup(inline_keyboard=[
        *fast,
        [b(text=f"🎨 Шаблон дизайна: {o.template or 'не выбран'}", callback_data="template")],
        [b(text=f"{onoff(o.subtitles)} 💬 Субтитры", callback_data="opt:subtitles"), group_button(o, "sound")],
        [group_button(o, "pics"), group_button(o, "slides")],
        [group_button(o, "clean")],
        [b(text=f"📐 Формат: {aspect}", callback_data="cycle:aspect"),
         b(text=f"⏱ Длина: {length}", callback_data="cycle:max_len")],
        [b(text="▶️ Начать монтаж", callback_data="go"), b(text="✖️ Отмена", callback_data="cancel")],
    ])


def template_question(user_id: int) -> tuple:
    mine = [(f"⭐ {r['title']}", f"my:{r['id']}") for r in db.user_templates(user_id)]
    return ("template", "🎨 Выбери шаблон: он задаёт субтитры, заголовок, финал и цвет картинки. Номера — как на видео.\n\n"
            + "\n".join(f"{i}. {title}: {about.lower()}" for i, (title, about, _) in enumerate(templates.TEMPLATES.values(), 1)),
            [(f"{i}. {title}", key) for i, (key, (title, _, _)) in enumerate(templates.TEMPLATES.items(), 1)] + mine,
            PREVIEWS_DIR / "templates.mp4")


def use_template(user_id: int, options: editor.EditOptions, key: str) -> bool:
    """Ставит шаблон по ключу из templates.TEMPLATES или свой «my:номер». False — такого нет."""
    if key in templates.TEMPLATES:
        title, _, settings = templates.TEMPLATES[key]
    else:
        row = next((r for r in db.user_templates(user_id) if f"my:{r['id']}" == key), None)
        if not row:
            return False
        title, settings = row["title"], json.loads(row["data"])
    templates.apply(options, title, settings)
    return True


def app_button(text: str, tab: str = "") -> list[list[InlineKeyboardButton]]:
    """Кнопка, которая открывает приложение на нужной вкладке. Приложение выключено — кнопки нет."""
    return [[b(text=text, web_app=WebAppInfo(url=f"{WEBAPP_URL}/app/?tab={tab}"))]] if WEBAPP_URL else []


CYCLES = {"aspect": editor.ASPECTS, "max_len": editor.LENGTHS}
MENU_TEXT = ("🤖 Самый быстрый путь — «ИИ смонтирует всё сам»: он посмотрит видео, подберёт стиль, музыку и вжухи и сразу "
             "начнёт монтаж.\n\n"
             "✍️ Или опиши ролик своими словами: «реклама кофейни, динамично, в конце призыв прийти».\n"
             "⚙️ Или выбери сам кнопками ниже.\n\n"
             "🎞 Несколько видео? Пришли следующие сюда же — склею всё в один ролик.\n"
             "🔗 Есть сайт? Пришли ссылку — возьму с него название, преимущества и фото.")
REF_NAMES = {"intro": "начального", "cta": "финального"}


def script_text(script: dict) -> str:
    """Сценарий на проверку клиенту: что говорит диктор и что на экране."""
    icons = {"photo": "🖼", "title": "🔠", "number": "🔢", "list": "📋", "bars": "📊"}
    lines = [f"📝 {script['title']}", f"Около {scratch.seconds(script):.0f} сек · голос: {scratch.VOICES[script['voice']][3]}", ""]
    for i, sc in enumerate(script["scenes"], 1):
        items = [x if isinstance(x, str) else f"{x[0]} {x[1]:g} {sc['unit']}".strip() for x in sc.get("items", [])]
        on_screen = " · ".join(x for x in (sc.get("value"), sc["text"], *items) if x)
        lines.append(f"{i}. {icons[sc['type']]} {sc['say']}" + (f"\n     На экране: {on_screen}" if on_screen else ""))
    if script["cta"]:
        lines.append(f"🏁 {script['cta']}")
    end = ("\n\n✍️ Что-то не так? Напиши, что поменять: «короче», «другой голос», «добавь про доставку».\n"
           "🖼 Есть свои фото? Пришли, поставлю их вместо стоковых.\n"
           "После монтажа голос и сцены уже не меняются, только субтитры, музыка и оформление.")
    return "\n".join(lines)[:4000 - len(end)] + end


def render(s: Session) -> tuple[str, InlineKeyboardMarkup]:
    """Что показать сейчас: текущий вопрос опроса или главное меню."""
    if s.awaiting_photos == "user":
        n = len(s.options.photo_files)
        return (f"📤 Пришли фото или короткие видео для перебивок (можно несколько сразу). Получено: {n}.\n"
                "Подпись к файлу — слово, на котором его показать. Когда закончишь, нажми «Готово».",
                InlineKeyboardMarkup(inline_keyboard=[[b(text="✅ Готово", callback_data="photos_done"),
                                                       b(text="← Отмена", callback_data="photos_cancel")]]))
    if s.awaiting_photos == "web":
        return ("🔎 Напиши, какие фото найти. Можно несколько через запятую, например:\n«горы Алматы, кофе, ноутбук»\n\n"
                "Фото появятся в моменты, когда в видео звучат эти слова.",
                InlineKeyboardMarkup(inline_keyboard=[[b(text="← Отмена", callback_data="photos_cancel")]]))
    if s.awaiting_music:
        return ("🔗 Пришли ссылку на звук (TikTok, YouTube, SoundCloud, Instagram) или отправь аудиофайл.",
                InlineKeyboardMarkup(inline_keyboard=[[b(text="← Выбрать из наших треков", callback_data="music_back")]]))
    if s.awaiting_ref:
        return (f"🖼 Пришли картинку — пример {REF_NAMES[s.awaiting_ref]} слайда: скриншот чужого ролика, обложку или свой "
                "макет. ИИ сделает слайд в таком же стиле с твоим текстом.",
                InlineKeyboardMarkup(inline_keyboard=[[b(text="← Без примера", callback_data="ref_cancel")]]))
    if s.awaiting_text:
        what = "заголовок (до 6 слов)" if s.awaiting_text == "hook" else "текст финального слайда"
        return (f"✍️ Напиши {what} одним сообщением.",
                InlineKeyboardMarkup(inline_keyboard=[[b(text="← Отмена", callback_data="text_cancel")]]))
    if s.awaiting_color:
        return ("🎨 Напиши свой цвет в формате HEX, например #FF8800.\nПодобрать цвет: htmlcolorcodes.com",
                InlineKeyboardMarkup(inline_keyboard=[[b(text="← Назад к цветам", callback_data="color_back")]]))
    if s.quiz:
        question, answers = s.quiz[0][1], s.quiz[0][2]
        buttons = [b(text=label, callback_data=f"ans:{s.quiz[0][0]}:{i}") for i, (label, _) in enumerate(answers)]
        rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
        if s.quiz[0][0] == "music_track":
            rows.insert(0, [b(text="🎧 Сначала послушать треки", callback_data="listen_music")])
        if s.quiz[0][0] == "sfx_track":
            rows.insert(0, [b(text="🎧 Сначала послушать звуки", callback_data="listen_sfx")])
        rows.append([b(text="Пропустить ➡️", callback_data=f"ans:{s.quiz[0][0]}:skip")])
        return question, InlineKeyboardMarkup(inline_keyboard=rows)
    if s.script and not s.has_result:
        return script_text(s.script), InlineKeyboardMarkup(inline_keyboard=[
            [b(text="▶️ Сделать видео", callback_data="go", style="primary"), b(text="✖️ Отмена", callback_data="cancel")]])
    if s.screen:
        return f"{GROUPS[s.screen][0]}: что включить? ✅ = включено.", group_menu(s.options, s.screen)
    return MENU_TEXT, main_menu(s.options, bool(db.last_options(s.user_id)) and not s.has_result)


def result_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [b(text="✏️ Внести правки", callback_data="edit_help"),
         b(text="⚙️ Настройки", callback_data="settings")],
        *app_button("💬 Редактор субтитров", "subs"),
        [b(text="📝 Описание и хэштеги", callback_data="caption"), b(text="⭐ В мои шаблоны", callback_data="save_template")],
    ])


RETRY = InlineKeyboardMarkup(inline_keyboard=[[b(text="🔁 Попробовать ещё раз", callback_data="retry", style="primary")]])


def preview_for(s: Session) -> Path | None:
    """Картинка-пример к текущему вопросу (шрифты, цвета)."""
    if s.quiz and not (s.awaiting_color or s.awaiting_music or s.awaiting_photos or s.awaiting_text or s.awaiting_ref) and len(s.quiz[0]) > 3:
        return s.quiz[0][3]
    return None


async def send_screen(s: Session, prefix: str = ""):
    """Отправляет текущий экран новым сообщением (с картинкой-примером, если она есть)."""
    text, kb = render(s)
    preview = preview_for(s)
    if preview and preview.exists() and preview.suffix == ".mp4":  # пример анимаций: зацикленное видео как GIF
        await bot.send_animation(s.chat_id, FSInputFile(preview), caption=prefix + text, reply_markup=kb)
    elif preview and preview.exists():
        await bot.send_photo(s.chat_id, FSInputFile(preview), caption=prefix + text, reply_markup=kb)
    else:
        await bot.send_message(s.chat_id, prefix + text, reply_markup=kb)


async def show(call: CallbackQuery, s: Session):
    """Обновляет экран: редактирует сообщение с кнопками или, если нужна картинка, присылает новое."""
    text, kb = render(s)
    if preview_for(s) or call.message.photo or call.message.animation:
        try:
            await call.message.delete()
        except Exception:
            pass
        await send_screen(s)
        return
    try:
        await call.message.edit_text(text, reply_markup=kb)
    except Exception as e:
        if "not modified" not in str(e):  # сообщение нельзя редактировать — шлём новое
            await bot.send_message(s.chat_id, text, reply_markup=kb)


# ---------- Поддержка: вопрос уходит админам, ответ админа (реплаем) — обратно человеку ----------

support_waiting: set[int] = set()  # нажали «Поддержка», ждём вопрос
SUPPORT_RE = re.compile(r"(?:🆘|👤) ID (\d+)")  # вопрос в поддержку или карточка /user: реплай уходит клиенту


def is_support_question(message: Message) -> bool:
    """Первое сообщение после «Поддержка». Команда, кнопка меню или видео вместо вопроса отменяют ожидание."""
    user_id = message.from_user.id
    if user_id not in support_waiting:
        return False
    support_waiting.discard(user_id)
    text = message.text or ""
    return bool(message.photo or (text and not text.startswith("/") and text not in MENU_BUTTONS))


@dp.message(is_support_question)
async def on_support_question(message: Message):
    user = message.from_user
    head = f"🆘 ID {user.id} · {user.full_name}" + (f" · @{user.username}" if user.username else "")
    text = f"{head}\n\n{message.text or message.caption or ''}\n\n"
    hint = "Ответь на это сообщение реплаем — бот передаст."
    sent = 0
    for admin_id in ADMIN_IDS:
        try:
            if message.photo:
                await bot.send_photo(admin_id, message.photo[-1].file_id, caption=text[:950] + hint)
            else:
                await bot.send_message(admin_id, text[:4000] + hint)
            sent += 1
        except Exception as e:
            log.warning("Вопрос в поддержку не дошёл до админа %s: %s", admin_id, e)
    await message.answer("✅ Передал. Ответ придёт сюда." if sent else
                         "😔 Не получилось передать сообщение. Попробуй чуть позже.", reply_markup=MENU)


def support_reply_to(message: Message) -> dict | bool:
    """Админ ответил реплаем на вопрос из поддержки: достаём id человека."""
    q = message.reply_to_message
    if message.from_user.id not in ADMIN_IDS or not q or not q.from_user or q.from_user.id != bot.id:
        return False
    m = SUPPORT_RE.match(q.text or q.caption or "")
    return {"client_id": int(m.group(1))} if m else False


@dp.message(support_reply_to)
async def on_support_reply(message: Message, client_id: int):
    try:
        await bot.send_message(client_id, "💬 Ответ поддержки:")
        await message.copy_to(client_id)
    except Exception as e:
        await message.answer(f"😔 Не доставлено: {str(e)[:200]}")
        return
    await message.answer("✅ Ответ отправлен")


@dp.message(Command("support", "paysupport"))
@dp.message(F.text == BTN_SUPPORT)
async def cmd_support(message: Message):
    support_waiting.add(message.from_user.id)
    await message.answer("🎧 Опиши вопрос одним сообщением, можно приложить скриншот. Мы ответим прямо здесь.\n\n"
                         "Если видео не обработалось, попытка возвращается автоматически.", reply_markup=MENU)


# ---------- Команды и главное меню ----------

@dp.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject):
    ref = re.fullmatch(r"ref_(\d{1,15})", command.args or "")
    if ref:
        db.set_referrer(message.from_user.id, int(ref.group(1)))
    await message.answer(
        "Привет! Я монтирую короткие видео для Reels, TikTok и Shorts на русском и казахском.\n\n"
        "1️⃣ Отправь видео до 5 минут\n"
        "2️⃣ Нажми «🤖 ИИ смонтирует всё сам» или выбери настройки\n"
        "3️⃣ Получи ролик и пиши правки обычными словами: «субтитры больше», «убери музыку»\n\n"
        "Умею: субтитры, вырезать паузы и «э-э», музыку и вжухи, перебивки и фото, карточки с датами и названиями, "
        "начальный и финальный слайд в стиле твоего примера, описание с хэштегами.\n\n"
        f"Нет видео? Нажми «{BTN_SCRATCH}» и опиши идею: напишу сценарий, озвучу и нарисую анимацию.\n\n"
        + ("" if plans.FREE_VIDEOS else f"Одно видео — {plans.PRODUCTS['one']['stars']} ⭐, правки бесплатные. Все тарифы: /plans\n\n") +
        "Словарь имён для субтитров: /words\nЧто нового: /news\nВсё остальное — в меню внизу 👇",
        reply_markup=MENU,
    )
    if WEBAPP_URL:
        await cmd_app(message)


@dp.message(Command("app"))
@dp.message(F.text == BTN_APP)
async def cmd_app(message: Message):
    if not WEBAPP_URL:
        await message.answer("Приложение пока выключено. Всё то же самое можно сделать здесь, в чате.", reply_markup=MENU)
        return
    await message.answer("📱 Приложение: загрузка видео, шаблоны, редактор субтитров и архив роликов.",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=app_button("Открыть приложение", "make")))


@dp.message(F.text == BTN_GO)
async def on_menu_go(message: Message):
    s = sessions.get(message.from_user.id)
    if s and s.busy:
        await message.answer("Я ещё монтирую прошлое видео, пришлю, когда будет готово 🙂")
        return
    if s and not s.has_result:  # видео уже прислано — возвращаем к настройкам
        await send_screen(s)
        return
    ok, reason, _ = db.check_quota(message.from_user.id, 0)
    if not ok:
        await message.answer(reason, reply_markup=plans_keyboard())
        return
    await message.answer(f"🎬 Пришли видео: до {plans.PRO_MAX_SEC // 60} минут и до {MAX_DOWNLOAD_MB} МБ.\n"
                         f"Тяжелее — пришли ссылку на Google Диск, Яндекс Диск или Dropbox (до {plans.LINK_MAX_MB} МБ, "
                         "для купивших видео или Pro).", reply_markup=MENU)


@dp.message(Command("videos"))
@dp.message(F.text == BTN_VIDEOS)
async def cmd_videos(message: Message):
    rows = db.my_videos(message.from_user.id)
    if not rows:
        await message.answer("🎞 Здесь появятся готовые ролики. Пришли видео, и я смонтирую первый.", reply_markup=MENU)
        return
    kb = [[b(text=f"{i}. {r['created'][8:10]}.{r['created'][5:7]}" + (" · правка" if r["is_edit"] else ""),
             callback_data=f"video:{r['id']}")] for i, r in enumerate(rows, 1)]
    await message.answer("🎞 Последние ролики, новые сверху. Нажми, чтобы получить:",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("video:"))
async def on_my_video(call: CallbackQuery):
    video_id = int(call.data.split(":", 1)[1])
    row = next((r for r in db.my_videos(call.from_user.id) if r["id"] == video_id), None)
    if not row:
        await call.answer("Этого ролика уже нет в списке", show_alert=True)
        return
    await call.answer()
    await send_ready(call.from_user.id, row["file_id"])


async def send_ready(chat_id: int, file_id: str):
    """Готовый ролик по file_id."""
    try:
        await bot.send_video(chat_id, file_id, supports_streaming=True)
    except TelegramBadRequest:  # ролик без звука Telegram хранит как анимацию
        await bot.send_animation(chat_id, file_id)


@dp.message(Command("news"))
async def cmd_news(message: Message):
    await message.answer(news.text(), reply_markup=InlineKeyboardMarkup(
        inline_keyboard=app_button("Все обновления и функции", "news")) if WEBAPP_URL else MENU)


@dp.message(Command("ref"))
@dp.message(F.text == BTN_REF)
async def cmd_ref(message: Message):
    user_id = message.from_user.id
    link = f"https://t.me/{(await bot.me()).username}?start=ref_{user_id}"
    invited, paid = db.query("SELECT COUNT(*), COALESCE(SUM(ref_paid), 0) FROM users WHERE ref_by = ?", (user_id,))[0]
    share = f"https://t.me/share/url?url={quote(link, safe='')}&text={quote('Бот сам монтирует видео для Reels и TikTok')}"
    await message.answer(
        f"🎁 Пригласи друга. Когда он сделает первый ролик, ты получишь видео в подарок: +{plans.REF_CREDITS}.\n\n"
        f"Твоя ссылка:\n{link}\n\nПришли по ссылке: {invited}\nПолучено видео: {paid * plans.REF_CREDITS}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[b(text="📤 Отправить другу", url=share)]]))


@dp.message(Command("me"))
@dp.message(F.text == BTN_BALANCE)
async def cmd_me(message: Message):
    user = db.get_user(message.from_user.id)
    if message.from_user.id in ADMIN_IDS:
        text = "Ты админ: видео без лимитов и бесплатно."
    elif db.is_pro(user):
        text = (f"Тариф: Pro до {user['pro_until'].replace('T', ' ')[:16]}\n"
                f"Сегодня использовано: {user['used_today']} из {plans.PRO_DAILY}")
    elif not plans.FREE_VIDEOS:
        text = "Тариф: без подписки"
    else:
        left = max(plans.FREE_VIDEOS - user["free_used"], 0)
        text = f"Тариф: Бесплатный\nБесплатных видео осталось: {left}"
        if not left:
            text += f"\nСледующее бесплатное: {db.next_free(user)}"
    await message.answer(f"👛 {text}\nРазовых видео: {user['credits']}\nВидео с нуля: {user['scratch']}\n\nПополнить через Telegram Stars:",
                         reply_markup=plans_keyboard())


@dp.message(Command("plans"))
async def cmd_plans(message: Message):
    await message.answer(
        (f"Бесплатно: {plans.FREE_VIDEOS} видео до {plans.FREE_MAX_SEC} сек. раз в {plans.FREE_DAYS} дней.\n" if plans.FREE_VIDEOS else
         "Одно видео: до 5 минут, правки к нему бесплатные.\n") +
        f"Pro: до {plans.PRO_DAILY} видео в день, до {plans.PRO_MAX_SEC // 60} минут.\n"
        "Видео с нуля: ролик по описанию, без съёмки. Покупается отдельно, в Pro не входит.\n\n"
        "Оплата через Telegram Stars:",
        reply_markup=plans_keyboard(),
    )


@dp.message(Command("givepro"))
async def cmd_givepro(message: Message):
    """Только для админа: /givepro <user_id> <дней>"""
    if message.from_user.id not in ADMIN_IDS:
        return
    try:
        _, user_id, days = message.text.split()
        db.add_pro_days(int(user_id), int(days))
        await message.answer(f"Готово: Pro на {days} дн. для {user_id}")
    except ValueError:
        await message.answer("Формат: /givepro <user_id> <дней>")


# ---------- Админ в Telegram: /stats, /user, /broadcast ----------

IS_ADMIN = F.from_user.id.in_(ADMIN_IDS)
broadcast_waiting: dict[int, str] = {}  # админ → текст рассылки, ждёт подтверждения кнопкой


@dp.message(Command("stats"), IS_ADMIN)
async def cmd_stats(message: Message):
    await message.answer("📊 Статистика\n\n" + "\n".join(f"{label}: {n}" for label, n in db.stats()))


def user_card(u) -> tuple[str, InlineKeyboardMarkup]:
    uid = u["user_id"]
    if u["blocked"]:
        plan = "🚫 заблокирован"
    elif db.is_pro(u):
        plan = f"Pro до {u['pro_until'][:16].replace('T', ' ')}"
    else:
        plan = "без подписки"
    one = lambda sql: db.query(sql, (uid,))[0][0] or 0  # noqa: E731
    last = db.query("SELECT created, status, error FROM videos WHERE user_id = ? ORDER BY id DESC LIMIT 3", (uid,))
    lines = [
        f"👤 ID {uid} · {u['first_name'] or '—'}" + (f" · @{u['username']}" if u["username"] else ""),
        f"Тариф: {plan}",
        f"Разовых видео: {u['credits']} · видео с нуля: {u['scratch']} · бесплатных использовано: {u['free_used']} "
        f"· сегодня: {u['used_today']}",
        f"Роликов: {one('SELECT COUNT(*) FROM videos WHERE user_id = ? AND is_edit = 0')} · "
        f"ошибок: {one("SELECT COUNT(*) FROM videos WHERE user_id = ? AND status = 'error'")} · "
        f"оплатил: {one('SELECT SUM(stars) FROM payments WHERE user_id = ?')} ⭐",
        f"Впервые: {(u['created'] or '—')[:16].replace('T', ' ')} · был: {(u['last_seen'] or '—')[:16].replace('T', ' ')}",
    ]
    if u["note"]:
        lines.append(f"📝 {u['note']}")
    for v in last:
        lines.append(f"🎞 {(v['created'] or '')[:16].replace('T', ' ')} · {v['status']}"
                     + (f" · {v['error'][:80]}" if v["error"] else ""))
    lines.append("\nОтветь на это сообщение реплаем — текст уйдёт клиенту.")
    ready = db.my_videos(uid)[:3]
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [b(text="➕ Pro 30 дней", callback_data=f"adm:pro:{uid}"), b(text="➕ 5 видео", callback_data=f"adm:cred:{uid}")],
        [b(text="✅ Разблокировать" if u["blocked"] else "🚫 Заблокировать", callback_data=f"adm:block:{uid}")],
        *([[b(text=f"🎞 {v['created'][8:10]}.{v['created'][5:7]} {v['created'][11:16]}", callback_data=f"adm:vid:{v['id']}")
            for v in ready]] if ready else []),
    ])
    return "\n".join(lines)[:4000], keyboard


def find_user(q: str):
    q = q.strip().lstrip("@")
    rows = db.query("SELECT * FROM users WHERE user_id = ? OR lower(username) = lower(?)",
                    (int(q) if q.isdigit() else -1, q)) if q else []
    return rows[0] if rows else None


@dp.message(Command("user"), IS_ADMIN)
async def cmd_user(message: Message, command: CommandObject):
    u = find_user(command.args or "")
    if not u:
        await message.answer("Формат: /user <id или @username>. Такого пользователя нет в базе." if command.args
                             else "Формат: /user <id или @username>")
        return
    text, keyboard = user_card(u)
    await message.answer(text, reply_markup=keyboard)


@dp.callback_query(F.data.startswith("adm:"), IS_ADMIN)
async def on_admin_action(call: CallbackQuery):
    _, action, arg = call.data.split(":", 2)
    if action == "bc":
        text = broadcast_waiting.pop(call.from_user.id, None)
        if arg != "go" or not text:
            await call.message.edit_text("✖️ Рассылка отменена" if arg != "go" else "Рассылка уже отправлена или устарела")
            await call.answer()
            return
        await call.message.edit_text("📤 Рассылаю... напишу, когда закончу")
        await call.answer()

        async def run():
            sent, failed = await admin.send_all(bot, text)
            await bot.send_message(call.from_user.id, f"✅ Рассылка готова: дошло {sent}, не дошло {failed} (заблокировали бота)")
        asyncio.create_task(run())  # тысяча получателей — почти минута: бот в это время отвечает остальным
        return
    if action == "vid":
        await call.answer()
        await send_user_video(call.from_user.id, int(arg))
        return
    uid = int(arg)
    done = {"pro": "Выдан Pro на 30 дней", "cred": "Добавлено 5 видео"}.get(action, "")
    if action == "pro":
        db.add_pro_days(uid, 30)
    elif action == "cred":
        db.add_credits(uid, 5)
    elif action == "block":
        db.set_blocked(uid, not db.is_blocked(uid))
        done = "Заблокирован" if db.is_blocked(uid) else "Разблокирован"
    u = find_user(str(uid))
    if u:
        text, keyboard = user_card(u)
        try:
            await call.message.edit_text(text, reply_markup=keyboard)
        except TelegramBadRequest:
            pass  # карточка не изменилась
    await call.answer(f"✅ {done}" if done else "")


async def send_user_video(admin_id: int, video_id: int):
    """Готовый ролик клиента — админу. Файла на сервере нет: Telegram хранит его по file_id."""
    rows = db.query("SELECT v.*, u.first_name, u.username FROM videos v LEFT JOIN users u USING(user_id) "
                    "WHERE v.id = ? AND v.file_id IS NOT NULL", (video_id,))
    if not rows:
        await bot.send_message(admin_id, "Этого ролика нет: он не готов или сделан до 08.12, когда ролики ещё не сохранялись")
        return
    v = rows[0]
    caption = (f"🎞 #{v['id']} · {v['created'][:16].replace('T', ' ')}" + (" · правка" if v["is_edit"] else "")
               + f"\n👤 {v['first_name'] or '—'}" + (f" @{v['username']}" if v["username"] else "") + f" · /user {v['user_id']}")
    try:
        await bot.send_video(admin_id, v["file_id"], caption=caption, supports_streaming=True)
    except TelegramBadRequest:  # ролик без звука Telegram хранит как анимацию
        await bot.send_animation(admin_id, v["file_id"], caption=caption)


@dp.message(Command("last"), IS_ADMIN)
async def cmd_last(message: Message, command: CommandObject):
    n = min(int(command.args), 30) if (command.args or "").strip().isdigit() else 10
    rows = db.query("SELECT v.id, v.created, v.is_edit, v.user_id, u.first_name, u.username FROM videos v "
                    "LEFT JOIN users u USING(user_id) WHERE v.file_id IS NOT NULL ORDER BY v.id DESC LIMIT ?", (n,))
    if not rows:
        await message.answer("🎞 Готовых роликов пока нет")
        return
    kb = [[b(text=f"🎞 {r['created'][8:10]}.{r['created'][5:7]} {r['created'][11:16]} · "
                  f"{r['first_name'] or r['user_id']}" + (" · правка" if r["is_edit"] else ""),
             callback_data=f"adm:vid:{r['id']}")] for r in rows]
    await message.answer(f"🎞 Последние готовые ролики ({len(rows)}), новые сверху. Нажми — пришлю ролик:",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@dp.message(Command("broadcast"), IS_ADMIN)
async def cmd_broadcast(message: Message, command: CommandObject):
    text = (command.args or "").strip()
    if not text:
        await message.answer("Формат: /broadcast текст сообщения (можно в несколько строк). Перед отправкой спрошу подтверждение.")
        return
    count = db.query("SELECT COUNT(*) FROM users WHERE COALESCE(blocked, 0) = 0")[0][0]
    broadcast_waiting[message.from_user.id] = text
    await message.answer(f"📣 Отправить это сообщение {count} пользователям?\n\n{text}"[:4000],
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                             b(text=f"✅ Отправить всем ({count})", callback_data="adm:bc:go"),
                             b(text="✖️ Отмена", callback_data="adm:bc:no")]]))


async def notify_admins(text: str):
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, text)
        except Exception as e:
            log.warning("Не предупредил админа %s: %s", admin_id, e)


# ---------- Оплата Telegram Stars ----------

@dp.callback_query(F.data.startswith("buy:"))
async def on_buy(call: CallbackQuery):
    key = call.data.split(":", 1)[1]
    if key == "scratch" and not await asyncio.to_thread(scratch.ready):
        await call.answer(SCRATCH_OFF, show_alert=True)
        return
    await send_invoice(call.message.chat.id, key)
    await call.answer()


async def send_invoice(chat_id: int, key: str):
    p = plans.PRODUCTS[key]
    await bot.send_invoice(
        chat_id=chat_id,
        title=p["title"],
        description=p["description"],
        payload=key,
        currency="XTR",  # XTR = Telegram Stars, платёжный провайдер не нужен
        prices=[LabeledPrice(label=p["title"], amount=p["stars"])],
    )


@dp.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery):
    key = query.invoice_payload
    if key == "scratch" and not await asyncio.to_thread(scratch.ready):  # старый счёт, а ИИ с тех пор отключился
        await query.answer(ok=False, error_message=SCRATCH_OFF)
        return
    await query.answer(ok=key in plans.PRODUCTS)


@dp.message(F.successful_payment)
async def on_paid(message: Message):
    pay = message.successful_payment
    p = plans.PRODUCTS[pay.invoice_payload]
    user_id = message.from_user.id
    if not db.save_payment(user_id, pay.invoice_payload, pay.total_amount, pay.telegram_payment_charge_id):
        log.warning("Повтор оплаты %s user=%s: второй раз не начисляю", pay.telegram_payment_charge_id, user_id)
        return
    if "days" in p:
        db.add_pro_days(user_id, p["days"])
    if "credits" in p:
        db.add_credits(user_id, p["credits"])
    user = message.from_user
    await notify_admins(f"⭐ Оплата {pay.total_amount} ⭐ · {p['title']}\n👤 ID {user_id} · {user.full_name}"
                        + (f" · @{user.username}" if user.username else "") + f"\nКарточка: /user {user_id}")
    if "scratch" in p:
        db.add_scratch(user_id, p["scratch"])
        await ask_brief(message.chat.id, user_id)
        return
    await message.answer(f"Спасибо! «{p['title']}» активирован. Отправляй видео 🎬")


# ---------- Видео с нуля: описание → сценарий → монтаж ----------

SCRATCH_OFF = "Видео с нуля сейчас недоступно, попробуй позже. Звёзды не списаны."
brief_waiting: set[int] = set()  # ждём описание ролика


async def ask_brief(chat_id: int, user_id: int):
    support_waiting.discard(user_id)
    brief_waiting.add(user_id)
    await bot.send_message(chat_id, "✨ Опиши ролик одним сообщением: о чём он, для кого, что важно сказать, какой длины (до минуты).\n\n"
                           "Например: «Реклама кофейни в Алматы, 30 секунд. Свежая обжарка каждый день, капучино 900 ₸, "
                           "открыты с 8 утра. В конце позвать в гости».\n\n"
                           "Сначала покажу сценарий, его можно поправить.", reply_markup=MENU)


@dp.message(Command("create"))
@dp.message(F.text == BTN_SCRATCH)
async def cmd_scratch(message: Message):
    user_id = message.from_user.id
    s = sessions.get(user_id)
    if s and s.busy:
        await message.answer("Я ещё монтирую прошлое видео, пришлю, когда будет готово 🙂")
        return
    if not await asyncio.to_thread(scratch.ready):
        await message.answer(SCRATCH_OFF)
        return
    if not db.check_scratch(user_id)[0]:  # описание попросим сразу после оплаты
        await message.answer("✨ Сделаю ролик с нуля по твоему описанию, снимать ничего не нужно: сценарий, голос диктора, "
                             "анимированный текст, цифры и графики, фото, субтитры, музыка и звуки. Вертикальный, до минуты.")
        await send_invoice(message.chat.id, "scratch")
        return
    if s and s.script and not s.has_result:  # сценарий уже написан — возвращаем к нему
        await send_screen(s)
        return
    await ask_brief(message.chat.id, user_id)


def is_brief(message: Message) -> bool:
    """Описание ролика. Команда или кнопка меню ожидание не снимают (видео уже оплачено), присланное видео снимает."""
    user_id, text = message.from_user.id, message.text or ""
    if message.video or message.document:
        brief_waiting.discard(user_id)
    if user_id not in brief_waiting or not text.strip() or text.startswith("/") or text in MENU_BUTTONS:
        return False
    brief_waiting.discard(user_id)
    return True


@dp.message(is_brief)
async def on_brief(message: Message):
    user_id = message.from_user.id
    status = await message.answer("📝 Пишу сценарий, это до минуты...")
    try:
        script = await asyncio.to_thread(scratch.write, message.text)
    except Exception as e:
        log.warning("Сценарий не написан: %s", e)
        brief_waiting.add(user_id)
        await status.edit_text("😔 Не получилось написать сценарий. Оплата сохранена: пришли описание ещё раз, можно подробнее.")
        return
    old = sessions.get(user_id)
    if old and old.busy:  # пока писали сценарий, человек запустил другой монтаж
        brief_waiting.add(user_id)
        await status.edit_text("Я ещё монтирую прошлое видео 🙂 Когда пришлю его, отправь описание ещё раз.")
        return
    if old:
        shutil.rmtree(old.workdir, ignore_errors=True)
    db.drop_session(message.from_user.id)  # новый ролик: правки дальше относятся к нему
    drop_old_sessions()
    s = sessions[user_id] = Session(user_id=user_id, chat_id=message.chat.id, file_id="", duration=scratch.seconds(script),
                                    workdir=new_workdir(), options=scratch.options(script), script=script, brief=message.text)
    await status.delete()
    await send_screen(s)


async def rewrite_script(message: Message, s: Session):
    status = await message.answer("📝 Переписываю сценарий...")
    try:
        script = await asyncio.to_thread(scratch.write, s.brief, s.script, message.text)
    except Exception as e:
        log.warning("Сценарий не переписан: %s", e)
        await status.edit_text("😔 Не получилось поменять сценарий, остался прежний. Напиши правку ещё раз.")
        return
    if sessions.get(s.user_id) is not s or s.busy or s.has_result:
        await status.edit_text("Правка не успела: монтаж уже начался или отменён.")
        return
    # после сбоя монтажа мог остаться ролик по старому сценарию, а фото клиента — уже уйти в его сцены
    (s.workdir / "input.mp4").unlink(missing_ok=True)
    files = [[str(p), ""] for p in sorted((s.workdir / "photos").glob("*"), key=lambda p: p.stat().st_mtime)]
    s.script, s.duration, s.options = script, scratch.seconds(script), scratch.options(script)
    s.options.photo_files, s.options.photos = files, bool(files)
    await status.delete()
    await send_screen(s)


# ---------- Приём видео и настройки ----------

def new_workdir() -> Path:
    path = WORK_DIR / uuid.uuid4().hex
    path.mkdir(parents=True)
    return path


def drop_old_sessions(hours: int = 24):
    """Папки роликов, к которым сутки не возвращались: иначе диск сервера заполнится. Правка скачает исходник заново."""
    for user_id, s in list(sessions.items()):
        if not s.busy and s.workdir.exists() and time.time() - s.workdir.stat().st_mtime > hours * 3600:
            shutil.rmtree(s.workdir, ignore_errors=True)
            del sessions[user_id]


@dp.message(F.video | (F.document & F.document.mime_type.startswith("video/")))
async def on_video(message: Message):
    media = message.video or message.document
    size_mb = (media.file_size or 0) / 1024 / 1024
    if size_mb > MAX_DOWNLOAD_MB:
        await message.answer(
            f"Файл {size_mb:.0f} МБ, а Telegram даёт ботам скачивать только до {MAX_DOWNLOAD_MB} МБ.\n"
            "Сожми видео (например, экспорт в 720p) и отправь снова.\n"
            f"Или пришли ссылку на Google Диск, Яндекс Диск или Dropbox — до {plans.LINK_MAX_MB} МБ, для купивших видео или Pro."
        )
        return

    old = sessions.get(message.from_user.id)
    if old and old.awaiting_photos == "user" and not old.busy:
        # ждём файлы для перебивок — видео идёт в перебивки, а не новым роликом
        folder = old.workdir / "photos"
        folder.mkdir(exist_ok=True)
        path = folder / f"{uuid.uuid4().hex[:8]}.mp4"
        await bot.download(media.file_id, destination=path)
        old.files[str(path)] = media.file_id
        old.options.photo_files.append([str(path), (message.caption or "").strip()])
        old.options.photos = True
        try:
            await message.react([ReactionTypeEmoji(emoji="👍")])
        except Exception:
            pass
        await send_screen(old)
        return

    if old and old.busy:
        await message.answer("Подожди, я ещё монтирую прошлое видео 🙂")
        return
    duration = float(getattr(media, "duration", 0) or 0)
    workdir = None
    if not duration:  # видео файлом: Telegram не сообщает длину, без неё лимит тарифа не проверить
        workdir = new_workdir()
        try:
            await fetch(media.file_id, workdir / "input.mp4")
            duration = await asyncio.to_thread(editor.get_duration, workdir / "input.mp4")
        except Exception as e:
            log.warning("Видео не открылось: %s", e)
            shutil.rmtree(workdir, ignore_errors=True)
            await message.answer("😔 Не смог открыть этот файл. Отправь его как видео, а не файлом.")
            return

    await accept_video(message, media.file_id, duration, workdir)


async def accept_video(message: Message, file_id: str, duration: float, workdir: Path | None):
    """Видео прошло проверку размера. workdir — если файл уже скачан в workdir/input.mp4."""
    old = sessions.get(message.from_user.id)
    # ещё одно видео до начала монтажа (свежая сессия) — склеиваем с прошлым, а не начинаем заново
    if (old and not old.busy and not old.has_result and not old.script and old.workdir.exists()
            and time.time() - old.workdir.stat().st_ctime < 3600):
        total = old.duration + duration
        ok, reason, _ = db.check_quota(message.from_user.id, total)
        if not ok:
            if workdir:
                shutil.rmtree(workdir, ignore_errors=True)
            await message.answer(f"Склеенный ролик выйдет {total:.0f} сек. {reason}")
            return
        n = len(old.extra) + 1
        if (old.workdir / "input.mp4").exists():  # первое видео пришло файлом и уже скачано
            (old.workdir / "input.mp4").rename(old.workdir / "clip0.mp4")
        if workdir:
            (workdir / "input.mp4").rename(old.workdir / f"clip{n}.mp4")
            shutil.rmtree(workdir, ignore_errors=True)
        old.extra.append(file_id)
        old.sources.append(file_id)
        old.duration = total
        await send_screen(old, f"🔗 Видео №{n + 1} добавлено — склею все {n + 1} по порядку ({total:.0f} сек). "
                               "Начать заново — «✖️ Отмена».\n\n")
        return

    ok, reason, _ = db.check_quota(message.from_user.id, duration)
    if not ok:
        if workdir:
            shutil.rmtree(workdir, ignore_errors=True)
        await message.answer(reason, reply_markup=plans_keyboard())
        return

    old = sessions.get(message.from_user.id)
    if old and old.busy:
        if workdir:
            shutil.rmtree(workdir, ignore_errors=True)
        await message.answer("Подожди, я ещё монтирую прошлое видео 🙂")
        return
    await send_screen(open_session(message.from_user.id, message.chat.id, file_id, duration, workdir))


def open_session(user_id: int, chat_id: int, source: str, duration: float, workdir: Path | None) -> Session:
    """Новый ролик вместо прошлого: правки дальше относятся к нему."""
    old = sessions.get(user_id)
    if old:
        shutil.rmtree(old.workdir, ignore_errors=True)
    db.drop_session(user_id)
    drop_old_sessions()
    s = sessions[user_id] = Session(user_id=user_id, chat_id=chat_id, file_id=source, duration=duration,
                                    workdir=workdir or new_workdir(), sources=[source])
    return s


def get_session(call: CallbackQuery) -> Session | None:
    return current(call.from_user.id)


@dp.callback_query(F.data.startswith(("opt:", "cycle:")))
async def on_option(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer("Сначала отправь видео", show_alert=True)
        return
    kind, name = call.data.split(":", 1)
    o = s.options
    if kind == "opt":
        setattr(o, name, not getattr(o, name))
        if getattr(o, name):
            s.quiz = questions_for(name)  # включили опцию — задаём вопросы
        if name == "reframe" and o.reframe and o.aspect == "orig":
            o.aspect = "9:16"  # кадрировать есть смысл только в вертикаль или квадрат
        if name == "smart_cut" and o.smart_cut and not o.max_len:
            o.max_len = 60  # лучший момент имеет смысл только с ограничением длины
        if name in ("ai_plan", "facts") and getattr(o, name) and not ai.available():
            await call.answer("ИИ сейчас недоступен, без него это не сработает.", show_alert=True)
        if name == "smart_cut" and o.smart_cut and not ai.available():
            await call.answer("ИИ сейчас недоступен. Без него возьму начало видео.", show_alert=True)
    else:
        values, now = CYCLES[name], getattr(o, name)  # после правки «сделай 45 сек» значения нет в списке
        setattr(o, name, values[(values.index(now) + 1) % len(values)] if now in values else values[0])
    await show(call, s)
    await call.answer()


@dp.callback_query(F.data.startswith("ans:"))
async def on_answer(call: CallbackQuery):
    s = get_session(call)
    if not s or not s.quiz:
        await call.answer()
        return
    _, asked, choice = call.data.split(":") if call.data.count(":") == 2 else ("", "", "")
    field_name, answers = s.quiz[0][0], s.quiz[0][2]
    if asked != field_name or not (choice == "skip" or choice.isdigit() and int(choice) < len(answers)):
        await call.answer("Это кнопка от старого вопроса, ответь на последний 🙂")
        return
    s.quiz.pop(0)
    if field_name == "template":
        done = choice != "skip" and use_template(s.user_id, s.options, answers[int(choice)][1])
        await show(call, s)
        await call.answer(f"Шаблон: {s.options.template}" if done else None)
        return
    if field_name == "sub_preset":
        key = answers[int(choice)][1] if choice != "skip" else "manual"
        if key != "manual":
            for k, v in subs.PRESETS[key][1].items():
                setattr(s.options, k, v)
            s.quiz = [q for q in s.quiz if q[0] not in SUB_DETAILS]  # стиль готов, детали не спрашиваем
        await show(call, s)
        await call.answer(f"Стиль: {subs.PRESETS[key][0]}" if key != "manual" else None)
        return
    if choice != "skip":
        value = answers[int(choice)][1]
        if value == "custom" and field_name in ("hook_text", "cta_text"):
            s.awaiting_text = "hook" if field_name == "hook_text" else "cta"
        elif value == "custom" and field_name in ("hook_style", "cta_style"):
            s.awaiting_ref = "intro" if field_name == "hook_style" else "cta"
        else:
            setattr(s.options, field_name, value)
            if field_name in ("hook_style", "cta_style"):  # выбрал готовый вариант — прошлый пример больше не нужен
                setattr(s.options, "intro_ref" if field_name == "hook_style" else "cta_ref", "")
        if field_name == "music_track" and value == "custom":
            s.awaiting_music = True
        if field_name == "sub_color" and value == "custom":
            s.options.sub_color = "white"
            s.awaiting_color = True
        if field_name == "photo_source":
            s.awaiting_photos = "" if value == "auto" else value
    elif field_name == "photo_source" and s.options.photo_source != "auto":
        s.awaiting_photos = s.options.photo_source
    await show(call, s)
    await call.answer()


@dp.callback_query(F.data == "template")
async def on_template(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer("Сначала отправь видео", show_alert=True)
        return
    s.stop_waiting()
    s.quiz = [template_question(s.user_id)]
    await show(call, s)
    await call.answer()


@dp.callback_query(F.data == "save_template")
async def on_save_template(call: CallbackQuery):
    """Вид готового ролика — в свои шаблоны."""
    s = get_session(call)
    if not s:
        await call.answer("Видео уже удалено, отправь его заново", show_alert=True)
        return
    title = f"Мой шаблон {len(db.user_templates(s.user_id)) + 1}"
    ok = save_template(s, title)
    await call.answer(f"⭐ «{title}» сохранён: он будет в кнопке «Шаблон дизайна»" if ok else
                      f"Можно хранить до {db.MAX_TEMPLATES} шаблонов. Лишние удали в приложении.", show_alert=True)


def save_template(s: Session, title: str) -> bool:
    return db.add_template(s.user_id, title, json.dumps({k: getattr(s.options, k) for k in templates.FIELDS}, ensure_ascii=False))


@dp.callback_query(F.data.in_({"photos_done", "photos_cancel"}))
async def on_photos_done(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer()
        return
    if call.data == "photos_done" and not s.options.photo_files:
        await call.answer("Ты ещё не прислал ни одного фото", show_alert=True)
        return
    s.awaiting_photos = ""
    if call.data == "photos_cancel" and not s.options.photo_files:
        s.options.photos = False
    if call.data == "photos_done" and s.has_result and not s.quiz:
        await call.answer()
        await bot.send_message(s.chat_id, "🖼 Перемонтирую с фото...")
        await start_job(s)
        return
    await show(call, s)
    await call.answer()


@dp.callback_query(F.data == "color_back")
async def on_color_back(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer()
        return
    s.awaiting_color = False
    s.quiz.insert(0, COLOR_Q)
    await show(call, s)
    await call.answer()


@dp.callback_query(F.data == "ref_cancel")
async def on_ref_cancel(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer()
        return
    if s.awaiting_ref:
        setattr(s.options, f"{s.awaiting_ref}_ref", "")
    s.awaiting_ref = ""
    await show(call, s)
    await call.answer()


@dp.callback_query(F.data.startswith("menu:"))
async def on_menu(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer("Сначала отправь видео", show_alert=True)
        return
    key = call.data.split(":", 1)[1]
    s.screen = key if key in GROUPS else ""
    await show(call, s)
    await call.answer()


@dp.callback_query(F.data == "text_cancel")
async def on_text_cancel(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer()
        return
    s.awaiting_text = ""  # остаётся текст по умолчанию: ИИ-заголовок или стандартный призыв
    await show(call, s)
    await call.answer()


# ---------- Прослушивание музыки перед выбором ----------

MUSIC_PREVIEWS = PREVIEWS_DIR / "music"
AUDIO_IDS_FILE = MUSIC_PREVIEWS / "file_ids.json"


def music_preview(track: Path) -> Path:
    """Отрывок трека на 20 секунд (делается один раз и хранится в previews/music)."""
    MUSIC_PREVIEWS.mkdir(parents=True, exist_ok=True)
    out = MUSIC_PREVIEWS / f"{track.stem}.mp3"
    if not out.exists() or out.stat().st_mtime < track.stat().st_mtime:
        editor.run([editor.FFMPEG, "-y", "-i", str(track), "-t", "20", "-af", "afade=t=out:st=18:d=2",
                    "-b:a", "128k", str(out)])
    return out


def load_audio_ids() -> dict:
    try:
        return json.loads(AUDIO_IDS_FILE.read_text())
    except (OSError, ValueError):
        return {}


@dp.callback_query(F.data == "listen_music")
async def on_listen_music(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer()
        return
    await call.answer("Присылаю треки...")
    ids = load_audio_ids()  # file_id уже загруженных отрывков: второй раз Telegram не грузит файл заново
    for i, track in enumerate(editor.music_tracks()):
        key = f"{track.name}:{int(track.stat().st_mtime)}"
        kb = InlineKeyboardMarkup(inline_keyboard=[[b(text=f"✅ Выбрать «{track.stem.split(' ', 1)[-1]}»",
                                                      callback_data=f"pick_track:{i}")]])
        audio = ids.get(key)
        if not audio:
            audio = FSInputFile(await asyncio.to_thread(music_preview, track))
        msg = await bot.send_audio(s.chat_id, audio, title=track.stem, performer="MotionBot", reply_markup=kb)
        ids[key] = msg.audio.file_id
    AUDIO_IDS_FILE.write_text(json.dumps(ids, ensure_ascii=False))
    await bot.send_message(s.chat_id, "Послушай и нажми «✅ Выбрать» под понравившимся треком.")


@dp.callback_query(F.data.startswith("pick_track:"))
async def on_pick_track(call: CallbackQuery):
    s = get_session(call)
    tracks = editor.music_tracks()
    i = int(call.data.split(":", 1)[1])
    if not s or i >= len(tracks):
        await call.answer("Сначала отправь видео", show_alert=True)
        return
    s.options.music, s.options.music_track = True, tracks[i].name
    s.awaiting_music = False
    if s.quiz and s.quiz[0][0] == "music_track":
        s.quiz.pop(0)
    await call.answer("Выбрано ✅")
    if s.has_result and not s.quiz:
        await bot.send_message(s.chat_id, f"🎵 Ставлю «{tracks[i].stem}», перемонтирую...")
        await start_job(s)
        return
    await send_screen(s, prefix=f"🎵 Выбрана музыка: {tracks[i].stem}\n\n")


@dp.callback_query(F.data == "listen_sfx")
async def on_listen_sfx(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer()
        return
    await call.answer("Присылаю звуки...")
    for i, path in enumerate(editor.sfx_tracks()):  # файлы по секунде — шлём как есть
        kb = InlineKeyboardMarkup(inline_keyboard=[[b(text=f"✅ Выбрать «{path.stem.split(' ', 1)[-1]}»",
                                                      callback_data=f"pick_sfx:{i}")]])
        await bot.send_audio(s.chat_id, FSInputFile(path), title=path.stem, performer="MotionBot", reply_markup=kb)
    await bot.send_message(s.chat_id, "Послушай и нажми «✅ Выбрать» под понравившимся звуком.")


@dp.callback_query(F.data.startswith("pick_sfx:"))
async def on_pick_sfx(call: CallbackQuery):
    s = get_session(call)
    sounds = editor.sfx_tracks()
    i = int(call.data.split(":", 1)[1])
    if not s or i >= len(sounds):
        await call.answer("Сначала отправь видео", show_alert=True)
        return
    s.options.sfx, s.options.sfx_track = True, sounds[i].name
    if s.quiz and s.quiz[0][0] == "sfx_track":
        s.quiz.pop(0)
    await call.answer("Выбрано ✅")
    if s.has_result and not s.quiz:
        await bot.send_message(s.chat_id, f"💨 Ставлю «{sounds[i].stem}», перемонтирую...")
        await start_job(s)
        return
    await send_screen(s, prefix=f"💨 Выбран звук: {sounds[i].stem}\n\n")


@dp.callback_query(F.data == "music_back")
async def on_music_back(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer()
        return
    s.awaiting_music = False
    s.options.music_track = "random"
    s.quiz = questions_for("music")
    await show(call, s)
    await call.answer()


@dp.callback_query(F.data == "cancel")
async def on_cancel(call: CallbackQuery):
    s = sessions.get(call.from_user.id)
    if s and s.busy:
        await call.answer("Уже монтирую, отменить не получится 🙂", show_alert=True)
        return
    sessions.pop(call.from_user.id, None)
    db.drop_session(call.from_user.id)
    if s:
        shutil.rmtree(s.workdir, ignore_errors=True)
    await call.answer()
    try:
        await call.message.edit_text("Отменено. Можешь отправить другое видео.")
    except TelegramBadRequest:  # у вопроса с картинкой нет текста, который можно заменить
        await call.message.answer("Отменено. Можешь отправить другое видео.")


def nothing_chosen(o: editor.EditOptions) -> bool:
    return not (o.auto == "run" or o.ai_plan or o.facts or (o.sfx and o.sfx_track == "ai") or o.cut_silence or o.subtitles
                or o.music or o.fades or o.color or o.aspect != "orig" or o.max_len or o.photos or o.remove_fillers or o.hook
                or o.audio_clean or o.cta or o.term_images or o.punch)


@dp.callback_query(F.data.in_({"go", "auto", "again"}))
async def on_go(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer("Сначала отправь видео", show_alert=True)
        return
    if s.busy:
        await call.answer("Уже монтирую, подожди 🙂", show_alert=True)
        return
    if call.data == "again":
        repeat_style(s)
    s.stop_waiting()
    o = s.options
    if o.auto != "done":  # «Начать монтаж» после неудачного автомонтажа — уже ручной режим
        o.auto = "run" if call.data == "auto" else ""
    if nothing_chosen(o):
        await call.answer("Ничего не выбрано. Отметь хотя бы одну опцию.", show_alert=True)
        return
    try:
        await call.message.edit_text("🤖 Принято! Всё выберу сам." if o.auto == "run" else "⏳ Принято!")
    except TelegramBadRequest:
        pass  # старое сообщение или двойное нажатие: монтаж от этого зависеть не должен
    await start_job(s)


@dp.callback_query(F.data == "retry")
async def on_retry(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer("Этот ролик уже удалён, отправь видео заново", show_alert=True)
        return
    await call.answer("Уже монтирую 🙂" if s.busy else None)
    if not s.busy:
        await start_job(s)


# это относится к одному ролику, в следующий не переносим
ONE_VIDEO = {"auto", "trim_start", "trim_end", "hook_text", "intro_ref", "cta_ref", "logo_file", "photo_files", "custom_music",
             "replacements", "asked_fixes", "hotwords", "sub_lines", "sub_lines_key"}


def repeat_style(s: Session):
    """«Как в прошлом ролике»: те же настройки, кроме текстов и файлов прошлого видео."""
    for k, v in db.last_options(s.user_id).items():
        if k == "sub_anim" and v not in subs.ANIMATIONS or k == "sub_font" and v not in styles.FONT_NAMES:
            continue  # ролик сделан до смены стилей субтитров
        if k not in ONE_VIDEO and type(v) is type(getattr(s.options, k, None)):
            setattr(s.options, k, v)
    if s.options.photo_source != "auto" and not s.options.photo_files:
        s.options.photos = False
    if s.options.music_track == "custom":  # тот файл уже удалён
        s.options.music_track = "ai"


async def start_job(s: Session):
    """Ставит видео в очередь. Первый монтаж списывает попытку, правки бесплатные.
    От проверки busy до busy = True нет await: двойное нажатие не спишет две попытки."""
    if s.busy:
        s.rerun = True
        await bot.send_message(s.chat_id, "👌 Учту: сделаю это сразу после текущего монтажа.")
        return
    if not s.has_result:
        ok, reason, charge = db.check_scratch(s.user_id) if s.script else db.check_quota(s.user_id, s.duration)
        if not ok:
            await bot.send_message(s.chat_id, reason)
            return
        s.charge = charge
        db.consume(s.user_id, charge)
    s.options.hotwords = " ".join(dictionary_words(s.user_id))
    for fix in db.get_fixes(s.user_id):  # исправления, которые клиент уже делал раньше («Маша» → «Магжан»)
        if fix not in s.options.replacements:
            s.options.replacements.append(fix)
    s.video_id = db.add_video(s.user_id, s.duration, json.dumps(asdict(s.options), ensure_ascii=False), s.has_result,
                              s.chat_id, s.charge if not s.has_result else "")
    s.busy, s.step, s.error = True, "Видео в очереди", ""
    save_session(s)
    await queue.put(s)
    await bot.send_message(s.chat_id, f"⏳ Видео в очереди (место: {queue.qsize()}). Пришлю, когда будет готово.",
                           reply_markup=MENU)


# ---------- После готового ролика: правки ----------

@dp.callback_query(F.data == "edit_help")
async def on_edit_help(call: CallbackQuery):
    await call.message.answer(edits.HELP)
    await call.answer()


@dp.callback_query(F.data == "settings")
async def on_settings(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer("Видео уже удалено, отправь его заново", show_alert=True)
        return
    s.stop_waiting()
    await send_screen(s)
    await call.answer()


DEFAULT_TAGS = "#reels #рекомендации #тренды #казахстан #алматы #астана #shorts #tiktok"


def make_caption(s: Session) -> str:
    """Описание к публикации: ИИ пишет по тексту ролика, без ИИ — начало речи и общие хэштеги."""
    src = s.workdir / "input.mp4"
    caches = sorted(s.workdir.glob("words_*.json"), key=lambda p: p.stat().st_mtime)
    if caches:
        words = json.loads(caches[-1].read_text(encoding="utf-8"))
    elif src.exists() and editor.has_audio(src):
        words = editor._cached_words(src, s.workdir, s.options, lambda text: None)
    else:
        words = []
    text = editor.clean_text("".join(w[2] for w in words).strip(), s.options.replacements)
    if not text:
        return "В ролике нет речи, поэтому напишу только хэштеги:\n\n" + DEFAULT_TAGS
    if ai.available():
        try:
            return ai.caption_and_hashtags(text)
        except Exception as e:
            log.warning("ИИ не написал описание: %s", e)
    first = re.split(r"(?<=[.!?])\s", text)[0]
    return f"{first[:200]}\n\n{DEFAULT_TAGS}"


@dp.callback_query(F.data == "caption")
async def on_caption(call: CallbackQuery):
    s = get_session(call)
    if not s:
        await call.answer("Видео уже удалено, отправь его заново", show_alert=True)
        return
    if s.busy:
        await call.answer("Подожди, я ещё монтирую 🙂", show_alert=True)
        return
    await call.answer("Пишу описание...")
    try:
        if not (s.workdir / "input.mp4").exists():  # бот перезапускался: исходник скачиваем заново
            await prepare_source(s, lambda text: None)
        caption = await asyncio.to_thread(make_caption, s)
    except Exception as e:
        log.exception("Описание не получилось")
        await call.message.answer(f"😔 Не получилось написать описание: {str(e)[:200]}")
        return
    await call.message.answer(f"📝 Описание для публикации (нажми, чтобы скопировать):\n\n<code>{html.escape(caption)}</code>",
                              parse_mode="HTML")


# ---------- Своя музыка: ссылка или аудиофайл ----------

URL_RE = re.compile(r"https?://\S+")
AUDIO_SITES = ("tiktok.com", "youtube.com", "youtu.be", "instagram.com", "soundcloud.com", "music.yandex",
               "vk.com", "music.apple.com", "spotify.com")


VIDEO_LINK_SITES = ("drive.google.com", "dropbox.com", "disk.yandex", "yadi.sk")


def is_audio_link(url: str) -> bool:
    return any(site in url.lower() for site in AUDIO_SITES)


def is_video_link(url: str) -> bool:
    u = url.lower()
    return any(site in u for site in VIDEO_LINK_SITES) or u.split("?")[0].endswith((".mp4", ".mov", ".m4v", ".webm"))


async def on_video_link(message: Message, url: str):
    """Тяжёлое видео ссылкой: Telegram не даёт ботам скачивать файлы больше 20 МБ, а с Диска можно."""
    if not db.is_paid(message.from_user.id):
        await message.answer("Видео по ссылке — для тех, кто купил видео или Pro: /plans" + (
            f"\nБесплатно можно прислать видео до {MAX_DOWNLOAD_MB} МБ прямо в чат." if plans.FREE_VIDEOS else ""), reply_markup=plans_keyboard())
        return
    old = sessions.get(message.from_user.id)
    if old and old.busy:
        await message.answer("Подожди, я ещё монтирую прошлое видео 🙂")
        return
    status = await message.answer("⬇️ Скачиваю видео по ссылке...")
    workdir = new_workdir()
    try:
        await asyncio.to_thread(website.check_public, url)
        await asyncio.to_thread(editor.download_video_link, url, workdir / "input.mp4", plans.LINK_MAX_MB)
        duration = await asyncio.to_thread(editor.get_duration, workdir / "input.mp4")
    except Exception as e:
        log.warning("Видео по ссылке не скачалось: %s", e)
        shutil.rmtree(workdir, ignore_errors=True)
        await status.edit_text("😔 Не получилось скачать видео по ссылке. Проверь, что доступ открыт всем, у кого есть ссылка.\n"
                               f"Причина: {str(e)[:200]}")
        return
    await status.delete()
    await accept_video(message, url, duration, workdir)


async def set_custom_music(message: Message, s: Session, path: Path, source: str):
    s.files = {k: v for k, v in s.files.items() if not Path(k).name.startswith("custom_music")} | {str(path): source}
    s.options.music, s.options.music_track, s.options.custom_music = True, "custom", str(path)
    s.awaiting_music = False
    if s.has_result and not s.quiz:
        await message.answer("✅ Звук получен, перемонтирую с ним...")
        await start_job(s)
        return
    await message.answer("✅ Звук получен.")
    await send_screen(s)


@dp.message(F.audio | F.voice | (F.document & F.document.mime_type.startswith("audio/")))
async def on_audio(message: Message):
    s = current(message.from_user.id)
    if not s:
        await message.answer("Сначала отправь видео, потом звук для него.")
        return
    if s.busy:
        await message.answer("Подожди, я ещё монтирую 🙂 Звук можно прислать после.")
        return
    media = message.audio or message.voice or message.document
    if (media.file_size or 0) / 1024 / 1024 > MAX_DOWNLOAD_MB:
        await message.answer(f"Аудиофайл больше {MAX_DOWNLOAD_MB} МБ, Telegram не даст его скачать. Пришли ссылку.")
        return
    for old in s.workdir.glob("custom_music.*"):
        old.unlink()
    ext = Path(getattr(media, "file_name", None) or "a.ogg").suffix or ".ogg"
    path = s.workdir / f"custom_music{ext}"
    await bot.download(media.file_id, destination=path)
    await set_custom_music(message, s, path, media.file_id)


@dp.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message):
    s = current(message.from_user.id)
    url = URL_RE.search(message.text)
    if url and is_video_link(url.group(0)) and not (s and s.awaiting_music):
        await on_video_link(message, url.group(0))
        return
    if not s:
        await message.answer("Отправь мне видео, и я его смонтирую 🎬\nПодробнее: /start", reply_markup=MENU)
        return

    if s.awaiting_ref:
        await message.answer("Жду картинку-пример. Если передумал, нажми «Без примера».")
        return

    if s.busy and not s.awaiting_music and not url:  # правку не теряем: применим, как только закончим текущий монтаж
        s.pending.append(message.text)
        await message.answer("👌 Записал. Закончу текущий монтаж и сразу сделаю эту правку, видео присылать не нужно.")
        return

    if s.script and not s.has_result:  # до монтажа любой текст — правка сценария
        await rewrite_script(message, s)
        return

    if s.awaiting_text:
        text = message.text.strip()[:150]
        if s.awaiting_text == "hook":
            s.options.hook, s.options.hook_text = True, text
        else:
            s.options.cta, s.options.cta_text = True, text
        s.awaiting_text = ""
        if s.has_result and not s.quiz:
            await message.answer("✅ Записал, перемонтирую...")
            await start_job(s)
            return
        await send_screen(s, prefix="✅ Записал.\n\n")
        return

    url = URL_RE.search(message.text)
    if url and not s.awaiting_music and not is_audio_link(url.group(0)) and "музык" not in message.text.lower():
        await study_site(message, s, url.group(0))
        return
    if s.awaiting_music or (url and (is_audio_link(url.group(0)) or "музык" in message.text.lower())):
        if not url:
            await message.answer("Это не похоже на ссылку. Пришли ссылку на звук или аудиофайл.")
            return
        if s.busy:
            await message.answer("Подожди, я ещё монтирую 🙂 Звук можно прислать после.")
            return
        status = await message.answer("⬇️ Скачиваю звук...")
        try:
            await asyncio.to_thread(website.check_public, url.group(0))
            path = await asyncio.to_thread(editor.download_audio_link, url.group(0), s.workdir)
        except Exception as e:
            log.exception("Не удалось скачать звук")
            await status.edit_text(f"😔 Не получилось скачать звук по этой ссылке. Попробуй другую или пришли файл.\n"
                                   f"Причина: {str(e)[:200]}")
            return
        await status.delete()
        await set_custom_music(message, s, path, url.group(0))
        return

    if s.awaiting_color:
        try:
            s.options.sub_color = styles.to_hex(message.text)
        except ValueError:
            await message.answer("Не понял цвет. Напиши так: #FF8800")
            return
        s.awaiting_color = False
        await send_screen(s, prefix=f"✅ Цвет {s.options.sub_color}\n\n")
        return

    m = re.search(r"(?:найди|добавь|поищи)\s+фото\s+(.+)", message.text, re.IGNORECASE)
    if s.awaiting_photos == "web" or m:
        if s.busy:
            await message.answer("Подожди, я ещё монтирую 🙂")
            return
        await search_and_add_photos(s, m.group(1) if m else message.text)
        return

    await apply_text(s, message.text)


async def apply_text(s: Session, text: str):
    """Правка готового ролика или описание будущего: меняет настройки и, если ролик уже был, сразу монтирует заново."""
    say = lambda t, **kw: bot.send_message(s.chat_id, t, **kw)
    old_replacements = len(s.options.replacements)
    done, photo_queries, quiz = [], [], []
    fix = edits.word_fix(text) if s.has_result and "\n" not in text else None
    if fix:  # замену слова понимаем и без ИИ: быстрее и ровно то, что написал клиент
        done = edits.apply_edits(text, s.options)
    elif ai.available():
        status = await say("🤖 Думаю над правкой..." if s.has_result else "🤖 Читаю задачу...")
        try:
            if s.has_result:
                done, photo_queries = await asyncio.to_thread(ai.parse_edits, text, s.options)
            else:  # до монтажа текст — это промпт: ИИ ставит настройки и уточняет опросом
                done, photo_queries, quiz = await asyncio.to_thread(ai.prompt_plan, text, s.options)
                s.quiz = quiz + s.quiz
        except Exception as e:
            log.warning("ИИ не разобрал текст: %s", e)
        try:
            await status.delete()
        except Exception:
            pass  # статус мог удалить сам человек, правка от этого пропадать не должна
    if not done and not photo_queries and not quiz:
        done = edits.apply_edits(text, s.options)  # запасной вариант: правила
    s.options.asked_fixes = [list(r) for r in s.options.replacements[old_replacements:]]
    for old, new in s.options.asked_fixes:
        db.add_words(s.user_id, [new])  # «замени Маша на Магжан» — запоминаем Магжан для распознавания
        db.add_fix(s.user_id, old, new)  # и само исправление: в следующих видео сделаем его сразу
    if photo_queries:
        await search_and_add_photos(s, ", ".join(photo_queries))
        return
    if not done and not quiz:
        await say("Не понял правку 🤔\n\n" + edits.HELP)
        return
    if not s.has_result and not s.busy:  # busy: пока ИИ думал, человек уже нажал «Начать монтаж»
        # промпт или правки до первого монтажа — обновляем настройки и задаём вопросы опроса
        await send_screen(s, prefix=("Понял: " + ", ".join(done) + "\n\n") if done else "")
        return
    await say("Понял: " + ", ".join(done) + ". Перемонтирую, видео присылать заново не нужно...")
    await start_job(s)


# ---------- Ссылка на сайт: берём факты для ролика ----------

async def study_site(message: Message, s: Session, url: str):
    if s.busy:
        await message.answer("Подожди, я ещё монтирую 🙂")
        return
    status = await message.answer("🌐 Изучаю сайт...")
    try:
        facts = await asyncio.to_thread(website.study, url, s.workdir)
    except Exception as e:
        log.warning("Сайт не прочитан: %s", e)
        await status.edit_text(f"😔 Не получилось открыть сайт. Проверь ссылку.\nПричина: {str(e)[:200]}")
        return
    o = s.options
    lines = ["🌐 Вот что я нашёл на сайте:"]
    if facts.get("name"):
        lines.append(f"🏷 {facts['name']}")
    if facts.get("about"):
        lines.append(f"ℹ️ {facts['about']}")
    for key, icon in (("key_points", "✅"), ("prices", "💰"), ("contacts", "📞")):
        for item in (facts.get(key) or [])[:5]:
            lines.append(f"{icon} {item}")
    used = []
    if facts.get("cta"):
        o.cta, o.cta_text = True, editor.strip_emoji(str(facts["cta"]))[:150]
        used.append(f"финальный слайд «{o.cta_text}»")
    if facts.get("hook"):
        o.hook, o.hook_text = True, str(facts["hook"])[:80]
        used.append(f"заголовок «{o.hook_text}»")
    images = facts.get("images") or []
    if images:
        o.photos, o.photo_mode = True, "overlay"
        o.photo_files += [[str(p), ""] for p in images]
        used.append(f"фото с сайта: {len(images)}")
    if len(lines) == 1 and not used:
        await status.edit_text("😔 На сайте почти нет текста, который я могу прочитать. Попробуй другую страницу.")
        return
    if used:
        lines += ["", "Добавил в ролик: " + ", ".join(used) + ".", "Поменять можно правкой, например: «слайд: Звони сейчас»."]
    elif not ai.available():
        lines += ["", "ИИ сейчас недоступен, поэтому заголовок и финальный слайд из этого не собрал."]
    await status.edit_text("\n".join(lines)[:4000])
    if s.has_result and used:
        await message.answer("Перемонтирую с информацией с сайта...")
        await start_job(s)
        return
    await send_screen(s)


# ---------- Фото ----------

async def search_and_add_photos(s: Session, text: str):
    queries = [q.strip() for q in re.split(r"[,\n]+", text) if q.strip()][:8]
    status = await bot.send_message(s.chat_id, "🔎 Ищу фото...")
    per_query = 2 if len(queries) == 1 else 1
    found = 0
    for q in queries:
        paths = await asyncio.to_thread(photos.search_photos, q, per_query, s.workdir / "photos",
                                        len(s.options.photo_files), editor.photo_pick(q))
        s.options.photo_files += [[str(p), q] for p in paths]
        found += len(paths)
    if not found:
        await status.edit_text("😔 Ничего не нашёл. Попробуй другие слова или пришли фото сам.")
        return
    await status.edit_text(f"✅ Нашёл фото: {found}.")
    s.options.photos = True
    s.awaiting_photos = ""
    if s.has_result:
        await bot.send_message(s.chat_id, "Перемонтирую с фото...")
        await start_job(s)
        return
    await send_screen(s)


@dp.message(F.photo | (F.document & F.document.mime_type.startswith("image/")))
async def on_photo(message: Message):
    s = current(message.from_user.id)
    if not s:
        await message.answer("Сначала отправь видео, потом фото для него.")
        return
    if s.busy:
        await message.answer("Подожди, я ещё монтирую 🙂 Фото можно прислать после.")
        return
    folder = s.workdir / "photos"
    folder.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex[:8]  # несколько фото альбомом приходят одновременно, имена не должны совпасть
    raw, path = folder / f"upload_{name}", folder / f"{name}.jpg"
    file_id = message.photo[-1].file_id if message.photo else message.document.file_id
    try:
        await bot.download(file_id, destination=raw)
        await asyncio.to_thread(photos.to_jpg, raw, path)
    except Exception as e:
        log.warning("Фото не открылось: %s", e)
        await message.answer("😔 Не смог открыть эту картинку. Пришли её как фото, а не файлом.")
        return
    finally:
        raw.unlink(missing_ok=True)
    s.files[str(path)] = file_id
    caption = (message.caption or "").strip()
    ref = s.awaiting_ref or {"начало": "intro", "начальный слайд": "intro", "финал": "cta", "финальный слайд": "cta",
                             "конец": "cta"}.get(caption.lower())
    if ref:
        setattr(s.options, f"{ref}_ref", str(path))
        setattr(s.options, "hook" if ref == "intro" else "cta", True)
        s.awaiting_ref = ""
        s.quiz = [q for q in s.quiz if q[0] not in (("hook_style",) if ref == "intro" else ("cta_style", "cta_bg"))]  # всё возьмём с примера
        if s.has_result and not s.quiz:
            await message.answer("✅ Сделаю слайд по этому примеру, перемонтирую...")
            await start_job(s)
            return
        await send_screen(s, prefix=f"✅ Сделаю в стиле этой картинки оформление {REF_NAMES[ref]} слайда.\n\n")
        return
    if caption.lower() in ("лого", "логотип", "logo"):
        s.options.logo_file, s.options.cta = str(path), True
        if s.has_result and not s.quiz:
            await message.answer("✅ Ставлю логотип на финальный слайд, перемонтирую...")
            await start_job(s)
        else:
            await message.answer("✅ Логотип сохранил, он будет на финальном слайде.")
        return
    s.options.photo_files.append([str(path), caption])
    s.options.photos = True
    try:
        await message.react([ReactionTypeEmoji(emoji="👍")])
    except Exception:
        pass
    if not s.awaiting_photos:
        s.awaiting_photos = "user"
        await send_screen(s)


# ---------- Словарь имён и слов для распознавания ----------

def dictionary_words(user_id: int) -> list[str]:
    common = []
    if DICTIONARY_FILE.exists():
        common = [w.strip() for w in DICTIONARY_FILE.read_text(encoding="utf-8").splitlines()
                  if w.strip() and not w.startswith("#")]
    return list(dict.fromkeys(common + db.get_words(user_id)))


@dp.message(Command("words"))
async def cmd_words(message: Message):
    words = db.get_words(message.from_user.id)
    await message.answer(
        "📖 Твой словарь (имена и слова, которые я должен узнавать в речи):\n"
        + (", ".join(words) if words else "пока пусто")
        + "\n\nДобавить: /addword Магжан Алматы\nУдалить: /delword Магжан\n\n"
          "Если я ошибся в субтитрах, напиши «замени Маша на Магжан» — исправлю и запомню слово."
    )


@dp.message(Command("addword"))
async def cmd_addword(message: Message):
    words = (message.text or "").split()[1:]
    if not words:
        await message.answer("Напиши слова после команды, например: /addword Магжан Алматы")
        return
    db.add_words(message.from_user.id, words)
    await message.answer("✅ Запомнил: " + ", ".join(words) + "\nДля уже готового видео отправь его заново, "
                         "чтобы речь распозналась с новыми словами.")


@dp.message(Command("delword"))
async def cmd_delword(message: Message):
    for w in (message.text or "").split()[1:]:
        db.del_word(message.from_user.id, w)
    await message.answer("Готово. Словарь: /words")


# ---------- Обработка очереди ----------

async def thank_referrer(user_id: int):
    ref_by = db.reward_referrer(user_id)
    if not ref_by:
        return
    try:
        await bot.send_message(ref_by, f"🎁 Твой друг сделал первый ролик. Тебе начислено видео: +{plans.REF_CREDITS}.")
    except Exception as e:
        log.warning("Не сообщил user=%s о награде: %s", ref_by, e)


async def prepare_source(s: Session, on_step, set_status=None):
    """workdir/input.mp4 и файлы к ролику: скачать, склеить или собрать по сценарию. Готовое не трогает."""
    src = s.workdir / "input.mp4"
    s.workdir.mkdir(parents=True, exist_ok=True)
    await restore_files(s)
    if src.exists():
        return
    if s.script:
        o = s.options  # фото клиента, которые ушли в сцены, после восстановления возвращаем в сборку
        known = {f[0] for f in o.photo_files} | {o.logo_file, o.intro_ref, o.cta_ref}
        o.photo_files = [[p, ""] for p in s.files if p.endswith(".jpg") and p not in known and Path(p).exists()] + o.photo_files
        await asyncio.to_thread(scratch.build, s.script, s.workdir, s.options, on_step)
    elif s.extra:
        parts = [s.workdir / f"clip{i}.mp4" for i in range(len(s.extra) + 1)]
        for part, source in zip(parts, [s.file_id, *s.extra]):
            if not part.exists():
                await fetch(source, part)
        if set_status:
            await set_status(f"🔗 Склеиваю {len(parts)} видео...")
        joined = s.workdir / "joined.mp4"  # не сразу в input.mp4: оборванная склейка не должна сойти за готовую
        await asyncio.to_thread(editor.concat, parts, joined)
        joined.rename(src)
        for part in parts:
            part.unlink()
        s.extra = []  # всё уже в input.mp4; следующее присланное видео доклеится к нему как clip0
    else:
        await fetch(s.file_id, src)


async def handle_job(s: Session):
    log.info("Задача: user=%s, опции=%s", s.user_id, s.options)
    loop = asyncio.get_running_loop()
    status = None

    async def set_status(text: str):
        s.step = text
        try:
            await status.edit_text(text)
        except Exception:
            pass  # статус не важен, ошибка тут не должна ломать монтаж

    def on_step(text: str):
        # вызывается из рабочего потока, поэтому через run_coroutine_threadsafe
        asyncio.run_coroutine_threadsafe(set_status(text), loop)

    try:
        status = await bot.send_message(s.chat_id, "✨ Собираю ролик..." if s.script else "⬇️ Скачиваю видео...")
        src = s.workdir / "input.mp4"
        t0 = time.monotonic()
        await prepare_source(s, on_step, set_status)
        s.rerun = False
        result, notes = await asyncio.to_thread(editor.process, src, s.workdir, s.options, on_step)
        mb = lambda who: resource.getrusage(who).ru_maxrss // 1024  # на Linux в КБ
        log.info("Монтаж за %.0f сек; пик памяти с запуска: бот %d МБ, Whisper/ffmpeg %d МБ; ядер видно: %s",
                 time.monotonic() - t0, mb(resource.RUSAGE_SELF), mb(resource.RUSAGE_CHILDREN), os.cpu_count())

        if result.stat().st_size > MAX_UPLOAD_MB * 1024 * 1024:
            await set_status("🗜 Сжимаю под лимит Telegram...")
            result = await asyncio.to_thread(editor.shrink, result, MAX_UPLOAD_MB)
        if WEBAPP_URL:  # из Telegram бот скачает назад только ролик до 20 МБ, поэтому для просмотра держим копию
            await asyncio.to_thread(webapp.keep_video, s.video_id, result)

        await set_status("📤 Отправляю...")
        caption = "\n".join(["Готово ✅", *notes, "", "Хочешь что-то поменять? Просто напиши, например: «субтитры больше»"])
        msg = await bot.send_video(s.chat_id, FSInputFile(result), caption=caption[:1000],
                                   supports_streaming=True, reply_markup=result_keyboard(),
                                   request_timeout=900)  # по умолчанию 60 сек: большой ролик не успевал загрузиться
    except Exception as e:
        log.exception("Ошибка обработки видео")
        db.finish_video(s.video_id, str(e)[:2000])
        if not s.has_result:
            db.refund(s.user_id, s.charge)
        s.error = str(e)[:300]
        for f in [*s.workdir.glob("*.mp4"), s.workdir / "cut.json"]:  # недописанные файлы при повторе не берём
            if f.name != "input.mp4" and not f.name.startswith("clip"):  # clip — исходники для склейки, они скачаны целиком
                f.unlink(missing_ok=True)
        try:
            if isinstance(e, SourceLost):
                await bot.send_message(s.chat_id, f"😔 {e} Попытка не списана.")
            else:
                await bot.send_message(s.chat_id, "😔 Не получилось обработать видео. Попытка не списана. Нажми кнопку, "
                                                  f"видео присылать заново не нужно.\n\nПричина: {str(e)[:300]}", reply_markup=RETRY)
        except Exception as e2:  # человек заблокировал бота
            log.warning("Не сообщил user=%s об ошибке: %s", s.user_id, e2)
        return
    finally:
        s.busy = False
    s.options.asked_fixes = []
    # ролик уже у человека: сбой ниже не должен превращать его в «ошибку» и возвращать попытку
    s.has_result = True
    media = msg.video or msg.animation or msg.document  # ролик без звука Telegram возвращает как анимацию
    thumb = getattr(media, "thumbnail", None)
    try:
        s.lines = json.loads((s.workdir / "lines.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s.lines = {}
    db.finish_video(s.video_id, file_id=media.file_id if media else None,
                    options=json.dumps(asdict(s.options), ensure_ascii=False), thumb_id=thumb.file_id if thumb else None)
    save_session(s)
    try:
        await status.delete()
    except Exception:
        pass
    await thank_referrer(s.user_id)
    if s.pending:  # правки, присланные во время монтажа, — одним новым монтажом
        text, s.pending = "\n".join(s.pending), []
        await apply_text(s, text)
    if s.rerun and not s.busy:
        await start_job(s)


async def notify_interrupted():
    """Бот перезапустился посреди монтажа (обновление или нехватка памяти): видео уже не доделать — возвращаем
    попытку и предлагаем повторить кнопкой (исходник скачаем сами), а не оставляем человека смотреть на «Монтирую...» вечно."""
    for v in db.take_interrupted():
        db.refund(v["user_id"], v["charge"] or "")
        saved = db.load_session(v["user_id"])
        if saved and UPLOAD in json.loads(saved).get("sources", []):  # загружено через приложение: файл стёрт при запуске
            saved = None
        what = "Нажми кнопку, и я начну заново, видео присылать не нужно." if saved else "Пришли видео ещё раз, пожалуйста."
        try:
            await bot.send_message(v["chat_id"] or v["user_id"], "😔 Монтаж прервался: бот перезапускался. Попытка не списана. " + what,
                                   reply_markup=RETRY if saved else None)
        except Exception as e:
            log.warning("Не предупредил user=%s о прерванном монтаже: %s", v["user_id"], e)


async def worker():
    while True:
        s = await queue.get()
        try:
            await handle_job(s)
        except Exception:  # одна упавшая задача не должна остановить очередь для всех
            log.exception("Сбой в очереди")
        finally:
            queue.task_done()


async def main():
    if not shutil.which(editor.FFMPEG):
        raise SystemExit("ffmpeg не найден. Установи его (см. README).")
    log.info("ffmpeg: %s", editor.FFMPEG)
    if not editor.has_subtitles_filter():
        log.warning("В ffmpeg нет фильтра subtitles (libass): субтитры работать не будут. На macOS: brew install ffmpeg-full")
    log.info("Треков в папке music: %d", len(editor.music_tracks()))
    shutil.rmtree(WORK_DIR, ignore_errors=True)  # старые временные файлы после прошлого запуска
    WORK_DIR.mkdir(exist_ok=True)
    await notify_interrupted()
    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in (
        ("start", "Что умеет бот"), *([("app", "Открыть приложение")] if WEBAPP_URL else []), ("create", "Видео с нуля"), ("me", "Баланс"), ("plans", "Тарифы"), ("videos", "Мои ролики"), ("news", "Что нового"),
        ("ref", "Реферальная программа"), ("words", "Словарь имён для субтитров"), ("support", "Поддержка"))])
    admin_commands = [BotCommand(command=c, description=d) for c, d in (
        ("stats", "Статистика"), ("last", "Последние ролики пользователей"),
        ("user", "Карточка пользователя: /user id или @username"),
        ("broadcast", "Рассылка всем: /broadcast текст"), ("givepro", "Выдать Pro: /givepro id дней"))]
    for admin_id in ADMIN_IDS:  # админские команды в меню видят только админы
        try:
            await bot.set_my_commands([*(await bot.get_my_commands()), *admin_commands],
                                      scope=BotCommandScopeChat(chat_id=admin_id))
        except Exception as e:
            log.warning("Не показал админу %s его команды: %s", admin_id, e)
    for _ in range(WORKERS):
        asyncio.create_task(worker())
    one_port = bool(WEBAPP_URL and ADMIN_PASSWORD and ADMIN_HOST == "0.0.0.0" and ADMIN_PORT == WEBAPP_PORT)
    if WEBAPP_URL:
        await webapp.start(sys.modules[__name__], WEBAPP_PORT, admin.create_app(bot) if one_port else None)
        log.info("Приложение: %s, порт %s", WEBAPP_URL, WEBAPP_PORT)
    try:  # кнопка слева от поля ввода; без приложения возвращаем обычное меню команд
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
            text="Приложение", web_app=WebAppInfo(url=f"{WEBAPP_URL}/app/")) if WEBAPP_URL else MenuButtonDefault())
    except Exception as e:
        log.warning("Кнопка приложения не поставилась: %s", e)
    if one_port:
        log.info("Админ-панель на том же порту, что приложение: %s/", WEBAPP_URL)
    elif ADMIN_PASSWORD:
        try:
            await admin.start(bot, ADMIN_HOST, ADMIN_PORT)
            log.info("Админ-панель: http://%s:%s", "localhost" if ADMIN_HOST == "127.0.0.1" else ADMIN_HOST, ADMIN_PORT)
        except OSError as e:  # порт занят (хостинг отдал его приложению): бот работает и без панели
            log.error("Админ-панель не запустилась, поменяй ADMIN_PORT: %s", e)
    else:
        log.info("Админ-панель выключена: задай ADMIN_PASSWORD в .env")
    bad_key = await asyncio.to_thread(ai.key_error)
    if bad_key:
        log.error("Claude не принял ключ: %s", bad_key)
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(admin_id, "⚠️ Claude не принял ANTHROPIC_API_KEY, поэтому все функции ИИ выключены. "
                                                 "Поставь рабочий ключ в переменных сервера.")
            except Exception as e:
                log.warning("Не предупредил админа %s о ключе: %s", admin_id, e)
    bad_llm = await asyncio.to_thread(ai.llm_error)
    if bad_llm:
        log.error("Облачный ИИ не принял LLM_API_KEY: %s", bad_llm)
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(admin_id, f"⚠️ Облачный ИИ ({bad_llm}) не принял LLM_API_KEY: он не подменит Claude. "
                                                 "Поставь рабочий ключ в переменных сервера.")
            except Exception as e:
                log.warning("Не предупредил админа %s о ключе: %s", admin_id, e)
    log.info("Бот запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
