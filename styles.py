"""Шрифты и цвета субтитров. Шрифты лежат в папке fonts/ (свободная лицензия OFL, есть казахские буквы)."""

# (название на кнопке, имя шрифта внутри файла, файл)
FONTS = [
    ("Montserrat", "MB Montserrat", "Montserrat.ttf"),
    ("Montserrat Medium", "MB Montserrat Medium", "MontserratMedium.ttf"),
    ("Montserrat Light", "MB Montserrat Light", "MontserratLight.ttf"),
    ("Montserrat Black", "MB Montserrat Black", "MontserratBlack.ttf"),
    ("Inter Tight", "MB Inter Tight", "InterTight.ttf"),
    ("Inter Tight Light", "MB Inter Tight Light", "InterTightLight.ttf"),
    ("Inter Tight Black", "MB Inter Tight Black", "InterTightBlack.ttf"),
    ("Onest", "MB Onest", "Onest.ttf"),
    ("Golos", "MB Golos", "Golos.ttf"),
    ("Geologica", "MB Geologica", "Geologica.ttf"),
    ("Oswald", "MB Oswald", "Oswald.ttf"),
    ("Roboto Condensed Black", "MB Roboto Condensed Black", "RobotoCondensedBlack.ttf"),
    ("Tektur", "MB Tektur", "Tektur.ttf"),
    ("Lora Italic", "MB Lora Italic", "LoraItalic.ttf"),
    ("Cormorant Italic", "MB Cormorant Italic", "CormorantItalic.ttf"),
    ("Caveat", "MB Caveat", "Caveat.ttf"),
]
BOLD = {"MB Montserrat", "MB Golos", "MB Oswald", "MB Caveat"}  # файлы с жирностью Bold; остальным синтетический bold портит буквы

# (название, ключ, цвет #RRGGBB)
COLORS = [
    ("Белый", "white", "#FFFFFF"),
    ("Жёлтый", "yellow", "#FFE000"),
    ("Золотой", "gold", "#FFC23D"),
    ("Оранжевый", "orange", "#FF8A00"),
    ("Красный", "red", "#FF3B30"),
    ("Малиновый", "crimson", "#E0115F"),
    ("Розовый", "pink", "#FF5FB0"),
    ("Сиреневый", "lilac", "#C9A0FF"),
    ("Фиолетовый", "purple", "#9B4DFF"),
    ("Синий", "blue", "#2F6BFF"),
    ("Голубой", "cyan", "#33C9FF"),
    ("Бирюзовый", "turquoise", "#00E5C0"),
    ("Зелёный", "green", "#34D058"),
    ("Лайм", "lime", "#B6FF00"),
    ("Бежевый", "beige", "#F2E3C6"),
    ("Чёрный", "black", "#111111"),
]

COLOR_HEX = {key: hex_color for _, key, hex_color in COLORS}
FONT_NAMES = {title: name for title, name, _ in FONTS}


def to_hex(value: str) -> str:
    """Ключ цвета («yellow») или свой цвет («#ff8800», «ff8800») → «#RRGGBB»."""
    if value in COLOR_HEX:
        return COLOR_HEX[value]
    v = value.strip().lstrip("#")
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    if len(v) < 6:
        raise ValueError(f"не цвет: {value}")
    int(v, 16)  # ошибка, если это не цвет
    return "#" + v.upper()[:6]


def to_ass(value: str) -> str:
    """#RRGGBB → формат цвета субтитров ASS: &H00BBGGRR"""
    h = to_hex(value)
    return f"&H00{h[5:7]}{h[3:5]}{h[1:3]}"


def is_dark(value: str) -> bool:
    h = to_hex(value)
    return sum(int(h[i:i + 2], 16) for i in (1, 3, 5)) < 200
