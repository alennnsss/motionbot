"""Шаблоны дизайна: весь вид ролика одной кнопкой — субтитры, заголовок, финальный слайд, цвет картинки, вид перебивок.

Что именно монтировать (паузы, музыка, перебивки), шаблон не решает: это выбирает клиент или ИИ.
Свои шаблоны клиента лежат в базе (db.user_templates) в том же виде.
"""

import ai
import subs

# настройки, из которых состоит дизайн: их меняет шаблон и сохраняет «Мой шаблон»
FIELDS = ("subtitles", "sub_font", "sub_color", "sub_hl_color", "sub_size", "sub_style", "sub_anim", "sub_words", "sub_pos",
          "sub_keywords", "sub_emotions", "punch", "hook", "hook_style", "cta", "cta_style", "cta_bg", "color", "color_preset",
          "photo_style")


def _look(preset: str, hook: str, cta: str, color: str, photo: str, accent: str = "", bg: str = "black", **extra) -> dict:
    """Спокойная основа: один акцентный цвет, без прыгающих эмоций. Разноцветные слова в каждой строке выдают автомонтаж."""
    look = {**subs.PRESETS[preset][1], "subtitles": True, "sub_keywords": True, "sub_emotions": False, "punch": True, "hook": True,
            "hook_style": hook, "cta": True, "cta_style": cta, "cta_bg": bg, "color": True, "color_preset": color, "photo_style": photo}
    return {**look, **({"sub_hl_color": accent} if accent else {}), **extra}


# ключ: (название, для чего, настройки). Новый шаблон — строка здесь, потом tools/make_previews.py
TEMPLATES = {
    "expert": ("Эксперт", "Советы и разборы: экран пополам, человек снизу", _look("clean", "behind", "card", "bright", "top")),
    "hype": ("Хайп", "Громкие заявления, быстрый темп", _look("pop", "big_type", "follow", "bright", "full", sub_emotions=True)),
    "sale": ("Продажи", "Товары, акции, услуги", _look("clean", "photo_split", "split", "bright", "top", "orange", sub_font="Montserrat")),
    "story": ("История", "Случаи из жизни, кейсы", _look("rise", "photo_print", "freeze", "warm", "full")),
    "cinema": ("Кино", "Атмосферный ролик, плавные субтитры", _look("blur", "letters", "letters", "cinema", "full", punch=False)),
    "magazine": ("Журнал", "Мода, красота, интерьер", _look("editorial", "cover", "shrink", "warm", "card", punch=False)),
    "minimal": ("Минимал", "Белые субтитры и ничего лишнего",
                _look("clean", "behind", "big_type", "bright", "top", "white", "white", sub_keywords=False)),
    "poster": ("Плакат", "Короткие тезисы, реклама", _look("slam", "curtain", "curtain", "bright", "full", bg="yellow")),
    "podcast": ("Подкаст", "Интервью и длинные мысли, слова по центру",
                _look("fill", "photo_split", "freeze", "cinema", "top", "gold", sub_pos="center")),
    "talk": ("Разговор", "Как видеозвонок другу: почти без эффектов",
             _look("clean", "marker", "freeze", "bright", "card", "white", punch=False, sub_keywords=False)),
    "lesson": ("Обучение", "Уроки и инструкции по шагам", _look("fill", "marker", "comment", "bright", "top", "lime")),
    "news": ("Новости", "Разбор событий, факты, цифры", _look("weight", "photo_full", "photo", "cold", "top", "cyan")),
    "estate": ("Недвижимость", "Дома, ремонт, стройка: много картинки",
               _look("clean", "photo_full", "photo", "warm", "full", "beige", sub_font="Geologica")),
    "travel": ("Путешествия", "Места, влоги, события", _look("rise", "photo_reel", "grid", "bright", "full", "white", sub_font="Onest")),
    "food": ("Еда", "Кафе, рецепты, доставка", _look("editorial", "iris", "photo", "warm", "full", "gold")),
    "drive": ("Мотивация", "Чёрно-белый кадр и крупные слова", _look("slam", "big_type", "big_type", "bw", "full", "white", sub_size="L")),
}


def apply(options, title: str, settings: dict):
    """Ставит вид ролика. locked — эти настройки «ИИ смонтирует всё сам» уже не меняет (editor.auto_setup)."""
    good = {k: v for k, v in settings.items() if k in FIELDS and ai._valid(k, v, getattr(options, k)) is not None}
    for k, v in good.items():  # шрифт или анимацию из старого шаблона могли убрать: такие пропускаем
        setattr(options, k, v)
    options.intro_ref = options.cta_ref = ""  # выбрали готовый вид — прошлые картинки-примеры не нужны
    options.template, options.locked = title, list(good)
