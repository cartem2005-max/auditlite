"""Второй способ прочитать срок: PaddleOCR находит на фото текст, а дату в нём выбирают правила ниже. Нейросеть одна, без Claude.

  pip install -r eval/requirements-paddle.txt
  python eval/foto_paddle.py ПАПКА    прочитать фото из otvety.csv, ответы лягут рядом в rezultat-paddleocr.jsonl
  python eval/foto.py itogi ПАПКА     сравнить с Claude

Правила настроены на 160 других фото набора ExpDate. На 60 фото замера их не подгоняли.
"""
import calendar
import json
import re
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from eval.foto import answers, lines as saved, photos_in

LONG_SIDE = 2000

# Окно лет: фото набора сняты около 2021 года, на других фото сроки лежат в 2019-2026.
YEAR_FROM, YEAR_TO = 2019, 2030
# Запись вида 03/04/2022, где подходят оба порядка: "DMY", "MDY" или None (не знаю).
DAY_MONTH = "DMY"
# Запись вида 21.03.22, где годом может быть и первое, и последнее число: решает разделитель.
# На других фото набора через точку год чаще первый (17 против 8), через / - и пробел последний.
SHORT_YEAR = {".": "YMD", "/": "DMY", "-": "DMY", " ": "DMY"}
# Одна дата на упаковке и рядом нет ни одного понятного слова: отдавать её?
ONE_DATE_IS_ENOUGH = True
# Ровно две полные даты без понятных слов: это изготовление и срок, берём позднюю.
# На других фото набора с двумя датами срок поздний в 54 случаях из 56. Дат больше двух: не знаю.
LATER_OF_TWO = True

USE_BY_WORDS = [
    r"BEST[\s\-]*BEFORE", r"BEST[\s\-]*BY", r"BEST[\s\-]*IF", r"BEST[\s\-]*BEF", r"USE[\s\-]*BY", r"USE[\s\-]*BEFORE",
    r"SELL[\s\-]*BY", r"CONSUME\s*(?:BEFORE|BY)", r"EXPIR\w*", r"\bEXP(?![A-Z]{3})", r"\bBBE?\b", r"\bBBD\b", r"\bE\s*[:.]",
    r"ГОДЕН", r"УПОТРЕБИТЬ", r"СРОК\s*ГОДНОСТИ",
    r"CADUCIDAD", r"CONSUMIR", r"VENCIMIENTO", r"\bVENC?E?\b", r"\bCAD\b", r"VALIDADE", r"\bVAL\b",
    r"MINDESTENS", r"HALTBAR", r"VERBRAUCHEN", r"\bMHD\b",
    r"CONSOMMER", r"SCADENZA", r"ENTRO\s*IL", r"TENMINSTE", r"\bTHT\b", r"\bSKT\b", r"\bTETT\b",
    r"BAIK\s*DIGUNAKAN", r"NAJLEPIEJ",
    r"유통기한", r"소비기한", r"까지", r"有效期", r"保质期至", r"賞味期限", r"消費期限", r"此日期前",
]
MADE_WORDS = [
    r"\bMFG", r"\bMFD", r"\bMANUF\w*", r"\bPR[O0][D0](?:UCED|UCTION)?(?![A-Z])", r"\bPRD(?![A-Z])", r"\bPKD(?![A-Z])",
    r"\bPACK(?:ED|AGED)", r"\bP\s*[:]", r"ИЗГОТОВ\w*", r"ПРОИЗВ\w*", r"\bДАТА\s*УПАК\w*",
    r"FABRICA\w*", r"ELABORA\w*", r"\bFAB\b", r"HERGESTELLT", r"\bÜRETIM\b", r"\bURETIM\b",
    r"제조", r"生产日期", r"製造",
]
MONTH_NAMES = {
    1: "JANUARY JANVIER ENERO JANEIRO JANUAR GENNAIO JAN ENE GEN OCAK OCA ЯНВАРЯ ЯНВ",
    2: "FEBRUARY FEVRIER FEBRERO FEVEREIRO FEBRUAR FEBBRAIO FEB FEV ŞUBAT SUBAT ФЕВРАЛЯ ФЕВ",
    3: "MARCH MARS MARZO MARCO MÄRZ MAR MRT MART МАРТА МАР",
    4: "APRIL AVRIL ABRIL APRILE APR AVR ABR NISAN АПРЕЛЯ АПР",
    5: "MAY MAI MAYO MAIO MAGGIO MEI MAG MAYIS МАЯ МАЙ",
    6: "JUNE JUIN JUNIO JUNHO JUNI GIUGNO JUN GIU HAZIRAN ИЮНЯ ИЮН",
    7: "JULY JUILLET JULIO JULHO JULI LUGLIO JUL LUG TEMMUZ ИЮЛЯ ИЮЛ",
    8: "AUGUST AOUT AGOSTO AUG AGO AGU AGUSTOS АВГУСТА АВГ",
    9: "SEPTEMBER SEPTEMBRE SEPTIEMBRE SETEMBRO SETTEMBRE SEPT SEP SET EYLUL СЕНТЯБРЯ СЕН",
    10: "OCTOBER OCTOBRE OCTUBRE OUTUBRO OKTOBER OTTOBRE OCT OKT OUT OTT EKIM ОКТЯБРЯ ОКТ",
    11: "NOVEMBER NOVEMBRE NOVIEMBRE NOVEMBRO NOV KASIM НОЯБРЯ НОЯ",
    12: "DECEMBER DECEMBRE DICIEMBRE DEZEMBRO DEZEMBER DICEMBRE DEC DIC DEZ DES ARALIK ДЕКАБРЯ ДЕК",
}
MONTHS = {name: n for n, line in MONTH_NAMES.items() for name in line.split()}
MONTH = "(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + ")"
GAP = r"[\s./\\\-–,:']{1,4}"
NO_DIGIT_BEFORE, NO_DIGIT_AFTER = r"(?<![\d])", r"(?![\d])"

