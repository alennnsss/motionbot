"""Самопроверка меню: кнопки, «Мои ролики», реферальная награда, поддержка. Без сети, на временной базе.
Запуск: venv/bin/python tools/menu_check.py"""

import asyncio
import itertools
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

os.environ.update(DB_PATH=str(Path(tempfile.mkdtemp()) / "test.db"), LIMITS_ENABLED="true",  # до импорта db и config
                  BOT_TOKEN="42:TEST", ADMIN_IDS="900", LOCAL_API_URL="")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot  # noqa: E402
import db  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, SuccessfulPayment, Update, User, Video  # noqa: E402

ids = itertools.count(1)
sent = []  # что бот отправил: (метод, объект запроса)
ME = User(id=42, is_bot=True, first_name="Bot", username="test_bot")


class FakeSession(BaseSession):
    async def make_request(self, b, method, timeout=None):
        name = type(method).__name__
        sent.append((name, method))
        if name == "GetMe":
            return ME
        if name.startswith("Send"):
            video = Video(file_id="DONE", file_unique_id="d", width=1, height=1, duration=5) if name == "SendVideo" else None
            return msg(method.chat_id, getattr(method, "text", None), ME, video=video).as_(b)
        return True

    async def close(self):
        pass

    async def stream_content(self, *a, **k):
        yield b""


def msg(uid, text=None, user=None, **kw):
    return Message(message_id=next(ids), date=datetime.now(), chat=Chat(id=uid, type="private"),
                   from_user=user or User(id=uid, is_bot=False, first_name=f"U{uid}"), text=text, **kw)


async def feed(**kw):
    sent.clear()
    await bot.dp.feed_update(bot.bot, Update(update_id=next(ids), **kw))
    return [(n, m) for n, m in sent if n not in ("GetMe", "AnswerCallbackQuery")]


async def say(uid, text=None, **kw):
    return await feed(message=msg(uid, text, **kw))


async def press(uid, data):
    return await feed(callback_query=CallbackQuery(id="1", chat_instance="1", data=data, message=msg(uid, "x", ME),
                                                   from_user=User(id=uid, is_bot=False, first_name="U")))


