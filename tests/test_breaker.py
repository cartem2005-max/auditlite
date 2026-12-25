"""25.12 отдельный агент ломал починки. Здесь всё, что у него сломалось: два телефона на одном пункте, старые страницы, чужие даты."""
import re
from datetime import date, timedelta

import pytest

from app import catalog, checklist, db, reader, service
from helpers import clock, fill, image, owner_of, quick_disk, quick_passwords, shift_of, start, upload  # noqa: F401
from test_ai_flow import at_date  # noqa: F401
from test_flow import one, rows, write
from test_reader import reading

HERE = "/app/audits/1/4"  # пункт про срок, сейчас 23.12.2026, 12:00


def answer(pos=4):
    return one("SELECT answer FROM audit_items WHERE pos=?", pos)[0]


def got(**fields):
    return reader.to_result(reading(status="found", **fields)).status


def shoot(owner, here=HERE):
    owner.post(here + "/photo", files=upload(image()))


def type_date(owner, product, day, clock_on_pack=""):
    return owner.post(HERE + "/expiry", data={"product": product, "use_by": day, "use_by_time": clock_on_pack})


def finish_and_send(owner, no=()):
    fill(1, no=no)
    owner.post("/app/audits/1/finish")
    owner.post("/app/audits/1/send")


# --- 1. вторая дата к тому же фото молча пропадает (появилось после починки повтора) ---

def hidden(page, button):
    """Скрытые поля той формы, где стоит эта кнопка: отправляем ровно то, что отправил бы браузер."""
    form = next(f for f in re.findall(r"<form.*?</form>", page, re.S) if button in f)
    return dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', form))


def test_two_phones_expired_product_is_not_lost(new_client, clock):
    """Двое снимают продукты в одном пункте. Молоко свежее, сливки просрочены. Дата сливок исчезает, в проверке «Да» и 100 баллов."""
    first = owner_of(new_client)
    start(first)
    second = new_client()
    second.post("/login", data={"email": "a@example.com", "password": "anna-hleb-2"})
    milk = first.post(HERE + "/photo", files=upload(image())).text  # у первого открыта форма с фото молока
    cream = second.post(HERE + "/photo", files=upload(image())).text
    first.post(HERE + "/expiry", data={"product": "Молоко", "use_by": "2027-01-10", **hidden(milk, "Проверить срок")})
    second.post(HERE + "/expiry", data={"product": "Сливки", "use_by": "2026-12-20", **hidden(cream, "Проверить срок")})
    assert one("SELECT 1 FROM expiry_reads WHERE product='Сливки' AND state='expired'") and answer() == "no"


def test_every_photographed_product_needs_a_date(new_client, clock):
    """Первый снял сливки и отвлёкся, второй снял молоко и ввёл дату. Сервис спрашивает дату только у последнего фото, про сливки не вспомнит никто."""
    owner = owner_of(new_client)
    start(owner)
    shoot(owner)
    shoot(owner)
    type_date(owner, "Молоко", "2027-01-10")
    fill(1)
    assert "не введена дата" in owner.post("/app/audits/1/finish").text


def test_corrected_date_is_not_silently_dropped(new_client, clock):
    """Промахнулся годом, форма ещё открыта на втором телефоне, там дату ввели верно."""
    owner = owner_of(new_client)
    start(owner)
    shoot(owner)
    type_date(owner, "Сливки", "2027-12-20")
    page = type_date(owner, "Сливки", "2026-12-20")
    assert answer() == "no" or 'role="alert"' in page.text


def test_person_beats_the_ai_that_was_a_second_faster(at_date, monkeypatch):
    """Пока ИИ читал, человек перезагрузил страницу и набрал дату сам. ИИ записал свою раньше, дата человека исчезла без слова."""
    owner, _, _ = at_date

    def slow(_):
        assert 'name="use_by"' in owner.get(HERE).text  # форма для человека уже открыта
        return reader.to_result(reading(status="found", raw_text="годен до 20.01.27", use_by_date="2027-01-20"))

    monkeypatch.setattr(reader, "read", slow)
    owner.post(HERE + "/read")
    page = type_date(owner, "Сливки", "2026-12-20")
    assert one("SELECT 1 FROM expiry_reads WHERE use_by LIKE '2026-12-20%'") or 'role="alert"' in page.text


# --- 2. дата от ИИ: чужая проходит ---

@pytest.mark.parametrize("printed, day", [
    ("26.12.25", "2026-12-25"),  # просрочено год назад, а выйдет «осталось 2 дня». С «годен до» впереди это уже ловится
    ("26.12.25 14:00", "2026-12-25"),
    ("05.01.27", "2027-05-01"),  # вместо января май
    ("EXP 05.01.27", "2027-05-01"),
])
def test_date_without_russian_words_is_day_month_year(printed, day):
    assert got(raw_text=printed, use_by_date=day) == "unreadable"


