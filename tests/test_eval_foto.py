"""Замер сам должен считать верно, иначе его цифрам нечего верить."""
import importlib.util
import json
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