USE_BY = re.compile("|".join(USE_BY_WORDS))
MADE = re.compile("|".join(MADE_WORDS))


def full_year(s):
    y = int(s)
    return y + 2000 if len(s) == 2 else y


def possible(y, m, d):
    if y is not None and not YEAR_FROM <= y <= YEAR_TO:
        return False
    if m is not None and not 1 <= m <= 12:
        return False
    if d is not None:
        return m is not None and 1 <= d <= calendar.monthrange(y or 2024, m)[1]
    return True


def three_numbers(a, b, c, gap):
    """Три числа подряд -> (год, месяц, день) или None, плюс пометка о неоднозначности."""
    ia, ib, ic = int(a), int(b), int(c)
    if len(a) == 4:
        return ((ia, ib, ic), None) if possible(ia, ib, ic) else (None, None)
    if len(c) == 4:
        dmy, mdy = (ic, ib, ia), (ic, ia, ib)
        ok = [x for x in (dmy, mdy) if possible(*x)]
        if not ok:
            return None, None
        if len(ok) == 1 or dmy == mdy:
            return ok[0], None
        return ({"DMY": dmy, "MDY": mdy}.get(DAY_MONTH), "порядок дня и месяца")
    var = {
        "DMY": (full_year(c.zfill(2)), ib, ia),
        "MDY": (full_year(c.zfill(2)), ia, ib),
        "YMD": (full_year(a.zfill(2)), ib, ic),
    }
    ok = {k: v for k, v in var.items() if possible(*v)}
    if not ok:
        return None, None
    if len(set(ok.values())) == 1:
        return next(iter(ok.values())), None
    if set(ok) == {"DMY", "MDY"}:
        return ok.get(DAY_MONTH), "порядок дня и месяца"
    return ok.get(SHORT_YEAR.get(gap)) or ok.get("DMY") or next(iter(ok.values())), "какое число год"


