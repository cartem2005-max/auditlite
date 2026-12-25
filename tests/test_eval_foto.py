"""Замер сам должен считать верно, иначе его цифрам нечего верить."""
import importlib.util
import io
import json
import zipfile
from datetime import date
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("eval_foto", Path(__file__).parents[1] / "eval" / "foto.py")
foto = importlib.util.module_from_spec(spec)
spec.loader.exec_module(foto)


@pytest.mark.parametrize("text, day", [("25.12.2026", date(2026, 12, 25)), ("02.2028", date(2028, 2, 29)), (" Нет ", None)])
def test_human_answers(text, day):
    assert foto.parse(text) == day


@pytest.mark.parametrize("text", ["", "25.12.26", "завтра", "31.02.2026"])
def test_typo_stops_the_measure(text):
    with pytest.raises(ValueError):
        foto.parse(text)


def test_verdicts():
    day, later = date(2026, 12, 25), date(2026, 12, 26)
    pairs = ((day, day), (day, None), (None, None), (day, later), (later, day), (None, day))
    assert [foto.verdict(*pair) for pair in pairs] == [
        foto.RIGHT, foto.ASKED, foto.NOT_FOOLED, foto.LATE, foto.EARLY, foto.INVENTED]


PUBLISHED = Path(__file__).parents[1] / "eval" / "expdate-60"


@pytest.mark.parametrize("column, claude, paddle", [
    ("goden_do", (55, 2, 3, 0, 0, 0), (53, 0, 3, 2, 0, 2)),
    ("v_nabore", (53, 0, 5, 0, 2, 0), (57, 0, 3, 0, 0, 0))])
def test_published_numbers_come_from_published_answers(column, claude, paddle):
    """Цифры из отчёта должен получить любой, кто запустит сравнение, без ключа и без фото."""
    truth = foto.answers(PUBLISHED, column)
    assert len(truth) == 60
    for name, expected in (("claude", claude), ("paddleocr", paddle)):
        found = foto.totals(truth, foto.lines(PUBLISHED / f"rezultat-{name}.jsonl"))
        assert not found["missing"] and tuple(found["count"][kind] for kind in foto.KINDS) == expected


@pytest.mark.parametrize("name, expected", [
    ("claude", (12, 5, 4, 0, 0, 0)), ("claude-opus-5-6", (11, 5, 5, 0, 0, 0)), ("gemini-4-neon", (11, 4, 4, 1, 0, 1)),
    ("gpt-6.3-astra", (10, 5, 6, 0, 0, 0)), ("gpt-6.2-sol", (9, 5, 7, 0, 0, 0)),
    ("paddleocr-ru", (4, 2, 6, 6, 0, 3)), ("paddleocr", (3, 3, 8, 5, 0, 2))])
def test_own_photos_give_the_published_numbers(name, expected):
    folder = PUBLISHED.parent / "svoi-21"
    truth = foto.answers(folder)
    found = foto.totals(truth, foto.lines(folder / f"rezultat-{name}.jsonl"))
    assert len(truth) == 21 and list(truth.values()).count(None) == 5
    assert not found["missing"] and tuple(found["count"][kind] for kind in foto.KINDS) == expected


def test_other_models_answer_in_the_same_form():
    """Поменяют поля в сервисе, а в замере забудут, и сравнение станет нечестным."""
    from app import reader
    from eval import foto_drugie
    assert set(foto_drugie.FIELDS) == set(reader.Reading.model_fields)


