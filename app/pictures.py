"""Рисунок на карточке подбирается по словам вопроса: чек-листы бывают свои, а картинка нужна любому."""
_WORDS = (
    ("old", ("вчераш",)), ("raw", ("сыро",)), ("label", ("этикет", "контейнер", "маркиров")), ("case", ("витрин", "ценник")),
    ("sink", ("мыло", "раковин", "рук")), ("apron", ("форм", "волос", "фартук")), ("flour", ("мук", "сахар", "мешк")),
    ("oven", ("печ", "цех")), ("table", ("зал", "стол", "пол ")),
)


def picture(question: str, kind: str) -> str:
    if kind == "expiry":
        return "carton"
    text = question.lower() + " "
    return next((name for name, words in _WORDS if any(w in text for w in words)), "check")