@pytest.mark.parametrize("printed, day", [
    ("изготовлено/годен до 20.12.26/30.12.26", "2030-12-26"),  # 12.26 от первой даты и 30 от второй
    ("изготовлено\nгоден до\n26.12.26\n30.12.26", "2030-12-26"),
    ("изг. 20.12.26 30 суток", "2030-12-26"),  # срок хранения сошёл за год
])
def test_date_is_not_glued_from_two_neighbours(printed, day):
    assert got(raw_text=printed, use_by_date=day) == "unreadable"


@pytest.mark.parametrize("invented", ["12:00", "21:00", "21:12", "12:26"])
def test_hours_are_not_taken_from_the_date(invented):
    assert got(raw_text="годен до 21.12.26 10:00", use_by_date="2026-12-21", use_by_time=invented) == "unreadable"


def test_wrong_hour_does_not_make_expired_fresh(at_date):
    """Пирожное до 10:00, сейчас полдень. ИИ отдал 23:00, цифра 23 нашлась в самой дате."""
    _, read, _ = at_date
    assert "Годен сегодня до 23:00" not in read(raw_text="годен до 23.12.26 10:00", use_by_date="2026-12-23", use_by_time="23:00").text


def test_lost_hour_does_not_make_expired_fresh(at_date):
    """ИИ потерял время целиком. У ручного ввода это починили, у ИИ осталось. Спорит с тестом, где «годен до 22.12 14:00» без времени проходит."""
    _, read, _ = at_date
    assert "Годен до конца дня" not in read(raw_text="годен до 23.12.26 10:00", use_by_date="2026-12-23").text


@pytest.mark.parametrize("life", ["не более 3-х суток", "3х суток", "3 (трое) суток", "срок хранения, сут: 3", ""])
def test_shelf_life_not_on_the_pack_is_dropped(life):
    assert got(raw_text=f"изг. 20.12.26 {life}", made_date="2026-12-20", shelf_life_value=30, shelf_life_unit="days") == "unreadable"


# --- 3. дата от ИИ: верную отбрасывает ---

@pytest.mark.parametrize("fields", [
    dict(raw_text="годен до 25.12 18-00", use_by_date="12-25", use_by_time="18:00"),
    dict(raw_text="годен до 25.12 18.00", use_by_date="12-25", use_by_time="18:00"),
    dict(raw_text="годен до 25.12 18 ч", use_by_date="12-25", use_by_time="18:00"),
    dict(raw_text="изготовлен-годен 20.12-25.12", use_by_date="12-25"),
    dict(raw_text="изг. 09:30 20.12, 72 ч", made_date="12-20", made_time="09:30", shelf_life_value=72, shelf_life_unit="hours"),
    dict(raw_text="изг. 20.12.26 годен 5-ти суток", made_date="2026-12-20", shelf_life_value=5, shelf_life_unit="days"),
    dict(raw_text="изг. 20.12.26, 1,5 года", made_date="2026-12-20", shelf_life_value=18, shelf_life_unit="months"),
    dict(raw_text="годен до «25» декабря 2026", use_by_date="2026-12-25"),
    dict(raw_text="годен до 25·12·26", use_by_date="2026-12-25"),
    dict(raw_text="годен до 25.12.26 14 ч 30 мин", use_by_date="2026-12-25", use_by_time="14:30"),
], ids=["18-00", "18.00", "18 ч", "20.12-25.12", "72 ч без года", "годен 5-ти", "1,5 года", "кавычки", "точка посередине", "14 ч 30 мин"])
def test_right_reading_is_kept(fields):
    assert got(**fields) == "found"


# --- 4. время руками ---

def test_time_with_a_dash_is_a_message_not_a_crash(new_client, clock):
    """Старый Safari показывает вместо выбора времени обычное поле. «10-00» роняет сервис: TypeError, у человека ошибка 500."""
    owner = owner_of(new_client)
    start(owner)
    shoot(owner)
    assert "проверьте" in type_date(owner, "Эклер", "2026-12-24", "10-00").text


# --- 5. фото для пекарни ---

def photos_of_task(new_client):
    page = shift_of(new_client).get("/my/tasks/1").text
    return [r["filename"] in page for r in rows("SELECT p.filename FROM photos p JOIN audit_items i ON i.id=p.audit_item_id "
                                                "JOIN tasks t ON t.audit_item_id=i.id ORDER BY p.id")], page


def test_fresh_milk_is_not_shown_when_photo_of_the_cream_is_gone(new_client, clock):
    """Страница с «Без этого фото» осталась открыта на втором телефоне: фото сливок удалили уже после ввода даты."""
    owner = owner_of(new_client)
    start(owner)
    for product, day in (("Молоко", "2027-01-10"), ("Сливки", "2026-12-20")):
        shoot(owner)
        type_date(owner, product, day)
    owner.post(f"{HERE}/photo/{one('SELECT MAX(id) FROM photos')[0]}/delete")
    finish_and_send(owner, no=(4,))
    shown, page = photos_of_task(new_client)
    assert "Сливки: просрочено" in page and shown == [False]


