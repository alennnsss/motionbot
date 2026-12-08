"""Самопроверка «Видео с нуля» без сети и без Telegram: сценарий, оплата 300 ⭐, возврат, сборка ролика (вместо диктора — гудок).
Запуск: venv/bin/python tools/scratch_check.py [папка, куда сохранить ролик]"""

import asyncio
import os
import sys
import tempfile
import wave
from datetime import datetime
from pathlib import Path

os.environ.update(DB_PATH=str(Path(tempfile.mkdtemp()) / "test.db"), LIMITS_ENABLED="true",  # до импорта db и config
                  BOT_TOKEN="42:TEST", ADMIN_IDS="900", LOCAL_API_URL="")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np  # noqa: E402

import ai  # noqa: E402
import bot  # noqa: E402
import db  # noqa: E402
import editor  # noqa: E402
import scratch  # noqa: E402
from aiogram.types import Message, SuccessfulPayment, User  # noqa: E402

RAW = {"title": "Кофейня", "voice": "denis", "bg": "#F5E6D0", "accent": "#E8B878", "cta": "Ждём вас на кофе", "scenes": [
    {"type": "title", "say": "Почему утренний кофе бывает невкусным?", "text": "Почему кофе невкусный"},
    {"type": "photo", "say": "Чаще всего зерно просто старое.", "text": "Старое зерно", "query": "coffee beans"},
    {"type": "number", "say": "Набор зерна у нас стоит двенадцать тысяч девятьсот тенге.", "value": "12 900 ₸",
     "text": "набор свежего зерна"},
    {"type": "list", "say": "Обжариваем каждый день, варим при вас и открыты с восьми утра.", "text": "Что у нас иначе",
     "items": ["Обжарка каждый день", "Варим при вас", "Открыты с восьми утра без выходных"]},
    {"type": "bars", "say": "Сравните, сколько дней проходит после обжарки.", "text": "Дней после обжарки", "unit": "дн.",
     "items": [{"label": "У нас", "value": 2}, {"label": "В магазине", "value": 90}]},
    {"type": "photo", "say": "Қазақша әріптер де дұрыс шығады.", "text": "Әңгіме үстінде", "query": "coffee shop"}]}

# ответ ИИ проверяется: мусор выбрасываем, сцену с плохими данными показываем текстом, светлый фон темним
script = scratch.clean(RAW)
assert [s["type"] for s in script["scenes"]] == [s["type"] for s in RAW["scenes"]] and script["bg"] != RAW["bg"], script
bad = scratch.clean({"voice": "irina", "bg": 5, "scenes": [
    "x", {"say": "!!"}, {"say": "Раз два.", "type": "number", "value": "много"}, {"say": "Три.", "type": "list", "items": ["один"]},
    {"say": "Пять.", "type": "bars", "items": [{"label": "a", "value": True}]}]})
assert [s["type"] for s in bad["scenes"]] == ["title"] * 3 and bad["voice"] == "denis", bad
assert all(s["text"] for s in bad["scenes"]), bad
for junk in (None, {}, {"scenes": "x"}, {"scenes": [{"say": "Одна."}]}):
    try:
        scratch.clean(junk)
    except ValueError:
        continue
    raise AssertionError(junk)
assert scratch._count("12 900 ₸", 0.5) == "6 450 ₸" and scratch._count("до 70%", 0.5) == "до 35%"


