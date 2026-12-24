"""Дообучение Whisper (распознавание речи бота) на своих данных.

Делает всё по порядку: проверяет качество ДО, обучает, проверяет ПОСЛЕ, собирает модель для бота
(папка out/model-ct2) и пишет итог в out/report.txt.

  python train.py --max-steps 20     пробный прогон на 5 минут: всё ли работает (пишет в out-try)
  python train.py                    настоящее обучение (часы). Прервали — запустите снова, продолжит.
"""

import argparse
import csv
import json
import random
import re
import shutil
import subprocess
from functools import partial
import sys
from pathlib import Path

import numpy as np
import torch

HERE = Path(__file__).resolve().parent
SR = 16000


def load_audio(path: str) -> np.ndarray:
    """Звук через ffmpeg (16 кГц, моно), как в самом боте."""
    out = subprocess.run(["ffmpeg", "-nostdin", "-i", path, "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                         capture_output=True)
    if out.returncode:
        raise RuntimeError(f"ffmpeg не открыл {path}")
    return np.frombuffer(out.stdout, np.int16).astype(np.float32) / 32768.0


def norm(text: str) -> str:
    """Для подсчёта ошибок: регистр, ё/е и знаки препинания ошибками не считаем."""
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower().replace("ё", "е")).split())


class Speech(torch.utils.data.Dataset):
    def __init__(self, rows, processor):
        self.rows, self.processor = rows, processor

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, i):
        for _ in range(20):  # битый или слишком длинный файл заменяем случайным, а не роняем обучение
            r = self.rows[i]
            try:
                audio = load_audio(r["audio"])
            except RuntimeError as e:
                print(f"пропускаю: {e}")
                audio = None
            tok = self.processor.tokenizer
            tok.set_prefix_tokens(language=r["lang"], task="transcribe")
            labels = tok(r["text"]).input_ids
            if audio is not None and len(audio) <= 30 * SR and len(labels) <= 440:  # Whisper слышит максимум 30 сек
                feats = self.processor.feature_extractor(audio, sampling_rate=SR).input_features[0]
                return {"input_features": feats, "labels": labels}
            i = random.randrange(len(self.rows))
        raise RuntimeError("20 файлов подряд не открылись: проверьте папку с данными")


def collate(batch, start_id):
    feats = torch.tensor(np.stack([b["input_features"] for b in batch]))
    labels = torch.full((len(batch), max(len(b["labels"]) for b in batch)), -100)
    for i, b in enumerate(batch):
        labels[i, :len(b["labels"])] = torch.tensor(b["labels"])
    if (labels[:, 0] == start_id).all():  # начальный токен модель добавляет сама
        labels = labels[:, 1:]
    return {"input_features": feats, "labels": labels}


def evaluate(model, processor, rows, device, bs=8) -> tuple[dict, list]:
    """Доля ошибочных слов (WER) по каждому языку на проверочных записях, которых модель не видела."""
    import jiwer

    model.eval()
    scores, examples = {}, []
    amp = torch.autocast("cuda", torch.bfloat16) if device == "cuda" else torch.autocast("cpu", enabled=False)
    for lang in sorted({r["lang"] for r in rows}):
        part = [r for r in rows if r["lang"] == lang and norm(r["text"])]
        refs, hyps = [], []
        for i in range(0, len(part), bs):
            chunk = []
            for r in part[i:i + bs]:
                try:
                    a = load_audio(r["audio"])
                except RuntimeError:
                    continue
                if len(a) <= 30 * SR:
                    chunk.append((r, a))
            if not chunk:
                continue
            feats = processor.feature_extractor([a for _, a in chunk], sampling_rate=SR,
                                                return_tensors="pt").input_features.to(model.device)
            with torch.no_grad(), amp:
                ids = model.generate(input_features=feats, language=lang, task="transcribe", max_new_tokens=220)
            hyps += processor.batch_decode(ids, skip_special_tokens=True)
            refs += [r["text"] for r, _ in chunk]
        scores[lang] = round(100 * jiwer.wer([norm(x) for x in refs], [norm(x) for x in hyps]), 1)
        examples += [(lang, ref, hyp) for ref, hyp in list(zip(refs, hyps))[:10]]
        print(f"  {lang}: {scores[lang]}% ошибочных слов ({len(refs)} записей)")
    return scores, examples


