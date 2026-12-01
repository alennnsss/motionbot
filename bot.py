import asyncio
import logging
import shutil
import uuid
from dataclasses import dataclass, field

from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.filters import Command, CommandStart
from aiogram.types import (CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup,
                           LabeledPrice, Message, PreCheckoutQuery)

import db
import editor
import plans
from config import ADMIN_IDS, BOT_TOKEN, LOCAL_API_URL, MAX_DOWNLOAD_MB, MAX_UPLOAD_MB, WORK_DIR, WORKERS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("motionbot")

if not BOT_TOKEN:
    raise SystemExit("Не задан BOT_TOKEN. Скопируй .env.example в .env и впиши токен от @BotFather.")

session = AiohttpSession(api=TelegramAPIServer.from_base(LOCAL_API_URL, is_local=True)) if LOCAL_API_URL else None
bot = Bot(BOT_TOKEN, session=session)
dp = Dispatcher()


@dataclass
class Job:
    user_id: int
    chat_id: int
    file_id: str
    duration: float
    options: editor.EditOptions = field(default_factory=editor.EditOptions)
    use_credit: bool = False


pending: dict[int, Job] = {}  # видео, для которых пользователь сейчас выбирает настройки
queue: asyncio.Queue[Job] = asyncio.Queue()


# ---------- Клавиатура настроек ----------

def onoff(flag: bool) -> str:
    return "✅" if flag else "▫️"


def options_keyboard(o: editor.EditOptions) -> InlineKeyboardMarkup:
    aspect = "оригинал" if o.aspect == "orig" else o.aspect
    length = f"до {o.max_len} сек" if o.max_len else "полностью"
    lang = {"auto": "авто", "ru": "русский", "kk": "қазақша"}[o.language]
    b = InlineKeyboardButton
    return InlineKeyboardMarkup(inline_keyboard=[
        [b(text=f"{onoff(o.cut_silence)} Убрать паузы", callback_data="opt:cut_silence"),
         b(text=f"{onoff(o.subtitles)} Субтитры", callback_data="opt:subtitles")],
        [b(text=f"{onoff(o.music)} Музыка", callback_data="opt:music"),
         b(text=f"{onoff(o.fades)} Плавные переходы", callback_data="opt:fades")],
        [b(text=f"{onoff(o.color)} Цветокоррекция", callback_data="opt:color")],
        [b(text=f"📐 Формат: {aspect}", callback_data="cycle:aspect"),
         b(text=f"⏱ Длина: {length}", callback_data="cycle:max_len")],
        [b(text=f"🗣 Язык речи: {lang}", callback_data="cycle:language")],
        [b(text="▶️ Начать монтаж", callback_data="go"),
         b(text="✖️ Отмена", callback_data="cancel")],
    ])


CYCLES = {"aspect": editor.ASPECTS, "max_len": editor.LENGTHS, "language": editor.LANGUAGES}


# ---------- Команды ----------

@dp.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(
        "Привет! Я монтирую короткие видео для Reels, TikTok и Shorts.\n\n"
        "Просто отправь мне видео (до 5 минут), выбери, что сделать, и я пришлю готовый ролик:\n"
        "✂️ уберу паузы и тишину\n"
        "💬 добавлю субтитры (русский и казахский)\n"
        "📐 сделаю вертикальный формат 9:16\n"
        "🎵 добавлю музыку, 🎨 цвет, ✨ плавное начало и конец\n\n"
        f"Бесплатно: {plans.FREE_DAILY} видео в день до {plans.FREE_MAX_SEC} секунд.\n"
        "Тарифы: /plans  ·  Мой тариф: /me"
    )


@dp.message(Command("me"))
async def cmd_me(message: Message):
    user = db.get_user(message.from_user.id)
    if db.is_pro(user):
        plan = f"Pro до {user['pro_until'].replace('T', ' ')[:16]}"
        daily = plans.PRO_DAILY
    else:
        plan, daily = "Бесплатный", plans.FREE_DAILY
    await message.answer(
        f"Тариф: {plan}\nСегодня использовано: {user['used_today']} из {daily}\n"
        f"Разовых видео: {user['credits']}"
    )


@dp.message(Command("plans"))
async def cmd_plans(message: Message):
    rows = [[InlineKeyboardButton(text=f"{p['title']} — {p['stars']} ⭐", callback_data=f"buy:{key}")]
            for key, p in plans.PRODUCTS.items()]
    await message.answer(
        f"Бесплатно: {plans.FREE_DAILY} видео в день, до {plans.FREE_MAX_SEC} сек.\n"
        f"Pro: до {plans.PRO_DAILY} видео в день, до {plans.PRO_MAX_SEC // 60} минут.\n\n"
        "Оплата через Telegram Stars:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@dp.message(Command("paysupport"))
async def cmd_paysupport(message: Message):
    await message.answer("Проблема с оплатой? Напиши, что случилось, и мы ответим. Если видео не обработалось, "
                         "попытка возвращается автоматически.")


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


# ---------- Оплата Telegram Stars ----------

@dp.callback_query(F.data.startswith("buy:"))
async def on_buy(call: CallbackQuery):
    key = call.data.split(":", 1)[1]
    p = plans.PRODUCTS[key]
    await bot.send_invoice(
        chat_id=call.message.chat.id,
        title=p["title"],
        description=p["description"],
        payload=key,
        currency="XTR",  # XTR = Telegram Stars, платёжный провайдер не нужен
        prices=[LabeledPrice(label=p["title"], amount=p["stars"])],
    )
    await call.answer()


@dp.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery):
    await query.answer(ok=query.invoice_payload in plans.PRODUCTS)


