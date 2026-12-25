"""Замер чтения срока с фото: сколько верно, сколько раз ИИ попросил человека, сколько раз ошибся.

  python eval/foto.py spisok ПАПКА    сделать таблицу otvety.csv, правильные ответы вписывает человек ДО замера
  python eval/foto.py claude ПАПКА    прочитать все фото так же, как их читает сервис
  python eval/foto.py itogi ПАПКА     сравнить с ответами. Другой способ тоже попадёт сюда, если положить рядом rezultat-ИМЯ.jsonl
  python eval/foto.py nabor ПАПКА АРХИВ.zip    достать из архива фото, которые названы в otvety.csv

В otvety.csv два столбца. goden_do: 25.12.2026, или 12.2026, если дня на упаковке нет. Если на фото только дата изготовления
и срок хранения, посчитайте конец срока сами. Если срок прочитать нельзя или его нет, напишите: нет.
Для чужого набора можно добавить столбец v_nabore: что считает сроком сам набор. Тогда итоги выйдут в двух счётах.
"""
import calendar
import csv
import io
import json
import statistics
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
PHOTOS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
PRICE_IN, PRICE_OUT = 2.0, 10.0  # долларов за миллион токенов, Claude Sonnet 5.6
RIGHT, NOT_FOOLED, ASKED = "верно", "верно отказался", "попросил ввести"
EARLY, LATE, INVENTED = "срок раньше настоящего", "срок позже настоящего", "выдумал срок"
KINDS = (RIGHT, NOT_FOOLED, ASKED, EARLY, LATE, INVENTED)


def photos_in(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in PHOTOS)


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


def parse(text: str) -> date | None:
    """25.12.2026 или 12.2026: без дня годен до конца месяца."""
    text = text.strip().lower()
    if text == "нет":
        return None
    parts = [int(p) for p in text.split(".")]
    if len(parts) not in (2, 3) or parts[-1] < 2000:
        raise ValueError(text)
    year, month = parts[-1], parts[-2]
    return date(year, month, parts[0] if len(parts) == 3 else calendar.monthrange(year, month)[1])


def table(folder: Path) -> list[dict]:
    with (folder / "otvety.csv").open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file, delimiter=";"))


def answers(folder: Path, column: str = "goden_do") -> dict[str, date | None]:
    found, bad = {}, []
    for row in table(folder):
        try:
            found[row["foto"]] = parse(row[column] or "")
        except ValueError:
            bad.append(row["foto"])
    if bad:
        sys.exit("Нет правильного ответа или он записан не так: " + ", ".join(bad))
    return found


def unpack(folder: Path, archive: Path) -> None:
    names = {row["foto"] for row in table(folder)}
    with zipfile.ZipFile(archive) as pack:
        inside = {Path(name).name: name for name in pack.namelist() if "/evaluation/images/" in name}
        if missing := sorted(names - set(inside)):
            sys.exit("Нет в архиве: " + ", ".join(missing))
        for name in names:
            (folder / name).write_bytes(pack.read(inside[name]))
    print(f"Фото: {len(names)}")


def make_list(folder: Path) -> None:
    path = folder / "otvety.csv"
    if path.exists():
        sys.exit(f"{path} уже есть, не трогаю: там могут быть ваши ответы")
    names = [p.name for p in photos_in(folder)]
    with path.open("w", encoding="utf-8-sig", newline="") as file:  # с меткой, иначе Excel испортит русские буквы
        csv.writer(file, delimiter=";").writerows([("foto", "goden_do")] + [(name, "") for name in names])
    print(f"Фото: {len(names)}. Впишите сроки в {path}")


