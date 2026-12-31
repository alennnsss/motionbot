"""Шаблоны дизайна: весь вид ролика одной кнопкой — субтитры, заголовок, финальный слайд, цвет картинки, вид перебивок.

Что именно монтировать (паузы, музыка, перебивки), шаблон не решает: это выбирает клиент или ИИ.
Свои шаблоны клиента лежат в базе (db.user_templates) в том же виде.
"""

import ai
import subs

# настройки, из которых состоит дизайн: их меняет шаблон и сохраняет «Мой шаблон»
FIELDS = ("subtitles", "sub_font", "sub_color", "sub_hl_color", "sub_size", "sub_style", "sub_anim", "sub_words", "sub_pos",
          "sub_keywords", "hook", "hook_style", "cta", "cta_style", "cta_bg", "color", "color_preset", "photo_style")


def _look(preset: str, hook: str, cta: str, color: str, bg: str = "black", photo: str = "card", **extra) -> dict:
    return {**subs.PRESETS[preset][1], "subtitles": True, "sub_keywords": True, "hook": True, "hook_style": hook,
            "cta": True, "cta_style": cta, "cta_bg": bg, "color": True, "color_preset": color, "photo_style": photo, **extra}


# ключ: (название, для чего, настройки). Новый шаблон — строка здесь, потом tools/make_previews.py
TEMPLATES = {
    "expert": ("Эксперт", "Советы и разборы", _look("clean", "cover", "card", "bright")),
    "hype": ("Хайп", "Громкие заявления, мотивация", _look("pop", "big_type", "follow", "bright", photo="top")),
    "sale": ("Продажи", "Товары, акции, услуги", _look("fill", "notify", "marquee", "bright", "blue")),
    "story": ("История", "Случаи из жизни, кейсы", _look("rise", "chat", "comment", "warm")),
    "cinema": ("Кино", "Влоги, путешествия", _look("blur", "letters", "letters", "cinema", photo="full")),
    "magazine": ("Журнал", "Мода, красота, интерьер", _look("editorial", "marker", "shrink", "warm")),
    "minimal": ("Минимал", "Спокойный деловой ролик", _look("weight", "search", "circle", "cold", "white")),
    "poster": ("Плакат", "Короткие тезисы, реклама", _look("slam", "curtain", "curtain", "bw", "yellow", "full")),
}


def apply(options, title: str, settings: dict):
    """Ставит вид ролика. locked — эти настройки «ИИ смонтирует всё сам» уже не меняет (editor.auto_setup)."""
    good = {k: v for k, v in settings.items() if k in FIELDS and ai._valid(k, v, getattr(options, k)) is not None}
    for k, v in good.items():  # шрифт или анимацию из старого шаблона могли убрать: такие пропускаем
        setattr(options, k, v)
    options.intro_ref = options.cta_ref = ""  # выбрали готовый вид — прошлые картинки-примеры не нужны
    options.template, options.locked = title, list(good)
