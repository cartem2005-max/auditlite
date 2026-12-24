"""Общее для длинных историй: сеть из N пекарен, инварианты базы, обход ссылок. Тестов здесь нет."""
from html.parser import HTMLParser
from urllib.parse import urlsplit

import pytest

from app import backup, config, db, market
from test_flow import one, rows

SHIFT_PASSWORD = "smena-hleb-3"
CHECKER_PASSWORD = "anna-hleb-2"


def network(new_client, *names, email="a@example.com"):
    """Проверяющий с готовым чек-листом и пекарнями в порядке перечисления."""
    owner = new_client()
    page = owner.post("/signup", data={"company": "Хлеб", "name": "Анна", "email": email, "password": CHECKER_PASSWORD})
    assert page.url.path == "/app/start"
    for name in names:
        add_point(owner, name)
    owner.post("/app/templates/bakery")
    return owner


def add_point(owner, name, password=SHIFT_PASSWORD, tz=""):
    page = owner.post("/app/points", data={"name": name, "password": password, "tz": tz})
    assert page.status_code == 200 and "role=\"alert\"" not in page.text, page.url
    return int(page.url.path.rsplit("/", 1)[1])


def login(new_client, name, password=SHIFT_PASSWORD):
    shift = new_client()
    page = shift.post("/login", data={"email": name, "password": password})
    assert page.url.path == "/my", page.url
    return shift


def tasks(audit_id=None):
    """Задачи в том порядке, в каком их видит пекарня."""
    sql = "SELECT * FROM task_list WHERE (? IS NULL OR audit_id=?) ORDER BY due_at, id"
    return rows(sql, audit_id, audit_id)


def statuses(audit_id=None):
    return [t["status"] for t in tasks(audit_id)]


def point(point_id=1, company=1):
    from app import db, service
    con = db.connect()
    try:
        return next(p for p in service.summary(con, company) if p["id"] == point_id)
    finally:
        con.close()


def screen(company=1):
    from app import db, service
    con = db.connect()
    try:
        return service.summary(con, company)
    finally:
        con.close()


