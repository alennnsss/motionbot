"""Шрифты и цвета субтитров. Шрифты лежат в папке fonts/ (свободная лицензия OFL, есть казахские буквы)."""

# (название на кнопке, имя шрифта внутри файла, файл)
FONTS = [
    ("Montserrat", "MB Montserrat", "Montserrat.ttf"),
    ("Montserrat Medium", "MB Montserrat Medium", "MontserratMedium.ttf"),
    ("Montserrat Light", "MB Montserrat Light", "MontserratLight.ttf"),
    ("Roboto", "MB Roboto", "Roboto.ttf"),
    ("Open Sans", "MB Open Sans", "OpenSans.ttf"),
    ("Rubik", "MB Rubik", "Rubik.ttf"),
    ("Oswald", "MB Oswald", "Oswald.ttf"),
    ("Golos", "MB Golos", "Golos.ttf"),
    ("Exo 2", "MB Exo 2", "Exo2.ttf"),
    ("Comfortaa", "MB Comfortaa", "Comfortaa.ttf"),
    ("Playfair", "MB Playfair", "Playfair.ttf"),
    ("Caveat", "MB Caveat", "Caveat.ttf"),
    ("Lobster", "MB Lobster", "Lobster.ttf"),
    ("Pacifico", "MB Pacifico", "Pacifico.ttf"),
    ("Montserrat Black", "MB Montserrat Black", "MontserratBlack.ttf"),
    ("Playfair Italic", "MB Playfair Italic", "PlayfairItalic.ttf"),
]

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