def run_claude(folder: Path) -> None:
    from app import config, expiry, photos, reader
    if not config.ANTHROPIC_API_KEY:
        sys.exit("Нет ключа: задайте ANTHROPIC_API_KEY")
    truth = answers(folder)  # сначала ответы человека, потом замер, иначе легко подогнать
    out = folder / "rezultat-claude.jsonl"
    ready = {row["foto"] for row in lines(out)} if out.exists() else set()

    def one(path: Path) -> dict:
        jpeg = io.BytesIO()
        photos._small(path.read_bytes()).save(jpeg, "JPEG", quality=88)  # то же сжатие, что в сервисе
        found, until = reader.read(jpeg.getvalue()), None
        if found.label:
            try:
                until = expiry._until(found.label)[0]
            except (ValueError, OverflowError):
                pass  # сервис в таком случае тоже просит человека
        return {"foto": path.name, "srok": until.date().isoformat() if until else None, "status": found.status, "tekst": found.raw,
                "ms": found.ms, "cent": round((found.tokens_in * PRICE_IN + found.tokens_out * PRICE_OUT) / 10_000, 3)}

    todo = [p for p in photos_in(folder) if p.name in truth and p.name not in ready]
    with out.open("a", encoding="utf-8") as file, ThreadPoolExecutor(3) as pool:
        for row in pool.map(one, todo):
            if row["status"] == "failed":
                print("Не ответил, запустите ещё раз:", row["foto"])
                continue
            file.write(json.dumps(row, ensure_ascii=False) + "\n")  # каждый ответ сразу на диск: оборвётся, второй раз не платим
            file.flush()
    print(f"Прочитано сейчас: {len(todo)}, было готово: {len(ready)}")


def verdict(truth: date | None, said: date | None) -> str:
    if said is None:
        return NOT_FOOLED if truth is None else ASKED
    if truth is None:
        return INVENTED
    return RIGHT if said == truth else LATE if said > truth else EARLY


def totals(truth: dict, rows: list[dict]) -> dict:
    rows = [row for row in rows if row["foto"] in truth]
    marks = {row["foto"]: verdict(truth[row["foto"]], date.fromisoformat(row["srok"]) if row["srok"] else None) for row in rows}
    return {"marks": marks, "count": {kind: list(marks.values()).count(kind) for kind in KINDS}, "missing": sorted(set(truth) - set(marks)),
            "ms": statistics.median(row["ms"] for row in rows) if rows else 0,
            "cent": statistics.mean(row.get("cent", 0) for row in rows) if rows else 0}


def show(folder: Path) -> None:
    compare(folder, answers(folder))
    if "v_nabore" in table(folder)[0]:
        print("\nПо разметке самого набора:\n")
        compare(folder, answers(folder, "v_nabore"))


def compare(folder: Path, truth: dict[str, date | None]) -> None:
    done = {path.stem.removeprefix("rezultat-"): totals(truth, lines(path)) for path in sorted(folder.glob("rezultat-*.jsonl"))}
    if not done:
        sys.exit("Результатов пока нет")

    def line(title: str, cells) -> None:
        print(f"| {title} | " + " | ".join(cells) + " |")

    line(f"фото: {len(truth)}", done)
    print("|---|" + "---|" * len(done))
    for kind in KINDS:
        line(kind, (str(d["count"][kind]) for d in done.values()))
    line("секунд на фото, медиана", (f"{d['ms'] / 1000:.1f}".replace(".", ",") for d in done.values()))
    line("центов на фото", (f"{d['cent']:.2f}".replace(".", ",") for d in done.values()))
    for name, d in done.items():
        if d["missing"]:
            print(f"\n{name}: не прочитано {len(d['missing'])}, сравнивать рано")
        wrong = [f"{foto}: {mark}" for foto, mark in d["marks"].items() if mark not in (RIGHT, NOT_FOOLED)]
        if wrong:
            print(f"\nПосмотреть глазами, {name}:", *wrong, sep="\n- ")


if __name__ == "__main__":
    actions = {"spisok": make_list, "claude": run_claude, "itogi": show}
    if len(sys.argv) == 4 and sys.argv[1] == "nabor" and Path(sys.argv[3]).is_file():
        unpack(Path(sys.argv[2]), Path(sys.argv[3]))
    elif len(sys.argv) != 3 or sys.argv[1] not in actions or not Path(sys.argv[2]).is_dir():
        sys.exit(__doc__)
    else:
        actions[sys.argv[1]](Path(sys.argv[2]))
