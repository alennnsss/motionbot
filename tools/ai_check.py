"""Самопроверка цепочки ИИ без сети и трат: Claude → облачный OpenAI-совместимый (NVIDIA, Gemini, Groq...) → Ollama.
Вместо облака — поддельный сервер на localhost. Запуск: venv/bin/python tools/ai_check.py"""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ai  # noqa: E402

asked = []
busy = set()  # эти модели отвечают «перегружена»


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):  # /models — проверка ключа
        self.send_response(200 if self.headers["Authorization"] == "Bearer good" else 401)
        self.end_headers()
        self.wfile.write(b"{}")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        asked.append(body)
        if self.headers["Authorization"] != "Bearer good":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error": "bad key"}')
            return
        if body["model"] in busy:
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b"high demand")
            return
        text = '<think>думаю {не json}</think>\n```json\n{"hook": "Дом в горах"}\n```'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"choices": [{"message": {"content": text}}]}).encode())


server = HTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=server.serve_forever, daemon=True).start()

ai.ANTHROPIC_API_KEY = ""
ai._ollama_has = lambda model: False
ai.LLM_API_URL = f"http://127.0.0.1:{server.server_port}/v1"
ai.LLM_API_KEY, ai.LLM_MODEL, ai.LLM_VISION_MODEL = "good", "text-model", ""  # как LLM_VISION_MODEL=none

assert ai._json_from('<think>{"x": 1}</think> ok {"a": [1, 2]}') == {"a": [1, 2]}

# только текстовая модель: ИИ есть, а проверять фото нечем
assert ai.available() and not ai.available(vision=True)
assert ai.hook_title("про дом") == "Дом в горах"
assert asked[-1]["model"] == "text-model" and isinstance(asked[-1]["messages"][-1]["content"], str)

# кадры — лишь подсказка: без модели со зрением вопрос уходит текстом
ai.ask_json("sys", "q", images=["iVBORxx"])
assert isinstance(asked[-1]["messages"][-1]["content"], str)
# а там, где без картинки вопрос бессмыслен, текстовую модель не спрашиваем
n = len(asked)
try:
    ai.ask_json("sys", "q", images=["iVBORxx"], model=ai.OLLAMA_VISION_MODEL)
    raise AssertionError("должно было упасть")
except RuntimeError:
    pass
assert len(asked) == n

# несколько моделей: занятая уступает следующей и минуту отдыхает; для качества порядок обратный
ai.LLM_MODEL = "fast, spare,strong"
busy.add("fast")
n = len(asked)
assert ai.hook_title("про дом") == ai.hook_title("про дом") == "Дом в горах"
assert [a["model"] for a in asked[n:]] == ["fast", "spare", "spare"]
ai.ask_json("sys", "q", best=True)
assert asked[-1]["model"] == "strong"
busy.update(("spare", "strong"))
for _ in range(2):  # заняты все: ошибка, а в следующий раз пробуем только одну
    n = len(asked)
    try:
        ai.ask_json("sys", "q")
        raise AssertionError("должно было упасть")
    except RuntimeError as e:
        assert "503" in str(e)
assert [a["model"] for a in asked[n:]] == ["fast"]
busy.clear()
ai._resting.clear()
ai.LLM_MODEL = "text-model"

# модель со зрением получает картинку как data URL
ai.LLM_VISION_MODEL = "vision-model"
assert ai.available(vision=True)
ai.ask_json("sys", "q", images=["iVBORxx"], model=ai.OLLAMA_VISION_MODEL)
parts = asked[-1]["messages"][-1]["content"]
assert asked[-1]["model"] == "vision-model" and parts[1]["image_url"]["url"] == "data:image/png;base64,iVBORxx"

# Claude упал (например, кончились деньги) — отвечает облачный ИИ
ai.ANTHROPIC_API_KEY, ai._key_bad_until = "sk-test", 0.0
claude_calls = []
ai._ask_claude = lambda *a: claude_calls.append(1) or (_ for _ in ()).throw(RuntimeError("credit balance is too low"))
assert ai.hook_title("про дом") == "Дом в горах" and claude_calls == [1]

# неверный ключ облака: проверка при запуске это видит, ошибка не прячется
ai.ANTHROPIC_API_KEY = ""
assert ai.llm_error() is None
ai.LLM_API_KEY = "bad"
assert ai.llm_error() == "HTTP 401"
try:
    ai.hook_title("про дом")
    raise AssertionError("должно было упасть")
except RuntimeError as e:
    assert "401" in str(e)

# ничего не настроено — честно «ИИ нет»
ai.LLM_API_KEY = ""
assert not ai.available()
server.shutdown()
print("ok: цепочка ИИ, облачный OpenAI-совместимый API, картинки, запасной ИИ вместо Claude, проверка ключа")