def dates_in(text):
    """Все похожие на дату куски строки: [{start, end, text, day:(г,м,д), unclear}]."""
    t = text.upper()
    taken, found = [], []

    def add(m, day, unclear=None):
        if day is None or not possible(*day):
            return
        if any(m.start() < k and n < m.end() for n, k in taken):
            return
        taken.append((m.start(), m.end()))
        found.append({"start": m.start(), "end": m.end(), "text": text[m.start():m.end()].strip(), "day": day, "unclear": unclear})

    N, K = NO_DIGIT_BEFORE, NO_DIGIT_AFTER
    # 2022年5月7日, 2022년 5월
    for m in re.finditer(N + r"(\d{4}|\d{2})\s*[年년]\s*(\d{1,2})\s*[月월](?:\s*(\d{1,2})\s*[日일]?)?", t):
        add(m, (full_year(m[1]), int(m[2]), int(m[3]) if m[3] else None))
    s = r"[\s./\\\-–,:']*"
    for m in re.finditer(N + r"(\d{1,2})(?:ST|ND|RD|TH)?" + s + MONTH + r"[A-ZА-Я]*" + s + r"(\d{4}|\d{2})" + K, t):
        d, y = int(m[1]), full_year(m[3])
        add(m, (y, MONTHS[m[2]], d))
    for m in re.finditer(N + r"(\d{4})" + s + MONTH + s + r"(\d{1,2})" + K, t):
        add(m, (int(m[1]), MONTHS[m[2]], int(m[3])))
    for m in re.finditer(r"(?<![A-ZА-Я])" + MONTH + s + r"(\d{1,2})(?:ST|ND|RD|TH)?" + r"[\s.,/\-']+" + r"(\d{4}|\d{2})" + K, t):
        add(m, (full_year(m[3]), MONTHS[m[1]], int(m[2])))
    for m in re.finditer(r"(?<![A-ZА-Я])" + MONTH + s + r"(\d{4}|\d{2})" + K, t):
        add(m, (full_year(m[2]), MONTHS[m[1]], None))
    for m in re.finditer(N + r"(\d{4})" + s + MONTH + r"(?![A-ZА-Я])", t):
        add(m, (int(m[1]), MONTHS[m[2]], None))
    for m in re.finditer(N + r"(\d{1,2})" + s + MONTH + r"(?![A-ZА-Я])", t):
        add(m, (None, MONTHS[m[2]], int(m[1])))
    # полный год и разделители, а время или другие цифры прилипли вплотную: 2027.09.1419:09
    for m in re.finditer(r"(20[12]\d)\s?[./\-]\s?(\d{2})\s?[./\-]\s?(\d{2})", t):
        add(m, (int(m[1]), int(m[2]), int(m[3])))
    for m in re.finditer(r"(\d{2})\s?[./\-]\s?(\d{2})\s?[./\-]\s?(20[12]\d)", t):
        add(m, *three_numbers(m[1], m[2], m[3], "."))
    # распознавание потеряло один разделитель: 2027.0914, 202709.14
    for m in re.finditer(r"(?<!\d)(20[12]\d)(?:[./\-](\d{2})(\d{2})|(\d{2})[./\-](\d{2}))(?!\d)", t):
        add(m, (int(m[1]), int(m[2] or m[4]), int(m[3] or m[5])))
    # три числа с разделителями
    for m in re.finditer(N + rf"(\d{{4}}|\d{{1,2}})(?:{GAP})(\d{{1,2}})(?:{GAP})(\d{{4}}|\d{{1,2}})" + K, t):
        if len(m[1]) == 4 and len(m[3]) == 4:
            continue
        if ":" in m[0] and max(len(m[1]), len(m[3])) < 4:  # двоеточие вместо точки прощаем только при полном годе
            continue
        gap = re.sub(r"[\d\s]", "", m[0])[:1] or " "
        add(m, *three_numbers(m[1], m[2], m[3], gap))
    # слитно: 20220507, 07052022
    for m in re.finditer(N + r"(\d{8})" + K, t):
        x = m[1]
        if possible(int(x[:4]), int(x[4:6]), int(x[6:])):
            add(m, (int(x[:4]), int(x[4:6]), int(x[6:])))
        else:
            add(m, *three_numbers(x[:2], x[2:4], x[4:], " "))
    # месяц и год
    for m in re.finditer(N + r"(\d{1,2})\s*[./\\\-–]\s*(\d{4})" + K, t):
        add(m, (int(m[2]), int(m[1]), None))
    for m in re.finditer(N + r"(\d{4})\s*[./\\\-–]\s*(\d{1,2})" + K, t):
        add(m, (int(m[1]), int(m[2]), None))
    for m in re.finditer(N + r"(\d{2})\s*[/\-–]\s*(\d{2})" + K, t):
        add(m, (full_year(m[2]), int(m[1]), None))
    # месяц и день без года: "03.31 14:05" или рядом со словом о сроке (проверяется в choose)
    for m in re.finditer(N + r"(?<![./\-])(\d{2})\s?[./\-]\s?(\d{2})(?![./\-]?\d)(\s+\d{2}:\d{2})?", t):
        a, b = int(m[1]), int(m[2])
        day = (None, a, b) if possible(None, a, b) else (None, b, a)
        n = len(found)
        add(m, day)
        if len(found) > n and m[3]:
            found[-1]["with_time"] = True
    return sorted(found, key=lambda x: x["start"])