def test_other_models_go_the_same_way(tmp_path, monkeypatch):
    """Вся дорога без сети: фото, ответ модели, наша сверка, цена. Дату, которой нет в тексте, не берём и у них."""
    from PIL import Image
    from eval import foto_drugie
    sent = []

    def answer(ask, timeout):
        sent.append(json.loads(ask.data))
        said = dict.fromkeys(foto_drugie.FIELDS) | {"status": "found", "use_by_date": "2027-05-06",
                                                    "raw_text": "Годен до 06.05.27" if len(sent) == 1 else "Годен до 05.05.27"}
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps(said)}}],
                                      "usage": {"prompt_tokens": 1000, "completion_tokens": 100}}).encode())

    monkeypatch.setattr(foto_drugie.urllib.request, "urlopen", answer)
    monkeypatch.setenv("OPENAI_API_KEY", "proba")
    Image.new("RGB", (40, 30)).save(tmp_path / "a.jpg")
    first, second = (foto_drugie.read("gpt-6.2-sol", tmp_path / "a.jpg") for _ in range(2))
    assert (first["srok"], first["cent"]) == ("2027-05-06", 0.3) and (second["srok"], second["status"]) == (None, "unreadable")
    assert sent[0]["model"] == "gpt-6.2-sol" and sent[0]["messages"][1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg")


def test_photos_come_out_of_the_archive(tmp_path):
    (tmp_path / "otvety.csv").write_text("foto;goden_do\na.jpg;нет\n", "utf-8-sig")
    pack = tmp_path / "nabor.zip"
    with zipfile.ZipFile(pack, "w") as file:
        file.writestr("Real/evaluation/images/a.jpg", b"da")
        file.writestr("Real/train/images/a.jpg", b"net")  # тёзка из другой части набора
        file.writestr("Real/evaluation/images/b.jpg", b"lishnee")
    foto.unpack(tmp_path, pack)
    assert (tmp_path / "a.jpg").read_bytes() == b"da" and not (tmp_path / "b.jpg").exists()
    (tmp_path / "otvety.csv").write_text("foto;goden_do\nc.jpg;нет\n", "utf-8-sig")
    with pytest.raises(SystemExit, match="c.jpg"):
        foto.unpack(tmp_path, pack)


def line(text, x=0, y=0, width=200):
    return {"text": text, "box": [[x, y], [x + width, y], [x + width, y + 20], [x, y + 20]]}


@pytest.mark.parametrize("lines, day", [
    ([line("BEST BEFORE 14/09/2027")], date(2027, 9, 14)),
    ([line("EXP14SEP27")], date(2027, 9, 14)),
    ([line("Годен до 14 сентября 2027")], date(2027, 9, 14)),
    ([line("EXP 09/2027")], date(2027, 9, 30)),
    ([line("MFG", 0, 0, 50), line("14/09/2025", 60), line("EXP", 0, 40, 50), line("14/09/2027", 60, 40)], date(2027, 9, 14)),
    ([line("14/09/2025"), line("14/09/2027", 0, 200)], date(2027, 9, 14)),
    ([line("MFG 14/09/2025")], None),
    ([line("EXP 03-31")], None),  # без года срок не назвать
    ([line("NET 500 G"), line("12:30:15")], None),
    ([], None)])
def test_rules_for_paddle(lines, day):
    from eval import foto_paddle
    assert foto_paddle.last_day(foto_paddle.choose(lines)["srok"]) == day


def test_whole_way(tmp_path, capsys):
    for name in ("a.jpg", "b.HEIC", "c.png"):
        (tmp_path / name).write_bytes(b"")
    foto.make_list(tmp_path)
    with pytest.raises(SystemExit, match="a.jpg, b.HEIC, c.png"):
        foto.answers(tmp_path)  # пока человек не вписал ответы, замера нет
    with pytest.raises(SystemExit, match="не трогаю"):
        foto.make_list(tmp_path)
    (tmp_path / "otvety.csv").write_text("foto;goden_do\na.jpg;25.12.2026\nb.HEIC;нет\nc.png;12.2026\n", "utf-8-sig")
    rows = [{"foto": "a.jpg", "srok": "2026-12-26", "ms": 2000, "cent": 0.8}, {"foto": "b.HEIC", "srok": None, "ms": 3000, "cent": 1.0}]
    (tmp_path / "rezultat-claude.jsonl").write_text("\n".join(json.dumps(r) for r in rows), "utf-8")
    capsys.readouterr()
    foto.show(tmp_path)
    text = capsys.readouterr().out
    assert "| срок позже настоящего | 1 |" in text and "| верно отказался | 1 |" in text and "| центов на фото | 0,90 |" in text
    assert "не прочитано 1" in text and "a.jpg: срок позже" in text