def test_one_photo_is_shown_once_in_the_old_base(new_client, clock):
    """До починки одна отправка дважды давала два продукта на одном фото. В базе такие остались."""
    owner = owner_of(new_client)
    start(owner)
    shoot(owner)
    type_date(owner, "Сливки", "2026-12-20")
    write("INSERT INTO expiry_reads(audit_item_id,photo_id,product,source,use_by,state,verdict,created_at) "
          "SELECT audit_item_id,photo_id,product,source,use_by,state,verdict,created_at FROM expiry_reads")
    finish_and_send(owner, no=(4,))
    assert photos_of_task(new_client)[1].count("Фото до") == 1


def test_bakery_sees_the_violation_not_the_earlier_clean_photo(new_client, clock):
    """Сначала «Да» с фото порядка, потом вернулся, нажал «Нет» и снял нарушение. Пекарне уходит снимок порядка."""
    owner = owner_of(new_client)
    start(owner)
    pos = one("SELECT pos FROM audit_items WHERE need_photo=1 AND kind='plain'")[0]
    owner.post(f"/app/audits/1/{pos}", data={"answer": "yes"}, files=upload(image()))
    owner.post(f"/app/audits/1/{pos}", data={"answer": "no", "due_at": "2026-12-24T20:00"}, files=upload(image()))
    finish_and_send(owner, no=(pos,))
    assert photos_of_task(new_client)[0][-1]


# --- 6. «Верно» относится к той дате, которую человек видел ---

def test_old_page_does_not_confirm_a_new_ai_date(at_date, picture):
    """На втором телефоне открыт первый продукт. На первом ИИ уже прочитал второй. «Верно» со второго подтверждает оба."""
    owner, read, _ = at_date
    fill(1)
    read(raw_text="годен до 20.01.27", use_by_date="2027-01-20", product="Молоко")
    old = owner.get(HERE).text
    owner.post(HERE + "/photo", files=picture)
    read(raw_text="годен до 25.12.26", use_by_date="2026-12-25", product="Сливки")
    owner.post(HERE, data=hidden(old, "Верно, дальше"))
    assert answer() is None


# --- 7. свой пункт ---

def draft_item(con, key):
    return con.execute("SELECT i.* FROM template_items i JOIN templates t ON t.id=i.template_id WHERE t.status='draft' AND i.key=?", (key,)).fetchone()


@pytest.fixture
def returned(new_client):
    """Пункт особенности переписали и вернули слово в слово."""
    owner_of(new_client)
    con, feature = db.connect(), catalog.BY_KEY["classes"]
    checklist.set_feature(con, 1, feature.key, True)
    item = feature.items[0]
    row = draft_item(con, item.key)
    for text in ("Гости довольны", item.question):
        checklist.save_item(con, 1, checklist.item_of(con, 1, row["id"]), text, row["section"], row["points"], bool(row["need_photo"]), False)
    yield con, item, feature
    con.rollback()
    con.close()


def test_returned_question_gets_its_task_back(returned):
    con, item, _ = returned
    assert draft_item(con, item.key)["task_title"] == item.row()["task_title"]


def test_returned_question_leaves_with_its_feature(returned):
    con, item, feature = returned
    checklist.set_feature(con, 1, feature.key, False)
    assert draft_item(con, item.key) is None


@pytest.mark.parametrize("question, title", [("В зале чисто", "Не выполнено: в зале чисто"), ("У входа горит вывеска", "Не выполнено: у входа горит вывеска"),
                                             ("С пола убрано", "Не выполнено: с пола убрано"), ("Wi-Fi работает", "Не выполнено: Wi-Fi работает")])
def test_order_from_a_question_reads_like_the_others(question, title):
    assert checklist.to_do(question) == title


# --- перебор: каждый день двух лет в обычных видах печати ---

@pytest.mark.parametrize("view", ["годен до {:%d.%m.%y}", "{:%d.%m.%y}", "ГОДЕН ДО {:%d.%m.%Y}г.", "годен до {:%d%m%y}", "до {:%d.%m.%y} 14:00", "изг. 20.12.24 05:30 годен {:%d.%m.%y} 05:30"])
def test_every_day_of_two_years(view):
    for n in range(730):
        day = date(2026, 1, 1) + timedelta(n)
        found = reader.dates(view.format(day))
        strange = {f"{day:%Y-%d-%m}", f"20{day:%d-%m-%y}"} - {day.isoformat()}  # день и месяц местами, год прочитан как день
        assert day.isoformat() in found and not strange & found, view.format(day)
