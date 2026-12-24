"""Случайные действия двух людей: триста шагов подряд, после каждого нет ошибки сервиса и база цела."""
import random

import pytest

from app import catalog, db
from helpers import clock, image, quick_disk, quick_passwords, upload, fill  # noqa: F401
from stories import no_background, invariants, network  # noqa: F401
from test_flow import one, rows

PICTURE = image(size=(16, 16))


class World:
    def __init__(self, new_client, clock, seed):
        self.rng, self.clock = random.Random(seed), clock
        self.owner = network(new_client, "Лесная", "Мира")
        self.shift = new_client()
        self.passwords = {1: "smena-hleb-3", 2: "smena-hleb-3"}
        self.checker_password = "anna-hleb-2"
        self.seen = ["/app", "/my"]
        self.log = []

    def pick(self, sql):
        found = rows(sql)
        return self.rng.choice(found) if found else None

    def call(self, client, method, path, **kw):
        answer = client.request(method, path, follow_redirects=False, **kw)
        self.log.append(f"{method} {path} {answer.status_code}")
        assert answer.status_code < 500, "\n".join(self.log[-12:])
        if method == "GET":
            self.seen.append(path)
        elif self.rng.random() < .1 and "location" in answer.headers:  # иногда смотрим и страницу, куда отправили
            after = client.get(answer.headers["location"])
            assert after.status_code < 500, "\n".join(self.log[-12:] + [answer.headers["location"]])
        return answer

    def post(self, client, path, **kw):
        return self.call(client, "POST", path, **kw)

    def photo(self):
        return upload(PICTURE)

    def open_item(self):
        return self.pick("SELECT i.audit_id a, i.pos p, i.kind, i.id FROM audit_items i JOIN audits a ON a.id=i.audit_id "
                         "WHERE a.finished_at IS NULL")

    def item(self):
        """Чаще незаконченный пункт, иногда любой: старая вкладка."""
        return (self.rng.random() < .9 and self.open_item()) or self.pick("SELECT audit_id a, pos p, kind, id FROM audit_items")

    def task(self, where="1"):
        chosen = self.rng.random() < .85 and self.pick(f"SELECT * FROM task_list WHERE {where}")
        return chosen or self.pick("SELECT * FROM task_list")

    # --- проверяющий ---

    def start(self):
        self.post(self.owner, "/app/audits", data={"point_id": self.rng.choice((1, 2, 2, 9)), "template_id": 1})

    def answer(self):
        if item := self.item():
            data = {"answer": self.rng.choice(("yes", "yes", "no", "no", "na", "может")), "comment": "заметка",
                    "due_at": self.rng.choice(("", "", "2026-12-25T10:00", "2020-01-01T10:00", "потом"))}
            self.post(self.owner, f"/app/audits/{item['a']}/{item['p']}", data=data,
                      **({"files": self.photo()} if self.rng.random() < .2 else {}))

    def item_photo(self):
        if item := self.item():
            self.post(self.owner, f"/app/audits/{item['a']}/{item['p']}/photo", files=self.photo())

    def drop_photo(self):
        if photo := self.pick("SELECT p.id, i.audit_id a, i.pos p FROM photos p JOIN audit_items i ON i.id=p.audit_item_id"):
            self.post(self.owner, f"/app/audits/{photo['a']}/{photo['p']}/photo/{photo['id']}/delete")

    def date(self):
        if item := self.pick("SELECT audit_id a, pos p FROM audit_items WHERE kind='expiry'"):
            self.post(self.owner, f"/app/audits/{item['a']}/{item['p']}/expiry",
                      data={"product": "Молоко", "use_by": self.rng.choice(("2026-12-20", "2026-12-24", "2027-02-01", "1990-01-01", ""))})

    def drop_date(self):
        if read := self.pick("SELECT r.id, i.audit_id a, i.pos p FROM expiry_reads r JOIN audit_items i ON i.id=r.audit_item_id"):
            self.post(self.owner, f"/app/audits/{read['a']}/{read['p']}/expiry/{read['id']}/delete")

    def rush(self):
        """Проверяющий быстро прощёлкал остальное."""
        if audit := self.pick("SELECT id FROM audits WHERE finished_at IS NULL"):
            fill(audit["id"], no=set(self.rng.sample(range(1, 21), 3)) - {4, 7})
            self.post(self.owner, f"/app/audits/{audit['id']}/finish")

    def finish(self):
        if audit := self.pick("SELECT id FROM audits"):
            self.post(self.owner, f"/app/audits/{audit['id']}/finish")

    def send(self):
        if audit := self.pick("SELECT id FROM audits WHERE sent_at IS NULL") or self.pick("SELECT id FROM audits"):
            self.post(self.owner, f"/app/audits/{audit['id']}/send")

    def delete(self):
        if audit := self.pick("SELECT id FROM audits"):
            self.post(self.owner, f"/app/audits/{audit['id']}/delete")

    def accept(self):
        if task := self.task("status='review'"):
            photo = one("SELECT MAX(id) FROM photos WHERE task_id=?", task["id"])[0] or 0
            self.post(self.owner, f"/app/tasks/{task['id']}/accept", data={"photo": self.rng.choice((photo, photo, 0, 1))})

    def reopen(self):
        if task := self.task("status<>'open'"):
            self.post(self.owner, f"/app/tasks/{task['id']}/reopen", data={"comment": self.rng.choice(("переделать", "переделать", " "))})

    def new_link(self):
        if audit := self.pick("SELECT id FROM audits WHERE finished_at IS NOT NULL"):
            self.post(self.owner, f"/app/audits/{audit['id']}/link")

    def checklist(self):
        action = self.rng.choice(("add", "delete", "save", "save", "discard", "feature", "reset"))
        if action == "add":
            self.post(self.owner, "/app/checklist/items/new",
                      data={"question": f"Свой {self.rng.randrange(30)}", "section": "Цех", "points": self.rng.choice((3, 10, 25, 7))})
        elif action == "delete":
            if item := self.pick("SELECT id FROM template_items"):
                self.post(self.owner, f"/app/checklist/items/{item['id']}/delete")
        elif action == "feature":
            self.post(self.owner, f"/app/checklist/features/{self.rng.choice(list(catalog.BY_KEY))}", data={"has": self.rng.choice((0, 1))})
        else:
            self.post(self.owner, f"/app/checklist/{action}")

    # --- пароли, пекарня, время ---

    def checker_password_change(self):
        new = f"bulka-svezhaya-{self.rng.randrange(100)}"
        page = self.post(self.owner, "/app/me/password", data={"current": self.checker_password, "password": new})
        if "done=1" in page.headers.get("location", ""):
            self.checker_password = new

    def point_password(self):
        n = self.rng.choice((1, 2))
        new = f"smena-bulka-{self.rng.randrange(100)}"
        page = self.post(self.owner, f"/app/points/{n}/password", data={"password": new})
        if page.headers.get("location") == f"/app/points/{n}" and "said=" not in page.headers.get("set-cookie", ""):
            self.passwords[n] = new

    def shift_login(self):
        n = self.rng.choice((1, 2))
        self.post(self.shift, "/logout")
        page = self.post(self.shift, "/login", data={"email": ("lesnaya", "mira")[n - 1], "password": self.passwords[n]})
        assert page.headers.get("location") == "/my" or page.status_code == 429, "\n".join(self.log[-12:])

    def fix(self):
        if task := self.task("status<>'closed' AND sent_at IS NOT NULL"):
            self.post(self.shift, f"/my/tasks/{task['id']}", files=self.photo())

    def old_page(self):
        who = self.rng.choice((self.owner, self.shift))
        live = []
        if item := self.item():
            live.append(f"/app/audits/{item['a']}/{item['p']}")
        if task := self.task():
            live += [f"/app/tasks/{task['id']}", f"/my/tasks/{task['id']}", f"/my/audits/{task['audit_id']}", f"/app/audits/{task['audit_id']}/review"]
        if audit := self.pick("SELECT id, report_token, point_id FROM audits"):
            live += [f"/app/audits/{audit['id']}/result", f"/app/audits/{audit['id']}/finish", f"/r/{audit['report_token']}", f"/app/points/{audit['point_id']}"]
        self.call(who, "GET", self.rng.choice(live + ["/app/checklist"] if self.rng.random() < .7 else self.seen))

    def time(self):
        from datetime import timedelta
        self.clock.utc += timedelta(hours=self.rng.choice((1, 3, 13, 26)))

    def relogin(self):
        if self.owner.get("/app", follow_redirects=False).headers.get("location") in ("/login", "/my"):
            self.post(self.owner, "/logout")
            self.post(self.owner, "/login", data={"email": "a@example.com", "password": self.checker_password})


