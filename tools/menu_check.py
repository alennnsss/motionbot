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
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, Update, User, Video  # noqa: E402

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

    # меню приходит со /start, раскладка и цвета как на образце
    [(_, m)] = await say(1, "/start")
    assert [[k.style for k in row] for row in m.reply_markup.keyboard] == [["primary"], ["success", "primary"], [None, None]]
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
    s.busy = False
    s.options.auto = "done"
    assert all(k.callback_data != "auto" for row in bot.main_menu(s.options).inline_keyboard for k in row)

    # готовый ролик сохраняется в «Мои ролики»
    s = bot.sessions[2]
    (s.workdir / "input.mp4").write_bytes(b"x")
    bot.editor.process = lambda src, workdir, options, on_step: (src, [])
    s.video_id = db.add_video(2, 5, "{}", False)
    await bot.handle_job(s)
    row = db.my_videos(2)[0]
    assert (row["id"], row["status"], row["file_id"]) == (s.video_id, "done", "DONE"), dict(row)
    bot.shutil.rmtree(s.workdir)
    print("ok: меню, баланс, мои ролики, рефералы, поддержка")


asyncio.run(main())
