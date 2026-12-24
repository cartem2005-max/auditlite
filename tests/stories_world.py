"""Мир для обхода сайта: есть всё, что может быть на страницах. Работает и в корне, и под BASE_PATH. Тестов здесь нет."""
from app import db
from helpers import fill, image, upload


def build(owner, shift, base=""):
    def post(who, path, **kw):
        page = who.post(base + path, **kw)
        assert page.status_code == 200, (path, page.status_code)
        return page

    photo = upload(image())
    post(owner, "/signup", data={"company": "Хлеб", "name": "Анна", "email": "a@example.com", "password": "anna-hleb-2"})
    for name in ("Лесная", "Мира"):
        post(owner, "/app/points", data={"name": name, "password": "smena-hleb-3"})
    post(owner, "/app/templates/bakery")
    for point_id, audit_id in ((1, 1), (1, 2), (2, 3)):
        post(owner, "/app/audits", data={"point_id": point_id, "template_id": 1})
        if audit_id == 3:
            break  # третью бросили на середине
        for pos in (2, 4, 7, 8, 9):  # пункты, где фото обязательно
            post(owner, f"/app/audits/{audit_id}/{pos}/photo", files=photo)
        fill(audit_id, no=(6, 11))
        con = db.connect()
        con.execute("DELETE FROM photos WHERE filename LIKE 'net-fajla-%'")  # файлов за ними нет, страницы показали бы дырку
        con.commit()
        con.close()
        post(owner, f"/app/audits/{audit_id}/finish")
    post(owner, "/app/audits/1/send")
    post(shift, "/login", data={"email": "lesnaya", "password": "smena-hleb-3"})
    post(shift, "/my/tasks/1", files=photo)
    post(owner, "/app/checklist/items/new", data={"question": "Свой пункт", "section": "Зал", "points": 10})
    post(owner, "/app/audits/3/7/photo", files=photo)
    con = db.connect()
    token = con.execute("SELECT report_token FROM audits WHERE id=1").fetchone()[0]
    con.close()
    return {
        "guest": ["/", "/enter", "/login", "/login?as=staff", "/login?as=checker", "/signup", "/request", "/privacy", f"/r/{token}"],
        "checker": ["/app", "/app/me", "/app/start", "/app/checklist", "/app/checklist/about", "/app/checklist/items/new",
                    "/app/audits/1/result", "/app/audits/2/result", "/app/audits/3/1", "/app/audits/3/7", "/app/audits/3/finish"],
        "staff": ["/my", "/my/audits/1", "/my/tasks/2"],
    }


def look_around(web, owner, shift, guest, base=""):
    """Обходит всё за трёх людей. Возвращает страницы по адресам и список того, что сломано."""
    import re

    from stories import crawl, has_post

    starts = build(owner, shift, base)
    everything, broken = {}, []
    for who, client in (("guest", guest), ("checker", owner), ("staff", shift)):
        pages, bad, forms = crawl(client, [base + p for p in starts[who]], base)
        everything.update({(who, link): page for link, page in pages.items()})
        broken += [(who, *b) for b in bad]
        for link, method, action in forms:
            target = (action or link).split("?")[0]
            if method == "post" and not has_post(web.routes, target, base):
                broken.append((who, link, f"кнопка ведёт в никуда: {target}"))
            if base and action and not action.startswith(base + "/"):
                broken.append((who, link, f"кнопка мимо BASE_PATH: {action}"))
    for sheet in ("style.css", "site.css", "intro.css", "motion.css"):
        answer = guest.get(f"{base}/static/{sheet}")
        if answer.status_code != 200:
            broken.append(("guest", sheet, answer.status_code))
        for ref in re.findall(r"url\(['\"]?([^)'\"]+)", answer.text):
            if ref.startswith(("data:", "#", "http")):
                continue
            path = ref.split("?")[0].split("#")[0]
            full = path if path.startswith("/") else f"{base}/static/{path}"
            if guest.get(full).status_code != 200:
                broken.append(("guest", sheet, ref))
    return everything, broken