ACTIONS = {"start": 6, "answer": 16, "item_photo": 4, "drop_photo": 2, "date": 4, "drop_date": 2, "rush": 5, "finish": 3, "send": 6,
           "delete": 1, "accept": 9, "reopen": 6, "new_link": 2, "checklist": 4, "checker_password_change": 1, "point_password": 1,
           "shift_login": 4, "fix": 14, "old_page": 9, "time": 3}


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_three_hundred_random_steps(new_client, clock, seed):
    world = World(new_client, clock, seed)
    world.shift_login()
    look = db.connect()  # одно соединение на все проверки базы: открывать новое триста раз долго
    for step in range(300):
        name = world.rng.choices(list(ACTIONS), weights=list(ACTIONS.values()))[0]
        getattr(world, name)()
        world.log.append(f"шаг {step}: {name}")
        if name in ("checker_password_change", "old_page"):
            world.relogin()
        try:
            invariants(look, files=step % 10 == 9 or step == 299)
        except AssertionError as error:
            raise AssertionError(f"зерно {seed}, шаг {step} ({name}): {error}\n" + "\n".join(world.log[-10:])) from error
    look.close()
    # история не должна быть пустой: дошли хотя бы до задач и ответов пекарни
    assert one("SELECT COUNT(*) FROM tasks")[0] and one("SELECT COUNT(*) FROM photos WHERE task_id IS NOT NULL")[0]
