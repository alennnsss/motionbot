"""Собирает записи для обучения в один список: training/data/metadata.csv (аудио, текст, язык, train/test).

Запускать для каждой скачанной папки отдельно, записи добавляются, повторы пропускаются:
  python prepare.py "C:\\data\\cv-kk" --lang kk                 папка Common Voice (train.tsv, test.tsv, clips)
  python prepare.py "C:\\data\\ksc2" --lang kk --limit 20000    любая папка, где у каждого аудио есть .txt с тем же именем
  python prepare.py "C:\\data\\my-words" --lang ru              свои записи
"""

import argparse
import csv
import random
import sys
from collections import Counter
from pathlib import Path

OUT = Path(__file__).resolve().parent / "data" / "metadata.csv"
FIELDS = ["audio", "text", "lang", "split"]
AUDIO = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".opus", ".webm", ".mp4", ".aiff", ".aif"}
MAX_TEST = 300  # для честной проверки хватает, и проверка идёт минуты, а не час


def common_voice(root: Path, limit: int):
    for split, name in (("train", "train.tsv"), ("test", "test.tsv")):
        with open(root / name, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE))
        random.Random(0).shuffle(rows)
        rows = rows[:MAX_TEST] if split == "test" else rows[:limit or None]
        for r in rows:
            yield root / "clips" / r["path"], r["sentence"], split


def folder(root: Path, limit: int):
    texts = {p.stem: p for p in root.rglob("*.txt")}
    pairs = sorted((a, texts[a.stem]) for a in root.rglob("*") if a.suffix.lower() in AUDIO and a.stem in texts)
    random.Random(0).shuffle(pairs)
    n_test = min(MAX_TEST, len(pairs) // 20 or (1 if len(pairs) > 1 else 0))  # 5% на проверку
    for i, (audio, txt) in enumerate(pairs[:n_test + (limit or len(pairs))]):
        yield audio, txt.read_text(encoding="utf-8", errors="replace"), "test" if i < n_test else "train"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--lang", required=True, help="язык речи: kk, ru, en ...")
    ap.add_argument("--limit", type=int, default=0, help="взять не больше стольких записей для обучения (0 = все)")
    args = ap.parse_args()
    root = args.folder.resolve()
    if not root.is_dir():
        sys.exit(f"Нет такой папки: {root}")

    source = common_voice if (root / "train.tsv").exists() else folder
    old = []
    if OUT.exists():
        with open(OUT, encoding="utf-8", newline="") as f:
            old = list(csv.DictReader(f))
    seen = {r["audio"] for r in old}
    new = []
    for audio, text, split in source(root, args.limit):
        text = " ".join(text.split())
        if text and str(audio) not in seen and audio.exists():
            new.append({"audio": str(audio), "text": text, "lang": args.lang, "split": split})
            seen.add(str(audio))
    if not new:
        sys.exit("Не нашёл ни одной новой записи. Нужна папка Common Voice (train.tsv + clips) "
                 "или папка, где рядом с каждым аудио лежит .txt с тем же именем.")

    OUT.parent.mkdir(exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(old + new)
    print(f"Добавлено {len(new)} записей. Всего в {OUT}:")
    for (lang, split), n in sorted(Counter((r["lang"], r["split"]) for r in old + new).items()):
        print(f"  {lang} {split}: {n}")


if __name__ == "__main__":
    main()