def invariants(con=None, files=True):
    """То, что должно быть правдой после любой истории, какие бы кнопки ни нажимали."""
    broken, mine = [], con is None
    con = con or db.connect()

    def rows(sql):
        return con.execute(sql).fetchall()

    def none(what, sql):
        found = [tuple(r) for r in rows(sql)]
        if found:
            broken.append(f"{what}: {found[:5]}")

    none("задача без пункта или проверки", "SELECT t.id FROM tasks t LEFT JOIN audit_items i ON i.id=t.audit_item_id "
                                           "LEFT JOIN audits a ON a.id=i.audit_id WHERE a.id IS NULL")
    none("задача не к нарушению", "SELECT t.id FROM tasks t JOIN audit_items i ON i.id=t.audit_item_id WHERE i.answer<>'no'")
    none("задача у незаконченной проверки", "SELECT t.id FROM tasks t JOIN audit_items i ON i.id=t.audit_item_id "
                                            "JOIN audits a ON a.id=i.audit_id WHERE a.finished_at IS NULL")
    none("нарушение без задачи", "SELECT i.id FROM audit_items i JOIN audits a ON a.id=i.audit_id LEFT JOIN tasks t ON t.audit_item_id=i.id "
                                 "WHERE a.finished_at IS NOT NULL AND i.answer='no' AND t.id IS NULL")
    none("законченная проверка с пустым пунктом", "SELECT i.id FROM audit_items i JOIN audits a ON a.id=i.audit_id "
                                                  "WHERE a.finished_at IS NOT NULL AND i.answer IS NULL")
    none("принятая или ждущая задача без фото", "SELECT t.id FROM tasks t WHERE t.status IN ('review','closed') "
                                                "AND (SELECT COUNT(*) FROM photos p WHERE p.task_id=t.id) <= t.photos_before_return")
    none("время принятия не сходится со статусом", "SELECT id FROM tasks WHERE (status='closed') <> (closed_at IS NOT NULL)")
    none("задача не отправлена, а уже не open", "SELECT t.id FROM task_list t WHERE t.sent_at IS NULL AND t.status<>'open'")
    none("отправлена незаконченная", "SELECT id FROM audits WHERE sent_at IS NOT NULL AND finished_at IS NULL")
    none("балл вне 0..100", "SELECT id, score FROM audits WHERE score IS NOT NULL AND (score<0 OR score>100)")
    none("чужая компания у задачи", "SELECT t.id FROM tasks t JOIN audit_items i ON i.id=t.audit_item_id JOIN audits a ON a.id=i.audit_id "
                                    "JOIN points p ON p.id=t.point_id WHERE t.company_id<>a.company_id OR p.company_id<>a.company_id OR t.point_id<>a.point_id")
    none("чужая компания у проверки", "SELECT a.id FROM audits a JOIN points p ON p.id=a.point_id WHERE a.company_id<>p.company_id")
    none("чужая компания у входа пекарни", "SELECT p.id FROM points p JOIN users u ON u.id=p.user_id WHERE u.company_id<>p.company_id")
    none("чужая компания у фото", "SELECT p.id FROM photos p LEFT JOIN audit_items i ON i.id=p.audit_item_id LEFT JOIN tasks t ON t.id=p.task_id "
                                  "LEFT JOIN audits a ON a.id=i.audit_id WHERE (a.id IS NOT NULL AND a.company_id<>p.company_id) "
                                  "OR (t.id IS NOT NULL AND t.company_id<>p.company_id) OR (p.audit_item_id IS NULL AND p.task_id IS NULL)")
    none("две незаконченные на пекарню", "SELECT point_id FROM audits WHERE finished_at IS NULL GROUP BY point_id HAVING COUNT(*)>1")
    none("балл не сходится с отметками", "SELECT a.id, a.score FROM audits a WHERE a.finished_at IS NOT NULL AND a.score IS NOT "
                                         "(SELECT CASE WHEN SUM(answer IN ('yes','no'))>0 THEN MAX(0, 100-SUM(CASE WHEN answer='no' THEN points ELSE 0 END)) END "
                                         "FROM audit_items WHERE audit_id=a.id)")
    for p in rows("SELECT filename FROM photos WHERE filename NOT LIKE 'net-fajla-%'") if files else ():
        if not (config.DATA_DIR / "photos" / p["filename"]).exists():
            broken.append(f"в базе есть фото, а файла нет: {p['filename']}")
    if mine:
        con.close()
    assert not broken, "\n".join(broken)


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.links, self.forms, self.lang, self.viewport, self.title, self.words = [], [], "", "", "", []
        self._in = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html":
            self.lang = a.get("lang", "")
        if tag == "meta" and a.get("name") == "viewport":
            self.viewport = a.get("content", "")
        if tag in ("a", "link") and a.get("href") and a.get("rel") != "preconnect":
            self.links.append(a["href"])
        if tag in ("img", "script") and a.get("src"):
            self.links.append(a["src"])
        if tag == "form":
            self.forms.append((a.get("method", "get").lower(), a.get("action")))
        if tag in ("button", "input") and a.get("formaction"):
            self.forms.append(("post", a["formaction"]))
        for name in ("placeholder", "alt", "aria-label", "content"):
            if a.get(name):
                self.words.append(a[name])
        if tag in ("title", "script", "style"):
            self._in.append(tag)

    def handle_endtag(self, tag):
        if self._in and self._in[-1] == tag:
            self._in.pop()

    def handle_data(self, data):
        if self._in[-1:] == ["title"]:
            self.title += data
        if not self._in or self._in[-1] == "title":
            self.words.append(data)


def crawl(client, start, base=""):
    """Идём по всем своим ссылкам, как человек, который тыкает всё подряд. Возвращает посещённые страницы и битые ссылки."""
    queue, seen, pages, broken, forms = list(start), set(), {}, [], []
    while queue:
        link = queue.pop(0)
        if link in seen:
            continue
        seen.add(link)
        answer = client.get(link)
        if answer.status_code != 200:
            broken.append((link, answer.status_code))
            continue
        if not answer.headers["content-type"].startswith("text/html"):
            continue
        page = Page(answer.text)
        pages[link] = page
        forms += [(link, method, action) for method, action in page.forms]
        for href in page.links:
            parts = urlsplit(href)
            if parts.scheme or parts.netloc or not parts.path:
                continue
            if base and not parts.path.startswith(base + "/"):
                broken.append((f"{link} -> {href}", "мимо BASE_PATH"))
                continue
            queue.append(parts.path + (f"?{parts.query}" if parts.query else ""))
    return pages, broken, forms


def has_post(routes, path, base=""):
    """Есть ли у сервиса обработчик кнопки с таким адресом. routes это main.web.routes, они без BASE_PATH."""
    path = path.removeprefix(base)
    return any("POST" in route.methods and route.path_regex.match(path) for route in routes)


@pytest.fixture(autouse=True)
def no_background(monkeypatch):
    """Ночная копия базы и почтальон заявок историям не нужны, а время на каждом запуске тратят."""
    monkeypatch.setattr(backup, "every_day", lambda stop: None)
    monkeypatch.setattr(market, "postman", lambda stop: None)