def box(line):
    xs, ys = [p[0] for p in line["box"]], [p[1] for p in line["box"]]
    return min(xs), min(ys), max(xs), max(ys)


def word_in_line(t, start):
    """Ближайшее слово перед датой; если перед датой слов нет, то после неё."""
    t = t.upper()
    every = [(m.start(), "use_by") for m in USE_BY.finditer(t)] + [(m.start(), "made") for m in MADE.finditer(t)]
    before = [x for x in every if x[0] < start]
    if before:
        return max(before)[1]
    return min(every)[1] if every else None


def word_nearby(i, lines):
    """Слово в соседней строке: левее на той же высоте или прямо над датой."""
    x0, y0, x1, y1 = box(lines[i])
    h = max(y1 - y0, 1)
    best = None
    for j, s in enumerate(lines):
        if j == i:
            continue
        t = s["text"].upper()
        use_by, made = USE_BY.search(t), MADE.search(t)
        if bool(use_by) == bool(made):  # ни одного слова или оба сразу
            continue
        if dates_in(s["text"]):  # слово уже занято датой в своей строке
            continue
        a0, b0, a1, b1 = box(s)
        overlap = min(y1, b1) - max(y0, b0)
        if overlap > 0.4 * min(h, max(b1 - b0, 1)) and a0 < x0:
            dist = max(0, x0 - a1) / h
            if dist > 8:
                continue
        elif b0 < y0 and min(x1, a1) > max(x0, a0):
            dist = 1 + max(0, y0 - b1) / h
            if dist > 4:
                continue
        else:
            continue
        if best is None or dist < best[0]:
            best = (dist, "use_by" if use_by else "made")
    return best[1] if best else None


