from pathlib import Path

from app.bakery import CHECKLIST
from app.pictures import picture


def test_every_card_has_a_picture():
    names = [picture(i["question"], i["kind"]) for i in CHECKLIST] + [picture("Что-то своё", "plain")]
    assert names[-1] == "check" and "check" not in names[:-1]
    assert all((Path("app/static/pics") / f"{n}.svg").is_file() for n in names)