@dp.message(F.successful_payment)
async def on_paid(message: Message):
    pay = message.successful_payment
    p = plans.PRODUCTS[pay.invoice_payload]
    user_id = message.from_user.id
    db.save_payment(user_id, pay.invoice_payload, pay.total_amount, pay.telegram_payment_charge_id)
    if "days" in p:
        db.add_pro_days(user_id, p["days"])
    if "credits" in p:
        db.add_credits(user_id, p["credits"])
    await message.answer(f"Спасибо! «{p['title']}» активирован. Отправляй видео 🎬")


# ---------- Приём видео ----------

@dp.message(F.video | (F.document & F.document.mime_type.startswith("video/")))
async def on_video(message: Message):
    media = message.video or message.document
    size_mb = (media.file_size or 0) / 1024 / 1024
    if size_mb > MAX_DOWNLOAD_MB:
        await message.answer(
            f"Файл {size_mb:.0f} МБ, а Telegram даёт ботам скачивать только до {MAX_DOWNLOAD_MB} МБ.\n"
            "Сожми видео (например, экспорт в 720p) и отправь снова."
        )
        return

    duration = float(getattr(media, "duration", 0) or 0)
    ok, reason, _ = db.check_quota(message.from_user.id, duration)
    if not ok:
        await message.answer(reason)
        return

    job = Job(user_id=message.from_user.id, chat_id=message.chat.id, file_id=media.file_id, duration=duration)
    pending[job.user_id] = job
    await message.answer("Отметь, что сделать с видео (✅ = включено), и нажми «Начать монтаж»:",
                         reply_markup=options_keyboard(job.options))


@dp.callback_query(F.data.startswith(("opt:", "cycle:")))
async def on_option(call: CallbackQuery):
    job = pending.get(call.from_user.id)
    if not job:
        await call.answer("Сначала отправь видео", show_alert=True)
        return
    kind, name = call.data.split(":", 1)
    o = job.options
    if kind == "opt":
        setattr(o, name, not getattr(o, name))
    else:
        values = CYCLES[name]
        setattr(o, name, values[(values.index(getattr(o, name)) + 1) % len(values)])
    if name == "music" and o.music and not editor.pick_music():
        o.music = False
        await call.answer("В папке music нет треков, добавь mp3 файлы", show_alert=True)
        return
    await call.message.edit_reply_markup(reply_markup=options_keyboard(o))
    await call.answer()


@dp.callback_query(F.data == "cancel")
async def on_cancel(call: CallbackQuery):
    pending.pop(call.from_user.id, None)
    await call.message.edit_text("Отменено. Можешь отправить другое видео.")


@dp.callback_query(F.data == "go")
async def on_go(call: CallbackQuery):
    job = pending.pop(call.from_user.id, None)
    if not job:
        await call.answer("Сначала отправь видео", show_alert=True)
        return
    o = job.options
    if not (o.cut_silence or o.subtitles or o.music or o.fades or o.color or o.aspect != "orig" or o.max_len):
        pending[job.user_id] = job
        await call.answer("Ничего не выбрано. Отметь хотя бы одну опцию.", show_alert=True)
        return
    ok, reason, use_credit = db.check_quota(job.user_id, job.duration)
    if not ok:
        await call.message.edit_text(reason)
        return
    job.use_credit = use_credit
    db.consume(job.user_id, use_credit)
    await queue.put(job)
    await call.message.edit_text(f"⏳ Видео в очереди (место: {queue.qsize()}). Пришлю, когда будет готово.")


# ---------- Обработка очереди ----------

async def handle_job(job: Job):
    workdir = WORK_DIR / uuid.uuid4().hex
    workdir.mkdir(parents=True)
    status = await bot.send_message(job.chat_id, "⬇️ Скачиваю видео...")
    log.info("Задача: user=%s, опции=%s", job.user_id, job.options)
    loop = asyncio.get_running_loop()

    async def set_status(text: str):
        try:
            await status.edit_text(text)
        except Exception:
            pass  # статус не важен, ошибка тут не должна ломать монтаж

    def on_step(text: str):
        # вызывается из рабочего потока, поэтому через run_coroutine_threadsafe
        asyncio.run_coroutine_threadsafe(set_status(text), loop)

    try:
        src = workdir / "input.mp4"
        await bot.download(job.file_id, destination=src)
        result, notes = await asyncio.to_thread(editor.process, src, workdir, job.options, on_step)

        size_mb = result.stat().st_size / 1024 / 1024
        if size_mb > MAX_UPLOAD_MB:
            raise RuntimeError(f"Готовое видео {size_mb:.0f} МБ, это больше лимита Telegram ({MAX_UPLOAD_MB} МБ)")

        await status.edit_text("📤 Отправляю...")
        await bot.send_video(job.chat_id, FSInputFile(result), caption="\n".join(["Готово ✅", *notes]),
                             supports_streaming=True)
        await status.delete()
    except Exception as e:
        log.exception("Ошибка обработки видео")
        db.refund(job.user_id, job.use_credit)
        await bot.send_message(job.chat_id, "😔 Не получилось обработать видео. Попытка не списана, "
                                            f"попробуй ещё раз.\n\nПричина: {str(e)[:300]}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def worker():
    while True:
        job = await queue.get()
        try:
            await handle_job(job)
        finally:
            queue.task_done()


async def main():
    if not shutil.which(editor.FFMPEG):
        raise SystemExit("ffmpeg не найден. Установи его (см. README).")
    log.info("ffmpeg: %s", editor.FFMPEG)
    if not editor.has_subtitles_filter():
        log.warning("В ffmpeg нет фильтра subtitles (libass): субтитры работать не будут. На macOS: brew install ffmpeg-full")
    WORK_DIR.mkdir(exist_ok=True)
    for _ in range(WORKERS):
        asyncio.create_task(worker())
    log.info("Бот запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