def choose(lines):
    """Распознанные строки -> {"srok": {year,month,day} | None, "why", "seen"}."""
    seen = []
    for i, s in enumerate(lines):
        for d in dates_in(s["text"]):
            word = word_in_line(s["text"], d["start"]) or word_nearby(i, lines)
            if d["day"][0] is None and word != "use_by" and not d.get("with_time"):
                continue  # день и месяц без года берём только рядом со словом
            seen.append({"text": d["text"], "day": list(d["day"]), "word": word, "unclear": d["unclear"]})

    def answer(day, why):
        srok = None if day is None else dict(zip(("year", "month", "day"), day))
        return {"srok": srok, "why": why, "seen": seen}

    if not seen:
        return answer(None, "в тексте не нашлось даты")
    if any(k["day"][0] for k in seen):  # рядом с полной датой обрывки без года не в счёт
        seen = [k for k in seen if k["day"][0]]
    made = {tuple(k["day"]) for k in seen if k["word"] == "made"}
    use_by = {tuple(k["day"]) for k in seen if k["word"] == "use_by"} - made
    if len(use_by) == 1:
        return answer(use_by.pop(), "дата рядом со словом о сроке")
    if LATER_OF_TWO and len(use_by) == 2 and all(d[2] for d in use_by):
        return answer(max(use_by), "две даты рядом со словом о сроке, взята поздняя")
    if len(use_by) > 1:
        return answer(None, "несколько разных дат рядом со словами о сроке")
    others = {tuple(k["day"]) for k in seen if k["word"] is None} - made
    if len(others) == 1 and ONE_DATE_IS_ENOUGH:
        return answer(others.pop(), "единственная дата, не помеченная как изготовление")
    if LATER_OF_TWO and len(others) == 2 and all(d[0] and d[2] for d in others):
        return answer(max(others), "две даты без слов, взята поздняя")
    if not others:
        return answer(None, "есть только дата изготовления")
    return answer(None, "слов о сроке рядом нет, дат несколько")


def last_day(found: dict | None) -> date | None:
    """Без дня годен до конца месяца, без года срок не назвать."""
    if not found or not found["year"]:
        return None
    year, month = found["year"], found["month"]
    return date(year, month, found["day"] or calendar.monthrange(year, month)[1])


def engine():
    import numpy as np
    from paddleocr import PaddleOCR

    def make(fast: bool):
        return PaddleOCR(device="cpu", enable_mkldnn=fast, use_doc_orientation_classify=False, use_doc_unwarping=False,
                         use_textline_orientation=True)

    blank = np.full((480, 640, 3), 255, np.uint8)
    blank[200:240, 100:500:20] = 0
    try:
        ocr = make(True)
        ocr.predict(blank)  # первый раз долгий, в замер он не идёт
    except Exception as error:  # с paddlepaddle 3.3.1 быстрый режим процессора падает
        print(f"Быстрый режим не работает ({type(error).__name__}), включаю обычный")
        ocr = make(False)
        ocr.predict(blank)
    return ocr


def read(ocr, path: Path) -> list[dict]:
    import numpy as np
    from PIL import Image, ImageOps
    image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    image.thumbnail((LONG_SIDE, LONG_SIDE), Image.Resampling.LANCZOS)
    return [{"text": text, "box": [[int(x), int(y)] for x, y in poly]}
            for page in ocr.predict(np.asarray(image)[:, :, ::-1].copy()) for text, poly in zip(page["rec_texts"], page["rec_polys"])]


def main(folder: Path) -> None:
    from pillow_heif import register_heif_opener
    register_heif_opener()  # айфон снимает в HEIC
    truth, out = answers(folder), folder / "rezultat-paddleocr.jsonl"
    ready = {row["foto"] for row in saved(out)} if out.exists() else set()
    todo = [p for p in photos_in(folder) if p.name in truth and p.name not in ready]
    ocr = engine() if todo else None
    with out.open("a", encoding="utf-8") as file:
        for path in todo:
            start = time.perf_counter()
            found = choose(read(ocr, path))
            until = last_day(found["srok"])
            row = {"foto": path.name, "srok": until.isoformat() if until else None, "why": found["why"],
                   "ms": round((time.perf_counter() - start) * 1000), "cent": 0}
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
            file.flush()
            print(path.name, row["srok"], row["why"])
    print(f"Прочитано сейчас: {len(todo)}, было готово: {len(ready)}")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        sys.exit(__doc__)
    main(Path(sys.argv[1]))
