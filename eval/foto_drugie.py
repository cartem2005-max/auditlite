"""Те же фото и то же задание, что в сервисе, но читают GPT и Gemini. Ответы проходят ту же сверку, что и ответы Claude.

  python eval/foto_drugie.py ПАПКА МОДЕЛЬ    ответы лягут рядом в rezultat-МОДЕЛЬ.jsonl
  python eval/foto.py itogi ПАПКА            сравнить

Ключи: OPENAI_API_KEY для GPT, OPENROUTER_API_KEY для Gemini.
"""
import base64
import io
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from app import expiry, photos, reader
from eval.foto import answers, lines, photos_in

OPENAI = ("https://api.openai.com/v1", "OPENAI_API_KEY", {"reasoning_effort": "low", "max_completion_tokens": 4000})
ROUTER = ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", {"reasoning": {"effort": "low"}, "max_tokens": 4000})
MODELS = {  # где спрашивать, имя модели, долларов за миллион токенов на вход и на выход 25.12.2026
    "gpt-6.2-sol": (OPENAI, "gpt-6.2-sol", 2, 10),
    "gpt-6.3-astra": (OPENAI, "gpt-6.3-astra", 8, 40),
    "gemini-4-neon": (ROUTER, "google/gemini-4-neon", 3, 15)}

TEXT, MAYBE_TEXT = {"type": "string"}, {"type": ["string", "null"]}
FIELDS = {"raw_text": TEXT, "status": TEXT | {"enum": ["found", "unreadable", "no_date", "handwritten", "ambiguous"]},
          "product": MAYBE_TEXT, "use_by_date": MAYBE_TEXT, "use_by_time": MAYBE_TEXT, "made_date": MAYBE_TEXT, "made_time": MAYBE_TEXT,
          "shelf_life_value": {"type": ["integer", "null"]},
          "shelf_life_unit": {"anyOf": [TEXT | {"enum": ["hours", "days", "months"]}, {"type": "null"}]}}
SCHEMA = {"type": "object", "additionalProperties": False, "properties": FIELDS, "required": list(FIELDS)}


def read(name: str, path: Path) -> dict:
    (url, key, extra), model, price_in, price_out = MODELS[name]
    jpeg = io.BytesIO()
    photos._small(path.read_bytes()).save(jpeg, "JPEG", quality=88)  # то же сжатие, что в сервисе
    picture = "data:image/jpeg;base64," + base64.b64encode(jpeg.getvalue()).decode()
    body = extra | {
        "model": model, "response_format": {"type": "json_schema", "json_schema": {"name": "reading", "strict": True, "schema": SCHEMA}},
        "messages": [{"role": "system", "content": reader.PROMPT}, {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": picture}}, {"type": "text", "text": "Прочитай срок годности."}]}]}
    ask = urllib.request.Request(url + "/chat/completions", json.dumps(body).encode(),
                                 {"Authorization": "Bearer " + os.environ[key], "Content-Type": "application/json",
                                  "User-Agent": "eval-foto"})
    started = time.monotonic()
    with urllib.request.urlopen(ask, timeout=90) as answer:  # на ответ с ошибкой сам бросает исключение
        reply = json.load(answer)
    ms = round((time.monotonic() - started) * 1000)
    said = reader.Reading.model_validate_json(reply["choices"][0]["message"]["content"])
    spent, found, until = reply["usage"], reader.to_result(said), None
    if found.label:
        try:
            until = expiry._until(found.label)[0]
        except (ValueError, OverflowError):
            pass
    return {"foto": path.name, "srok": until.date().isoformat() if until else None, "status": found.status, "model_skazala": said.status,
            "polya": said.model_dump(exclude={"raw_text"}), "tekst": said.raw_text[:300], "ms": ms,
            "cent": round((spent["prompt_tokens"] * price_in + spent["completion_tokens"] * price_out) / 10_000, 3)}


def main(folder: Path, name: str) -> None:
    if not os.getenv(MODELS[name][0][1]):
        sys.exit("Нет ключа: задайте " + MODELS[name][0][1])
    truth, out = answers(folder), folder / f"rezultat-{name}.jsonl"
    ready = {row["foto"] for row in lines(out)} if out.exists() else set()
    todo = [p for p in photos_in(folder) if p.name in truth and p.name not in ready]

    def one(path: Path) -> dict | None:
        try:
            return read(name, path)
        except (OSError, ValueError, KeyError) as error:
            print("Не ответил, запустите ещё раз:", path.name, type(error).__name__)

    with out.open("a", encoding="utf-8") as file, ThreadPoolExecutor(3) as pool:
        for row in filter(None, pool.map(one, todo)):
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
            file.flush()
    print(f"Прочитано сейчас: {len(todo)}, было готово: {len(ready)}")


if __name__ == "__main__":
    if len(sys.argv) != 3 or not Path(sys.argv[1]).is_dir() or sys.argv[2] not in MODELS:
        sys.exit(__doc__ + "\nМодели: " + ", ".join(MODELS))
    main(Path(sys.argv[1]), sys.argv[2])