def main():
    from peft import LoraConfig, get_peft_model
    from transformers import (Seq2SeqTrainer, Seq2SeqTrainingArguments, WhisperForConditionalGeneration,
                              WhisperProcessor)

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="openai/whisper-large-v3-turbo", help="та же модель, что сейчас в боте")
    ap.add_argument("--epochs", type=float, default=2, help="сколько раз пройти по всем данным")
    ap.add_argument("--batch", type=int, default=8, help="уменьшите до 4, если ошибка «CUDA out of memory»")
    ap.add_argument("--lr", type=float, default=5e-4)
    ap.add_argument("--max-steps", type=int, default=0, help="пробный прогон: столько шагов и всё")
    args = ap.parse_args()
    out = HERE / ("out-try" if args.max_steps else "out")

    device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cuda":
        cap = torch.cuda.get_device_capability()
        if f"sm_{cap[0]}{cap[1]}" not in torch.cuda.get_arch_list():
            sys.exit("Эта сборка PyTorch не умеет работать с вашей видеокартой. Поставьте сборку cu128 (гайд, шаг 3).")
        print("Видеокарта:", torch.cuda.get_device_name(0))
    elif not args.max_steps:
        sys.exit("Видеокарта не найдена: PyTorch установлен без CUDA. Переустановите его (гайд, шаг 3).")

    meta = HERE / "data" / "metadata.csv"
    if not meta.exists():
        sys.exit("Нет данных: сначала запустите prepare.py (гайд, шаг 5).")
    with open(meta, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    train = [r for r in rows if r["split"] == "train"]
    test = [r for r in rows if r["split"] == "test"]
    if not train or not test:
        sys.exit("В metadata.csv нет записей для обучения или для проверки: добавьте данные через prepare.py.")
    if args.max_steps:
        test = [r for lang in {r["lang"] for r in test} for r in [x for x in test if x["lang"] == lang][:8]]
    print(f"Записей: обучение {len(train)}, проверка {len(test)}")

    processor = WhisperProcessor.from_pretrained(args.model)
    model = WhisperForConditionalGeneration.from_pretrained(args.model).to(device)

    print("Проверка ДО обучения:")
    before_file = out / "before.json"
    if before_file.exists():  # продолжение после остановки: «до» уже посчитано
        before, ex_before = json.loads(before_file.read_text(encoding="utf-8"))
    else:
        before, ex_before = evaluate(model, processor, test, device)
        out.mkdir(parents=True, exist_ok=True)
        before_file.write_text(json.dumps([before, ex_before], ensure_ascii=False), encoding="utf-8")

    model = get_peft_model(model, LoraConfig(r=32, lora_alpha=64, lora_dropout=0.05,
                                             target_modules=["q_proj", "k_proj", "v_proj", "out_proj", "fc1", "fc2"]))
    model.print_trainable_parameters()
    start_id = model.config.decoder_start_token_id
    targs = Seq2SeqTrainingArguments(
        output_dir=str(out / "checkpoints"), per_device_train_batch_size=args.batch,
        gradient_accumulation_steps=max(1, 16 // args.batch), learning_rate=args.lr, warmup_steps=50,
        num_train_epochs=args.epochs, max_steps=args.max_steps or -1, bf16=device == "cuda",
        gradient_checkpointing=True, gradient_checkpointing_kwargs={"use_reentrant": False},
        logging_steps=10, save_steps=200, save_total_limit=2, remove_unused_columns=False, label_names=["labels"],
        dataloader_num_workers=4 if device == "cuda" else 0, report_to="none")
    trainer = Seq2SeqTrainer(model=model, args=targs, train_dataset=Speech(train, processor),
                             data_collator=partial(collate, start_id=start_id))  # не lambda: на Windows загрузчикам нужно передать её в другой процесс
    resume = any((out / "checkpoints").glob("checkpoint-*"))
    print("Продолжаю с последнего сохранения" if resume else "Обучаю...")
    trainer.train(resume_from_checkpoint=resume or None)

    print("Проверка ПОСЛЕ обучения:")
    after, ex_after = evaluate(model, processor, test, device)

    print("Собираю модель для бота...")
    import ctranslate2

    merged = out / "merged"
    model.merge_and_unload().save_pretrained(merged)
    processor.save_pretrained(merged)
    processor.feature_extractor.save_pretrained(merged)  # faster-whisper берёт число частот (128 у turbo) из preprocessor_config.json
    ct2 = out / "model-ct2"
    ctranslate2.converters.TransformersConverter(
        str(merged), copy_files=["tokenizer.json", "preprocessor_config.json"]).convert(
        str(ct2), quantization="float16", force=True)
    shutil.rmtree(merged)

    from faster_whisper import WhisperModel  # так же, как модель грузит бот

    r = test[0]
    segs, _ = WhisperModel(str(ct2), device="cpu", compute_type="int8").transcribe(load_audio(r["audio"]), language=r["lang"])
    heard = " ".join(s.text.strip() for s in segs)

    lines = ["Доля ошибочных слов (меньше = лучше):"]
    better = True
    for lang in before:
        lines.append(f"  {lang}: было {before[lang]}%, стало {after.get(lang)}%")
        better &= after.get(lang, 999) < before[lang]
    lines += ["", "ИТОГ: стало лучше по всем языкам. Модель для бота: " + str(ct2) if better else
              "ИТОГ: по какому-то языку стало хуже или так же. В бота эту модель НЕ ставим.",
              "", f"Проверка готовой модели (как в боте): «{heard}»", "", "Примеры (язык | правильно | было | стало):"]
    after_by_ref = {(lang, ref): hyp for lang, ref, hyp in ex_after}
    for lang, ref, hyp in ex_before:
        lines.append(f"{lang} | {ref} | {hyp} | {after_by_ref.get((lang, ref), '')}")
    (out / "report.txt").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:len(before) + 3]))
    print(f"\nПолный отчёт: {out / 'report.txt'}")


if __name__ == "__main__":  # нужно для Windows: загрузчики данных запускают этот файл заново
    main()
