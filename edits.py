"""Разбор правок, которые клиент пишет текстом после готового ролика.

Без платного ИИ: ищем ключевые слова. Например:
  «субтитры больше и жёлтые», «убери музыку», «обрежь первые 3 сек»,
  «замени привет на сәлем», «сделай квадрат», «музыку тише».
"""

import random
import re

import editor
import styles
import subs
import titles
from editor import EditOptions

SIZES = list(subs.SUB_SIZES)  # S, M, L, XL
VOLUMES = ["low", "mid", "high"]

SUB_WORDS = r"(субтитр|текст|шрифт|букв|надпис)"
COLOR_WORDS = [("бел", "white"), ("ж[её]лт", "yellow"), ("золот", "gold"), ("оранж", "orange"), ("красн", "red"),
               ("малин", "crimson"), ("розов", "pink"), ("сирен", "lilac"), ("фиолет", "purple"), ("син", "blue"),
               ("голуб", "cyan"), ("бирюз", "turquoise"), ("зел[её]н", "green"), ("лайм", "lime"), ("салат", "lime"),
               ("беж", "beige"), ("ч[её]рн", "black")]
REMOVE = r"(убери|убрать|без|удали|выключи|отключи|не нужн)"
NUM = r"(\d+(?:[.,]\d+)?)"

HELP = (
    "Напиши, что поменять, обычными словами. Например:\n"
    "• субтитры больше, жёлтые, сверху\n"
    "• замени привет на сәлем\n"
    "• другую музыку / убери вжухи\n"
    "• обрежь первые 3 сек\n"
    "• найди фото горы Алматы\n"
    "• заголовок: 3 ошибки новичков\n"
    "• другой стиль заголовка / финал: маркер\n\n"
    "Можно несколько правок сразу, каждую с новой строки."
)


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def _step(values: list, current, delta: int):
    i = values.index(current) if current in values else 0
    return values[max(0, min(len(values) - 1, i + delta))]


QUOTED = r"[«\"'“](.+?)[»\"'”]"
WORD_FIX = [re.compile(p, re.IGNORECASE) for p in (  # сначала в кавычках: там слово может быть любым
    rf"(?:замени|исправь|поправь|поменяй|измени)\s+(?:слово\s+)?{QUOTED}\s+на\s+[«\"'“]?(.+?)[»\"'”]?\s*[.!]?$",
    r"(?:замени|исправь|поправь|поменяй|измени)\s+(?:слово\s+)?(.+?)\s+на\s+[«\"'“]?(.+?)[»\"'”]?\s*[.!]?$",
    r"вместо\s+(?:слова\s+)?[«\"'“]?(.+?)[»\"'”]?\s+(?:напиши|поставь|пиши|надо|должно быть)\s+[«\"'“]?(.+?)[»\"'”]?\s*[.!]?$",
    r"^(?:там\s+)?не\s+[«\"'“]?(.+?)[»\"'”]?,\s*а\s+[«\"'“]?(.+?)[»\"'”]?\s*[.!]?$")]
# «поменяй музыку на весёлую», «измени цвет на красный» — это настройки, а не слова в субтитрах
NOT_A_WORD = re.compile(r"\b(музык|трек|цвет|шрифт|формат|стил|размер|заголов|слайд|концовк|фон\b|анимац|звук|вжух|субтитр|фото|картинк|длин|язык)",
                        re.IGNORECASE)


def word_fix(text: str) -> tuple[str, str] | None:
    """«замени X на Y», «вместо X напиши Y», «не X, а Y» → (X, Y)."""
    for i, pattern in enumerate(WORD_FIX):
        m = pattern.search(text.strip())
        if m and (i == 0 or not NOT_A_WORD.search(m.group(1))):
            return m.group(1).strip(), m.group(2).strip()
    return None