async def main():
    bot.bot.session = FakeSession()

    # без бесплатных видео: цена в приветствии, вместо приёма видео — тарифы с кнопками
    bot.plans.FREE_VIDEOS = 0
    assert "Одно видео — 90 ⭐" in (await say(70, "/start"))[0][1].text
    for text in (bot.BTN_GO, bot.BTN_BALANCE, "/plans"):
        [(_, m)] = await say(70, text)
        assert "бесплатн" not in m.text.lower().replace("правки к нему бесплатные", "") and m.reply_markup.inline_keyboard, m.text
    [(_, m)] = await say(70, video=Video(file_id="A", file_unique_id="a", width=1, height=1, duration=2))
    assert "Монтаж платный" in m.text and m.reply_markup.inline_keyboard and 70 not in bot.sessions, m.text
    bot.plans.FREE_VIDEOS = 1  # остальное проверяем с бесплатным видео

    # меню приходит со /start, раскладка и цвета как на образце
    [(_, m)] = await say(1, "/start")
    assert [[k.style for k in row] for row in m.reply_markup.keyboard] == [["primary"], [None], ["success", "primary"], [None, None]]
    for text, part in [(bot.BTN_GO, "Пришли видео"), (bot.BTN_BALANCE, "Бесплатных видео осталось: 1"),
                       (bot.BTN_VIDEOS, "появятся"), (bot.BTN_REF, "start=ref_1\n")]:
        [(_, m)] = await say(1, text)
        assert part in m.text, (text, m.text)

    db.consume(1, "free")
    [(_, m)] = await say(1, bot.BTN_BALANCE)
    assert "Следующее бесплатное: " in m.text, m.text
    [(_, m)] = await say(1, bot.BTN_GO)
    assert "Следующее будет доступно" in m.text and m.reply_markup.inline_keyboard, m.text
    db.refund(1, "free")

    # кнопка меню не попадает в текст заголовка, который бот ждёт; «Начать монтаж» возвращает к настройкам
    s = bot.sessions[1] = bot.Session(1, 1, "f", 10, Path(tempfile.mkdtemp()), awaiting_text="hook")
    await say(1, bot.BTN_BALANCE)
    assert s.awaiting_text == "hook" and not s.options.hook_text
    s.awaiting_text = ""
    [(_, m)] = await say(1, bot.BTN_GO)
    assert m.text == bot.MENU_TEXT
    del bot.sessions[1]

    # реферал: сам себя, несуществующий и «старый» пользователь не считаются; награда один раз
    await say(1, "/start ref_1")
    await say(1, "/start ref_777")
    assert db.get_user(1)["ref_by"] is None
    await say(2, "/start ref_1")
    await say(3, "/start")
    await say(2, "/start ref_3")
    assert db.get_user(2)["ref_by"] == 1
    video = db.add_video(2, 10, "{}", False)
    db.finish_video(video, file_id="FILE")
    sent.clear()
    await bot.thank_referrer(2)
    await bot.thank_referrer(2)
    assert db.get_user(1)["credits"] == bot.plans.REF_CREDITS and [m.chat_id for _, m in sent] == [1]
    db.add_video(3, 10, "{}", False)
    await say(3, "/start ref_1")
    assert db.get_user(3)["ref_by"] is None

    # мои ролики: свой отдаём, чужой нет
    [(_, m)] = await say(2, bot.BTN_VIDEOS)
    assert m.reply_markup.inline_keyboard[0][0].callback_data == f"video:{video}"
    [(name, m)] = await press(2, f"video:{video}")
    assert name == "SendVideo" and m.video == "FILE"
    assert await press(1, f"video:{video}") == []

    # поддержка: вопрос админу, ответ реплаем обратно; следующий текст — уже не вопрос
    await say(2, bot.BTN_SUPPORT)
    (_, q), (_, ok) = await say(2, "не пришло видео")
    assert q.chat_id == 900 and "ID 2 " in q.text and "не пришло видео" in q.text and "Передал" in ok.text
    assert all(m.chat_id == 2 for _, m in await say(2, "ещё текст"))
    out = await say(900, "уже чиним", reply_to_message=msg(900, q.text, ME))
    assert [(n, m.chat_id) for n, m in out] == [("SendMessage", 2), ("CopyMessage", 2), ("SendMessage", 900)], out
    assert all(m.chat_id == 3 for _, m in await say(3, "я не админ", reply_to_message=msg(3, q.text, ME)))
    await say(2, "/paysupport")
    out = await say(2, photo=[PhotoSize(file_id="P", file_unique_id="p", width=1, height=1)], caption="скрин")
    assert out[0][0] == "SendPhoto" and out[0][1].chat_id == 900 and "скрин" in out[0][1].caption
    # вместо вопроса кнопка меню или видео: ожидание снято, админу ничего не ушло
    await say(2, bot.BTN_SUPPORT)
    await say(2, bot.BTN_BALANCE)
    assert not bot.support_waiting and all(m.chat_id == 2 for _, m in await say(2, "привет"))
    await say(2, bot.BTN_SUPPORT)
    out = await say(2, video=Video(file_id="V", file_unique_id="v", width=1, height=1, duration=5))
    assert out[0][1].text == bot.MENU_TEXT and not bot.support_waiting

    # «ИИ смонтирует всё сам»: сразу в очередь, без опроса; «Начать монтаж» без настроек по-прежнему не запускается
    s = bot.sessions[2]
    assert await press(2, "go") == [] and not s.busy
    await press(2, "auto")
    assert s.busy and s.options.auto == "run" and bot.queue.get_nowait() is s
    bot.queue.task_done()
    s.busy = False
    s.options.auto = "done"
    assert all(k.callback_data != "auto" for row in bot.main_menu(s.options).inline_keyboard for k in row)

    # группы меню, шрифт → цвет, кнопка от старого вопроса ничего не меняет
    s.options = bot.editor.EditOptions()
    await press(2, "menu:pics")
    await press(2, "opt:facts")
    assert s.screen == "pics" and s.options.facts
    await press(2, "menu:")
    in_groups = {n for _, names in bot.GROUPS.values() for n in names}
    assert in_groups == set(bot.LABELS) and all(hasattr(s.options, n) for n in in_groups)
    await press(2, "opt:subtitles")
    await press(2, "ans:sub_preset:0")
    assert [q[0] for q in s.quiz[:2]] == ["sub_font", "sub_color"], [q[0] for q in s.quiz]
    await press(2, "ans:sub_font:3")
    await press(2, "ans:sub_font:5")  # второе нажатие на старую кнопку
    assert s.options.sub_font == "Montserrat Black" and s.quiz[0][0] == "sub_color"
    await press(2, "ans:sub_color:1")
    assert s.options.sub_color == "yellow"
    s.stop_waiting()
    # шаблон дизайна: один вопрос с видео, вид ставится целиком, кнопка показывает выбранный
    [(name, m)] = [x for x in await press(2, "template") if x[0].startswith("Send")]
    assert name == "SendAnimation" and f"{len(bot.templates.TEMPLATES)}. Мотивация" in m.caption and len(m.caption) <= 1024, m
    await press(2, "ans:template:1")
    assert (s.options.template, s.options.sub_anim, s.options.cta_style) == ("Хайп", "pop", "follow") and not s.quiz
    assert any("Хайп" in k.text for row in bot.main_menu(s.options).inline_keyboard for k in row)
    await press(2, "save_template")
    [mine] = db.user_templates(2)
    s.options.sub_anim = "none"
    await press(2, "template")
    await press(2, f"ans:template:{len(bot.templates.TEMPLATES)}")  # свой шаблон — после готовых
    assert s.options.template == mine["title"] and s.options.sub_anim == "pop", s.options
    assert bot.news.NEWS[0][1] in (await say(2, "/news"))[0][1].text
    s.options.cta = s.options.hook = False
    s.options.max_len = 45
    await press(2, "cycle:max_len")
    assert s.options.max_len == 0
    # слайд по примеру: ждём картинку, фон финального слайда уже не спрашиваем
    async def fake_download(file_id, destination):
        Path(destination).write_bytes(b"x")
    object.__setattr__(bot.bot, "download", fake_download)
    bot.photos.to_jpg = lambda raw, path: path.write_bytes(b"x")
    await press(2, "opt:cta")
    await press(2, "ans:cta_text:0")
    await press(2, "ans:cta_style:16")  # последний вариант — «Как на моём фото»
    assert s.awaiting_ref == "cta"
    await say(2, photo=[PhotoSize(file_id="P", file_unique_id="p", width=1, height=1)])
    assert s.options.cta_ref and not s.awaiting_ref and not s.quiz, s

    # готовый ролик сохраняется в «Мои ролики»
    s = bot.sessions[2]
    (s.workdir / "input.mp4").write_bytes(b"x")
    bot.editor.process = lambda src, workdir, options, on_step: (src, [])
    s.video_id = db.add_video(2, 5, "{}", False)
    await bot.handle_job(s)
    row = db.my_videos(2)[0]
    assert (row["id"], row["status"], row["file_id"]) == (s.video_id, "done", "DONE"), dict(row)
    # стиль прошлого ролика повторяется, тексты и файлы — нет
    new = bot.Session(2, 2, "f", 10, s.workdir)
    bot.repeat_style(new)
    assert new.options.sub_font == "Montserrat Black" and new.options.facts and not new.options.cta_ref, new.options

    async def next_job():
        await bot.handle_job(bot.queue.get_nowait())
        bot.queue.task_done()

    # правка после готового ролика: монтаж сам, без нового видео; правка во время монтажа ждёт его конца
    bot.ai.available = lambda: False
    s = bot.sessions[2]
    out = await say(2, "замени Маша на Магжан")
    assert s.busy and bot.queue.qsize() == 1 and ("Маша", "Магжан") in s.options.replacements, out
    out = await say(2, "субтитры больше")
    assert s.pending == ["субтитры больше"] and "Записал" in out[0][1].text, out
    size = s.options.sub_size
    await next_job()
    assert not s.pending and s.busy and s.options.sub_size != size and bot.queue.qsize() == 1, s
    await next_job()
    assert not s.busy and bot.queue.empty()

    # бот перезапустился и стёр диск: правка сама скачивает исходник и присланные файлы
    files, photo = dict(s.files), s.options.cta_ref
    assert photo in files, files
    bot.shutil.rmtree(s.workdir)
    bot.sessions.clear()
    out = await say(2, "вместо Алмата напиши Алматы")
    back = bot.sessions[2]
    assert back is not s and back.busy and back.has_result and back.options.sub_font == "Montserrat Black", out
    assert ("Маша", "Магжан") in back.options.replacements and len(back.options.replacements) == 2, back.options.replacements
    await next_job()
    assert (back.workdir / "input.mp4").exists() and Path(photo).exists() and not back.busy

    # монтаж упал: кнопка повторяет его без нового видео
    ok_process, bot.editor.process = bot.editor.process, lambda *a: 1 / 0
    sent.clear()
    await say(2, "субтитры меньше")
    await next_job()
    assert any(n == "SendMessage" and m.reply_markup == bot.RETRY for n, m in sent), sent
    bot.editor.process = ok_process
    await press(2, "retry")
    assert back.busy
    await next_job()
    assert not back.busy
    await press(2, "cancel")
    assert db.load_session(2) is None and bot.current(2) is None

    # человек заблокировал бота: очередь живёт дальше, попытка вернулась
    async def blocked(*a, **k):
        raise RuntimeError("Forbidden: bot was blocked by the user")
    real, bot.bot.session.make_request = bot.bot.session.make_request, blocked
    db.get_user(5)
    db.consume(5, "free")
    dead = bot.Session(5, 5, "f", 5, Path(tempfile.mkdtemp()), charge="free", busy=True, video_id=db.add_video(5, 5, "{}", False))
    bot.queue.put_nowait(dead)
    task = asyncio.create_task(bot.worker())
    await asyncio.wait_for(bot.queue.join(), 5)
    assert not task.done() and not dead.busy and db.get_user(5)["free_used"] == 0
    task.cancel()
    bot.bot.session.make_request = real
    for url in ("http://127.0.0.1:8080/", "http://localhost/", "file:///etc/passwd", "http://169.254.169.254/"):
        try:
            bot.website.check_public(url)
            raise AssertionError(url)
        except ValueError:
            pass
    bot.shutil.rmtree(s.workdir, ignore_errors=True)

    # склейка: второе видео до монтажа доклеивается к первому, монтаж получает одно видео
    await say(7, video=Video(file_id="A", file_unique_id="a", width=1, height=1, duration=2))
    out = await say(7, video=Video(file_id="B", file_unique_id="b", width=1, height=1, duration=3))
    s7 = bot.sessions[7]
    assert s7.extra == ["B"] and s7.duration == 5 and "склею все 2" in out[0][1].text, (s7, out)
    out = await say(7, video=Video(file_id="C", file_unique_id="c", width=1, height=1, duration=60))
    assert s7.extra == ["B"] and "Склеенный ролик выйдет 65 сек" in out[0][1].text, out  # бесплатно — до 60 сек

    async def real_download(file_id, destination):
        bot.editor.run([bot.editor.FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:duration=1", "-f", "mp4", str(destination)])
    object.__setattr__(bot.bot, "download", real_download)
    seen = []
    bot.editor.process = lambda src, workdir, options, on_step: (seen.append(bot.editor.get_duration(src)) or src, [])
    s7.video_id = db.add_video(7, 5, "{}", False)
    await bot.handle_job(s7)
    assert seen and abs(seen[0] - 2) < 0.2 and not s7.extra and not list(s7.workdir.glob("clip*")), (seen, s7)
    bot.shutil.rmtree(s7.workdir)

    # админ в Telegram: статистика, карточка, кнопки, ответ реплаем, рассылка, уведомление об оплате
    [(_, m)] = await say(900, "/stats")
    assert "Пользователей:" in m.text and "Заработано ⭐:" in m.text, m.text
    assert not [x for x in await say(1, "/stats") if "Пользователей" in (getattr(x[1], "text", "") or "")]  # не админу — нет
    db.touch_user(1, "client_one", "Клиент")
    [(_, card)] = await say(900, "/user @Client_One")
    assert card.text.startswith("👤 ID 1 · Клиент · @client_one") and card.reply_markup, card.text
    credits = db.get_user(1)["credits"]
    await press(900, "adm:cred:1")
    assert db.get_user(1)["credits"] == credits + 5
    await press(900, "adm:block:1")
    assert db.is_blocked(1)
    await press(900, "adm:block:1")
    assert not db.is_blocked(1)
    await press(1, "adm:cred:1")  # не админ нажал чужую кнопку — ничего
    assert db.get_user(1)["credits"] == credits + 5
    out = await say(900, "привет от админа", reply_to_message=msg(900, card.text, ME))
    assert any(n == "CopyMessage" and m.chat_id == 1 for n, m in out), out
    [(_, m)] = await say(900, "/user 99999")
    assert "нет в базе" in m.text
    [(_, m)] = await say(900, "/broadcast Новые стили\nсубтитров!")
    assert "Отправить это сообщение" in m.text and "Новые стили\nсубтитров!" in m.text
    await press(900, "adm:bc:go")
    await asyncio.sleep(0.5)
    got = [m for n, m in sent if n == "SendMessage" and m.text == "Новые стили\nсубтитров!"]
    report = [m for n, m in sent if n == "SendMessage" and "Рассылка готова" in (m.text or "")]
    assert got and {m.chat_id for m in got} >= {1, 2} and report, (got, report)
    out = await press(900, "adm:bc:go")  # повторное нажатие — второй рассылки нет
    assert not [m for n, m in out if n == "SendMessage" and m.text == "Новые стили\nсубтитров!"]
    out = await say(3, successful_payment=SuccessfulPayment(currency="XTR", total_amount=90, invoice_payload="one",
                                                            telegram_payment_charge_id="c1", provider_payment_charge_id="p1"))
    paid = db.get_user(3)["credits"]
    await say(3, successful_payment=SuccessfulPayment(currency="XTR", total_amount=90, invoice_payload="one",
                                                      telegram_payment_charge_id="c1", provider_payment_charge_id="p1"))
    assert db.get_user(3)["credits"] == paid  # Telegram прислал ту же оплату ещё раз
    note = [m for n, m in out if n == "SendMessage" and m.chat_id == 900]
    assert note and "⭐ Оплата 90 ⭐" in note[0].text and "/user 3" in note[0].text, out
    # ролики клиентов: /last и кнопки в карточке присылают видео админу, не админу — ничего
    vid = db.add_video(1, 5, "{}", False)
    db.finish_video(vid, file_id="CLIENT_VIDEO")
    [(_, m)] = await say(900, "/last")
    assert m.reply_markup.inline_keyboard[0][0].callback_data == f"adm:vid:{vid}", m.reply_markup
    out = await press(900, f"adm:vid:{vid}")
    assert [(m.chat_id, m.video) for n, m in out if n == "SendVideo"] == [(900, "CLIENT_VIDEO")], out
    assert f"/user 1" in out[0][1].caption
    [(_, card)] = await say(900, "/user 1")
    assert f"adm:vid:{vid}" in [k.callback_data for row in card.reply_markup.inline_keyboard for k in row]
    assert not [x for x in await press(1, f"adm:vid:{vid}") if x[0] == "SendVideo"]
    print("ok: меню, баланс, мои ролики, рефералы, поддержка, склейка, админ: /stats, /user, /broadcast, /last, оплаты")


asyncio.run(main())