async def flow():
    """Оплата → описание → сценарий → правка → монтаж: списалось одно видео с нуля, при сбое оно вернулось."""
    said = []

    class FakeSession(bot.AiohttpSession):
        async def make_request(self, b, method, timeout=None):
            said.append(getattr(method, "text", None) or type(method).__name__)
            return msg("x") if type(method).__name__.startswith(("Send", "Edit")) else True
    bot.bot.session = FakeSession()

    def msg(text=None, **kw):
        return Message(message_id=1, date=datetime.now(), chat={"id": 1, "type": "private"}, text=text,
                       from_user=User(id=1, is_bot=False, first_name="U"), **kw).as_(bot.bot)

    scratch.ready = lambda: False
    await bot.cmd_scratch(msg(bot.BTN_SCRATCH))
    assert said == [bot.SCRATCH_OFF], said  # не можем сделать — счёт не выставляем
    scratch.ready = lambda: True
    db.add_pro_days(1, 30)
    db.add_credits(1, 5)
    await bot.cmd_scratch(msg(bot.BTN_SCRATCH))
    assert said[-1] == "SendInvoice" and not bot.brief_waiting, said  # Pro и разовые видео не подходят

    await bot.on_paid(msg(successful_payment=SuccessfulPayment(
        currency="XTR", total_amount=300, invoice_payload="scratch", telegram_payment_charge_id="c", provider_payment_charge_id="")))
    assert db.get_user(1)["scratch"] == 1 and db.get_user(1)["credits"] == 5 and bot.brief_waiting == {1}
    assert not bot.is_brief(msg("/me")) and not bot.is_brief(msg(bot.BTN_BALANCE)) and bot.brief_waiting == {1}

    ai.video_script = lambda *a: {}
    assert bot.is_brief(msg("реклама"))
    await bot.on_brief(msg("реклама"))
    assert bot.brief_waiting == {1} and 1 not in bot.sessions and db.get_user(1)["scratch"] == 1  # ИИ не смог — ждём снова
    asked = []
    ai.video_script = lambda *a: asked.append(a) or RAW
    assert bot.is_brief(msg("реклама кофейни"))
    await bot.on_brief(msg("реклама кофейни"))
    s = bot.sessions[1]
    assert s.script == script and "Чаще всего зерно" in bot.render(s)[0] and db.get_user(1)["scratch"] == 1
    (s.workdir / "input.mp4").write_bytes(b"old")
    await bot.on_text(msg("короче"))
    assert asked[-1][0] == "реклама кофейни" and asked[-1][3] == "короче" and not (s.workdir / "input.mp4").exists()

    await bot.start_job(s)
    assert s.charge == "scratch" and db.get_user(1)["scratch"] == 0 and db.get_user(1)["used_today"] == 0
    bot.queue.get_nowait()

    def broken(*a):
        raise RuntimeError("нет голоса")
    real, scratch.build = scratch.build, broken
    await bot.handle_job(s)
    scratch.build = real
    assert db.get_user(1)["scratch"] == 1 and not s.busy and not s.has_result
    assert db.check_scratch(900) == (True, "", "")  # админу бесплатно


def beep(sc, workdir):
    for i, scene in enumerate(sc["scenes"]):
        t = np.arange(int(22050 * len(scene["say"]) / 14)) / 22050
        with wave.open(str(workdir / f"say_{i}.wav"), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(22050)
            f.writeframes((np.cos(t * 1400) * 6000).astype(np.int16).tobytes())


def stock(query, n, dest, index, check=None):
    """Вторую картинку «не нашли» — сцена должна стать текстовой."""
    if index != 1:
        return []
    dest.mkdir(exist_ok=True)
    g = scratch.Image.linear_gradient("L").resize((900, 900))
    scratch.Image.merge("RGB", (g, g.rotate(90), g.rotate(180))).save(dest / "a.jpg")
    return [dest / "a.jpg"]


asyncio.run(flow())
ai.available = lambda *a: False
scratch.speak, scratch.photos.search_photos = beep, stock
with tempfile.TemporaryDirectory() as tmp:
    T = Path(sys.argv[1] if len(sys.argv) > 1 else tmp)
    T.mkdir(exist_ok=True)
    opt = scratch.options(script)
    t0 = datetime.now()
    src = scratch.build(script, T, opt)
    built = (datetime.now() - t0).total_seconds()
    length = editor.get_duration(src)
    assert editor.words_cache(src, T, opt, "").exists(), "речь распознаётся заново, хотя текст известен"
    words = editor._cached_words(src, T, opt, lambda text: None)
    assert "".join(w[2] for w in words).strip() == " ".join(s["say"] for s in script["scenes"])
    assert abs(words[-1][1] + scratch.PAUSE - length) < 0.15, (words[-1], length)  # звук и картинка не разошлись
    out, notes = editor.process(src, T, opt)
    assert abs(editor.get_duration(out) - length - 3) < 0.3, notes  # плюс финальный слайд
    print(f"ok: сценарий, оплата, возврат, ролик {length:.0f} сек собран за {built:.0f} сек; {notes}")