def _title_style(t: str, kind: dict, current: str) -> str | None:
    """Вариант заголовка или финала: по названию, по номеру или просто «другой стиль»."""
    _, colon, own = t.partition(":")
    if colon:  # «заголовок: маркер» — вариант, а «заголовок: маркер для доски» — уже свой текст
        return next((k for k, (title, _) in kind.items() if title.lower() == own.strip(" «»\"")), None)
    named = next((k for k, (title, _) in kind.items() if re.search(rf"\b{re.escape(title.lower())}", t)), None)
    m = re.search(r"(?:стил\w*|вариант\w*|оформлени\w*|номер)\s*(?:номер\s*|№\s*)?(\d+)", t)
    if named or (m and 1 <= int(m.group(1)) <= len(kind)):
        return named or list(kind)[int(m.group(1)) - 1]
    if re.search(r"(стил|вариант|оформлени|дизайн|анимац)", t):
        return random.choice([k for k in kind if k != current])
    return None


def apply_edits(text: str, o: EditOptions) -> list[str]:
    """Меняет настройки o по тексту. Возвращает список понятых правок (пустой, если ничего не понял)."""
    done = []
    for part in re.split(r"[\n;]+", text):
        t = part.lower().strip()
        if not t:
            continue

        # исправление слова в субтитрах и титрах
        fix = word_fix(part)
        if fix:
            o.replacements.append(fix)
            o.subtitles = True
            done.append(f"заменю «{fix[0]}» на «{fix[1]}»")
            continue

        # свой текст финального слайда и заголовка: «слайд: Звони сейчас», «заголовок: 3 ошибки новичков»
        head, tail = re.search(r"заголов", t), re.search(r"(финал|слайд|концовк)", t)
        if head or tail:
            kind, field = (titles.INTROS, "hook") if head else (titles.OUTROS, "cta")
            style = _title_style(t, kind, getattr(o, f"{field}_style")) if not re.search(REMOVE, t) else None
            if style:
                setattr(o, field, True)
                setattr(o, f"{field}_style", style)
                setattr(o, "intro_ref" if head else "cta_ref", "")
                done.append(f"{'заголовок' if head else 'финальный слайд'}: стиль «{kind[style][0]}»")
                continue
        m = re.search(r"(?:финальн\w*\s+)?(?:слайд\w*|финал\w*|в конце напиши)\s*[:—-]\s*(.+)$", part.strip(), re.IGNORECASE)
        if m:
            o.cta, o.cta_text = True, m.group(1).strip(" «»\"")[:150]
            done.append(f"финальный слайд: «{o.cta_text}»")
            continue
        m = re.search(r"заголов\w*\s*[:—-]\s*(.+)$", part.strip(), re.IGNORECASE)
        if m:
            o.hook, o.hook_text = True, m.group(1).strip(" «»\"")[:80]
            done.append(f"заголовок: «{o.hook_text}»")
            continue

        sub_ctx = re.search(SUB_WORDS, t)

        # --- новые фишки ---
        if re.search(r"(картинк\w* к слов|логотип|картинки сам|показывай картинк)", t):
            o.term_images = not re.search(REMOVE, t)
            done.append("картинки к словам" if o.term_images else "без картинок к словам")
            continue
        if re.search(r"(фото|картинк|перебивк)", t) and re.search(r"(весь экран|полный экран|на экран|во весь)", t):
            o.photo_style = "full"
            done.append("картинки на весь экран")
            continue
        if (re.search(r"(фото|картинк|перебивк)", t) and re.search(r"(пол экран|полэкран|половин|верхн)", t)
                or re.search(r"(пополам|раздели\w* экран)", t)):
            o.photo_style = "top"
            done.append("картинки в верхней половине")
            continue
        if re.search(r"(фото|картинк)", t) and re.search(r"карточк", t):
            o.photo_style = "card"
            done.append("картинки карточкой")
            continue
        if re.search(r"(дат[ыу]?\b|назван|карточк)", t) and not sub_ctx:
            o.facts = not re.search(REMOVE, t)
            done.append("даты и названия крупно" if o.facts else "без карточек с датами")
        if re.search(r"(слайд|концовк)", t):
            o.cta = not re.search(REMOVE, t)
            done.append("финальный слайд" if o.cta else "без финального слайда")
        if re.search(r"заголов", t):
            o.hook = not re.search(REMOVE, t)
            if re.search(r"(друг|нов|смени|поменяй)", t):
                o.hook_text = ""
            done.append("заголовок в начале" if o.hook else "без заголовка")
        if re.search(r"(паразит|э-э|экань|мычан)", t):
            o.remove_fillers = not re.search(r"(верни|не убирай|оставь)", t)
            done.append("убираю слова-паразиты" if o.remove_fillers else "слова-паразиты оставляю")
        if re.search(r"(шум|чище звук|звук чище|чистый звук|эхо)", t):
            o.audio_clean = not re.search(r"(верни|не трогай|оставь)", t)
            done.append("чищу звук" if o.audio_clean else "звук без обработки")
        if re.search(r"ключев\w* слов", t):
            o.sub_keywords = not re.search(REMOVE, t)
            done.append("ключевые слова цветом" if o.sub_keywords else "без выделения слов")
        if re.search(r"(подсвет|выдел)", t):
            for pattern, color in COLOR_WORDS:
                if re.search(pattern, t):
                    o.sub_hl_color = color
                    done.append(f"цвет подсветки: {color}")
                    break
        anim = ("none" if re.search(r"без анимац", t) else "fill" if re.search(r"(караоке|заливк|закраш)", t)
                else "editorial" if re.search(r"(журнал|с засечк|акцент|главн\w* слов\w* крупн)", t)
                else "slam" if re.search(r"(ударн|огромн\w* слов)", t)
                else "pop" if re.search(r"(хайп|выпрыг|прыга)", t)
                else "rise" if re.search(r"(печата|по одному появл|слово за слов|выезжа|снизу вверх)", t)
                else "weight" if re.search(r"(жирне|тонк\w* и жирн)", t)
                else "clean" if re.search(r"(подсвечива|по голосу)", t)
                else "blur" if sub_ctx and re.search(r"(плавн|мягк|размыт)", t) else None)
        if anim:
            o.sub_anim, o.subtitles = anim, True
            done.append(f"анимация субтитров: {subs.ANIMATION_NAMES[anim].lstrip('✨🔥🎤💥✒️🅱️⬆️🌫 ').lower()}")

        # --- субтитры ---
        if re.search(r"субтитр", t) and re.search(REMOVE, t):
            o.subtitles = False
            done.append("убираю субтитры")
        elif re.search(r"(добавь|сделай|нужны|включи|верни).*субтитр", t):
            o.subtitles = True
            done.append("добавляю субтитры")
        if sub_ctx or re.search(r"перев[её]д|перевод", t):  # «субтитры на английском», «переведи на казахский»
            asked = re.search(r"перев[её]д|перевод", t)  # без этого слова «на казахском» — язык речи (ниже), а не перевод
            lang = ("en" if re.search(r"англ|english", t) else "kk" if asked and re.search(r"казах|қазақ", t)
                    else "ru" if asked and re.search(r"русск", t) else None)
            if re.search(r"(без перевод|не переводи|оригинальн\w* язык)", t):
                o.sub_lang = ""
                done.append("субтитры без перевода")
            elif lang:
                o.sub_lang, o.subtitles = lang, True
                done.append(f"субтитры на языке: {lang}")
        if sub_ctx:
            if re.search(r"(больше|крупн|увелич)", t):
                o.sub_size = _step(SIZES, o.sub_size, +1)
                o.subtitles = True
                done.append("субтитры крупнее")
            elif re.search(r"(меньше|мельче|уменьш)", t):
                o.sub_size = _step(SIZES, o.sub_size, -1)
                o.subtitles = True
                done.append("субтитры мельче")
            hex_color = re.search(r"#?\b([0-9a-f]{6})\b", t)
            if hex_color:
                o.sub_color = "#" + hex_color.group(1).upper()
                done.append(f"цвет субтитров: {o.sub_color}")
            else:
                for pattern, color in COLOR_WORDS:
                    if re.search(pattern, t) and not re.search(r"ч[её]рно-бел", t):
                        o.sub_color = color
                        o.subtitles = True
                        done.append(f"цвет субтитров: {color}")
                        break
            m = re.search(r"шрифт\w*\s+(?:номер\s+)?(\d+)", t)
            if m and 1 <= int(m.group(1)) <= len(styles.FONTS):
                o.sub_font = styles.FONTS[int(m.group(1)) - 1][0]
                done.append(f"шрифт: {o.sub_font}")
            else:
                for title, _, _ in sorted(styles.FONTS, key=lambda f: -len(f[0])):  # «Inter Tight Black» раньше «Inter Tight»
                    if title.lower() in t:
                        o.sub_font = title
                        done.append(f"шрифт: {title}")
                        break
            if re.search(r"(вверх|сверху|наверх)", t):
                o.sub_pos = "top"
                done.append("субтитры сверху")
            elif re.search(r"(центр|середин)", t):
                o.sub_pos = "center"
                done.append("субтитры по центру")
            elif re.search(r"(вниз|снизу)", t):
                o.sub_pos = "bottom"
                done.append("субтитры снизу")
            if re.search(r"(капс|заглавн|большими букв)", t):
                o.sub_style = "caps"
                done.append("субтитры капсом")
            elif re.search(r"обводк", t):
                o.sub_style = "outline"
                done.append("субтитры с обводкой")
        if re.search(r"по (одному|1) слов", t):
            o.sub_words = 1
            done.append("по одному слову")
        elif re.search(r"по (2|3|два|три|2-3)", t):
            o.sub_words = 3
            done.append("по 2–3 слова")
        elif re.search(r"(цел.. фраз|предложени)", t):
            o.sub_words = 4  # больше 4 слов в строке не ставим: читается плохо
            done.append("по 4 слова")
        if re.search(r"перев[её]д|перевод", t):
            pass  # «переведи на казахский» — про субтитры, язык речи не трогаем
        elif re.search(r"(казах|қазақ)", t):
            o.language = "kk"
            done.append("язык речи: казахский")
        elif re.search(r"(на русском|русский язык|по-русски)", t):
            o.language = "ru"
            done.append("язык речи: русский")

        # --- музыка ---
        if re.search(r"музык", t):
            if re.search(REMOVE, t):
                o.music = False
                done.append("убираю музыку")
            elif re.search(r"(тише|потише)", t):
                o.music_volume = _step(VOLUMES, o.music_volume, -1)
                done.append("музыка тише")
            elif re.search(r"(громче|погромче)", t):
                o.music_volume = _step(VOLUMES, o.music_volume, +1)
                done.append("музыка громче")
            elif re.search(r"(друг|смени|поменяй|замени)", t):
                tracks = [p.name for p in editor.music_tracks()]
                if tracks:
                    i = tracks.index(o.music_track) if o.music_track in tracks else -1
                    o.music_track = tracks[(i + 1) % len(tracks)]
                    o.music = True
                    done.append(f"музыка: {o.music_track.rsplit('.', 1)[0]}")
            else:
                m = re.search(r"(\d+)", t)
                tracks = editor.music_tracks()
                if m and 1 <= int(m.group(1)) <= len(tracks):
                    o.music_track = tracks[int(m.group(1)) - 1].name
                    o.music = True
                    done.append(f"музыка: {tracks[int(m.group(1)) - 1].stem}")
                elif re.search(r"(добавь|включи|нужна|верни)", t):
                    o.music = True
                    done.append("добавляю музыку")

        # --- звуковые эффекты ---
        if re.search(r"(вжух|звуков\w* эффект|звуки)", t):
            if re.search(REMOVE, t):
                o.sfx = False
                done.append("убираю звуковые эффекты")
            elif re.search(r"(тише|потише)", t):
                o.sfx, o.sfx_volume = True, _step(VOLUMES, o.sfx_volume, -1)
                done.append("вжухи тише")
            elif re.search(r"(громче|погромче)", t):
                o.sfx, o.sfx_volume = True, _step(VOLUMES, o.sfx_volume, +1)
                done.append("вжухи громче")
            else:
                o.sfx = True
                done.append("добавляю вжухи")

        # --- обрезка ---
        m = re.search(r"перв\w*\s+" + NUM, t) or re.search(r"начал\w*\s+(?:на\s+)?" + NUM, t)
        if m:
            o.trim_start = _num(m.group(1))
            done.append(f"обрезаю первые {m.group(1)} сек")
        m = re.search(r"последн\w*\s+" + NUM, t) or re.search(r"конец\s+(?:на\s+)?" + NUM, t)
        if m:
            o.trim_end = _num(m.group(1))
            done.append(f"обрезаю последние {m.group(1)} сек")
        m = re.search(r"(?:сделай|до|короче до|длин\w*)\s+" + NUM + r"\s*(?:сек|с\b)", t)
        if m and not re.search(r"(перв|последн)", t):
            o.max_len = int(_num(m.group(1)))
            done.append(f"длина до {o.max_len} сек")
        if re.search(r"(не обрезай|полную длин|верни длин)", t):
            o.trim_start = o.trim_end = 0
            o.max_len = 0
            done.append("без обрезки")

        # --- формат ---
        if re.search(r"(9:16|вертикал)", t):
            o.aspect = "9:16"
            done.append("формат 9:16")
        elif re.search(r"(1:1|квадрат)", t):
            o.aspect = "1:1"
            done.append("формат 1:1")
        elif re.search(r"4:5", t):
            o.aspect = "4:5"
            done.append("формат 4:5")
        elif re.search(r"(оригинал|горизонт|16:9)", t):
            o.aspect = "orig"
            done.append("исходный формат")
        if re.search(r"(по человеку|по центру человек|кадрир|без размыт\w* фон|без полос|на весь кадр)", t):
            o.reframe = True
            o.aspect = "9:16" if o.aspect == "orig" else o.aspect
            done.append("кадр по человеку")
        elif re.search(r"(видео целиком|с размыт\w* фон|не кадрир)", t):
            o.reframe = False
            done.append("видео целиком на размытом фоне")

        # --- цвет картинки ---
        if re.search(r"(цвет|ярк|тепл|тёпл|холодн|ч/б|ч[её]рно-бел|кино)", t) and not sub_ctx:
            if re.search(r"(без цвет|убери цвет|верни цвет|обычн\w* цвет)", t):
                o.color = False
                done.append("без цветокоррекции")
            else:
                preset = ("warm" if re.search(r"т[её]пл", t) else "cold" if re.search(r"холодн", t)
                          else "bw" if re.search(r"(ч/б|ч[её]рно-бел)", t) else "cinema" if re.search(r"кино", t)
                          else "bright")
                o.color, o.color_preset = True, preset
                done.append(f"цвет: {preset}")

        # --- фото ---
        if re.search(r"фото|картинк", t):
            if re.search(REMOVE, t):
                o.photos = False
                done.append("убираю фото")
            elif re.search(r"(вперемешку|по-разному|разн)", t):
                o.photo_mode, o.photos = "mix", bool(o.photo_files)
                done.append("фото вперемешку")
            elif re.search(r"(фон|сзади|за мной|за человек)", t):
                o.photo_mode, o.photos = "background", bool(o.photo_files)
                done.append("фото фоном")
            elif re.search(r"(поверх|сверху|всплыва)", t):
                o.photo_mode, o.photos = "overlay", bool(o.photo_files)
                done.append("фото поверх видео")

        # --- паузы и переходы ---
        if re.search(r"пауз", t):
            if re.search(r"(верни|не убирай|оставь)", t):
                o.cut_silence = False
                done.append("паузы оставляю")
            else:
                o.cut_silence = True
                done.append("убираю паузы")
        if re.search(r"(переход|плавн|затухан)", t) and not anim:
            o.fades = not re.search(REMOVE, t)
            done.append("плавные переходы" if o.fades else "без переходов")

    return done
