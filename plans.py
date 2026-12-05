# Тарифы. Цены в Telegram Stars (⭐). Меняй здесь, остальной код подстроится.

FREE_VIDEOS = 1       # бесплатных видео на человека (один раз, не в день)
FREE_MAX_SEC = 60     # максимальная длина бесплатного видео

PRO_DAILY = 30        # видео в день на Pro
PRO_MAX_SEC = 300     # 5 минут

PRODUCTS = {
    "one": {
        "title": "1 видео",
        "description": "Одно видео до 5 минут со всеми функциями",
        "stars": 25,
        "credits": 1,
    },
    "week": {
        "title": "Pro на 7 дней",
        "description": f"До {PRO_DAILY} видео в день, ролики до 5 минут",
        "stars": 150,
        "days": 7,
    },
    "month": {
        "title": "Pro на 30 дней",
        "description": f"До {PRO_DAILY} видео в день, ролики до 5 минут",
        "stars": 450,
        "days": 30,
    },
}
