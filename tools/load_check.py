"""Нагрузка на приложение: сколько человек могут сидеть в нём одновременно. Свой сервер и временная база на этом компьютере,
рабочий бот и Telegram не участвуют. Каждый «человек» открывает приложение и раз в 3 секунды спрашивает состояние, как страница.
Запуск: venv/bin/python tools/load_check.py [люди через запятую, по умолчанию 100,300,1000,2000]"""

import asyncio
import hashlib
import hmac
import json
import multiprocessing
import os
import random
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

TOKEN, PORT = "42:TEST", 8096
URL = f"http://127.0.0.1:{PORT}"
STEP_SEC = 10  # сколько держим каждое число людей


def login(uid: int) -> dict:
    data = {"auth_date": str(int(time.time())), "user": json.dumps({"id": uid, "first_name": f"U{uid}"})}
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret, "\n".join(f"{k}={v}" for k, v in sorted(data.items())).encode(), hashlib.sha256).hexdigest()
    return {"Authorization": "tma " + urlencode(data)}


def serve(ready):
    os.environ.update(DB_PATH=str(Path(tempfile.mkdtemp()) / "load.db"), LIMITS_ENABLED="true", BOT_TOKEN=TOKEN, ADMIN_IDS="900",
                      LOCAL_API_URL="", WEBAPP_URL="https://app.test")  # до импорта db и config
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import logging

    import bot
    import webapp
    logging.disable(logging.CRITICAL)

    async def run():
        await webapp.start(bot, PORT)
        ready.set()
        await asyncio.Event().wait()
    asyncio.run(run())


async def main(steps: list[int]):
    import aiohttp
    took, failed = [], []

    async def get(http, path, headers=None):
        t = time.perf_counter()
        try:
            async with http.get(URL + path, headers=headers) as r:
                await r.read()
                if r.status != 200:
                    failed.append(f"{path} {r.status}")
        except Exception as e:
            failed.append(f"{path} {type(e).__name__}")
        took.append(time.perf_counter() - t)

    async def person(http, uid, until):
        headers = login(uid)
        await asyncio.sleep(random.random() * 3)
        await asyncio.gather(*(get(http, p) for p in ("/app/", "/app/app.css", "/app/app.js")))
        await asyncio.gather(*(get(http, p, headers) for p in ("/api/state", "/api/catalog", "/api/videos")))
        while time.time() < until:
            await asyncio.sleep(3)
            await get(http, "/api/state", headers)

    async def heavy(http, uid, mb=16):  # загрузка видео частями: сервер пишет её на диск, пока остальные листают приложение
        part, size, headers = os.urandom(8 << 20), mb << 20, login(uid)
        for at in range(0, size, len(part)):
            t = time.perf_counter()
            async with http.post(f"{URL}/api/upload?offset={at}&size={size}", data=part, headers=headers) as r:
                if r.status not in (200, 415):  # 415 в конце: это не настоящее видео
                    failed.append(f"upload {r.status}")
            uploads.append(len(part) / (1 << 20) / (time.perf_counter() - t))

    print("людей | запросов/с | обычно, мс | 95%, мс | худший, мс | ошибок")
    result = {}
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0), timeout=aiohttp.ClientTimeout(total=30)) as http:
        for n in steps:
            took.clear()
            failed.clear()
            t = time.time()
            await asyncio.gather(*(person(http, 1000 + i, t + STEP_SEC) for i in range(n)))
            ms = sorted(x * 1000 for x in took)
            result[n] = (ms[int(len(ms) * 0.95)], len(failed))
            print(f"{n:5} | {len(ms) / (time.time() - t):10.0f} | {ms[len(ms) // 2]:10.0f} | {result[n][0]:7.0f} | {ms[-1]:10.0f} | "
                  f"{len(failed)} {sorted(set(failed))[:3] or ''}", flush=True)
        uploads, calm = [], len(failed)
        took.clear()
        t = time.time()
        await asyncio.gather(*(heavy(http, 50_000 + i) for i in range(20)), *(person(http, 1000 + i, t + 6) for i in range(100)))
        ms = sorted(x * 1000 for x in took)
        print(f"20 загрузок по 16 МБ и 100 человек сразу: {time.time() - t:.0f} сек, остальным 95% ответов за {ms[int(len(ms) * 0.95)]:.0f} мс, "
              f"ошибок {len(failed) - calm}")
    return result


if __name__ == "__main__":
    people = [int(x) for x in (sys.argv[1] if len(sys.argv) > 1 else "100,300,1000,2000").split(",")]
    import resource
    resource.setrlimit(resource.RLIMIT_NOFILE, (10240, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
    event = multiprocessing.Event()
    server = multiprocessing.Process(target=serve, args=(event,), daemon=True)
    server.start()
    assert event.wait(60), "сервер не запустился"
    try:
        found = asyncio.run(main(people))
    finally:
        server.terminate()
    assert found[people[0]][1] == 0 and found[people[0]][0] < 1000, found
    print("ok")
