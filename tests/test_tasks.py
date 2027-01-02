import io

import docx
import pytest
from PIL import Image
from test_app import BRIEF, hosted  # noqa: F401
from test_library import add, new_matter

from lawclerk.store import SqliteStore
from lawclerk.thumbnail import first_page


def new_task(client, matter, name=""):
    return client.post(f"/api/matters/{matter}/tasks", json={"name": name}).json()["task"]


def put_in(client, place, name="brief.txt"):
    sent = client.post("/api/documents", files={"file": (name, BRIEF.encode())}, data={"place": place})
    assert sent.status_code == 200, sent.text
    return sent.json()["id"]


def opened(client, path):
    return client.get(path, follow_redirects=False).headers["location"]


def test_the_menu_shows_the_documents_of_the_open_task(client):
    matter = new_matter(client, "Johnson Crackers")["matter"]
    motion, reply = new_task(client, matter, "Summary judgment"), new_task(client, matter, "Reply")
    first = put_in(client, f"{matter}/{motion}", "opening.txt")
    second = put_in(client, f"{matter}/{reply}", "reply.txt")
    html = client.get(f"/documents/{first}").text
    menu = html[html.index('<nav class="menu"') : html.index("</nav>", html.index('<nav class="menu"'))]
    assert f'<a href="/documents/{first}" aria-current="true">' in menu
    assert f"/documents/{second}" not in menu
    assert "No task yet" not in menu
    assert opened(client, f"/open/tasks/{motion}") == f"/documents/{first}"
    assert opened(client, f"/open/matters/{matter}") == f"/documents/{second}"


def test_documents_from_before_tasks_show_under_no_task_and_can_be_moved(client, config):
    matter = new_matter(client, "Acme")["matter"]
    document = add(client, matter)
    store = SqliteStore(config.data_dir / "test.db")
    old = store.get_item("documents", document)
    del old["task"]
    store.save_item("documents", document, old)

    html = client.get(f"/documents/{document}").text
    assert "<span>No task yet</span>" in html and f"/documents/{document}/thumbnail" in html
    task = new_task(client, matter, "Motion")
    assert opened(client, f"/open/matters/{matter}?task=none") == f"/documents/{document}"
    assert client.put(f"/api/documents/{document}", json={"matter": f"{matter}/{task}"}).status_code == 200
    assert opened(client, f"/open/tasks/{task}") == f"/documents/{document}"


def test_deleting_a_task_keeps_its_documents(client):
    matter = new_matter(client, "Acme")["matter"]
    task = new_task(client, matter)
    document = put_in(client, f"{matter}/{task}")
    assert client.delete(f"/api/tasks/{task}").status_code == 200
    assert client.get(f"/tasks/{task}").status_code == 404
    assert opened(client, f"/open/matters/{matter}?task=none") == f"/documents/{document}"


def test_a_place_must_be_real(client):
    matter, other = new_matter(client, "A")["matter"], new_matter(client, "B")["matter"]
    task = new_task(client, matter)
    document = put_in(client, "")
    assert client.put(f"/api/documents/{document}", json={"matter": f"{other}/{task}"}).status_code == 400
    assert client.put(f"/api/documents/{document}", json={"matter": f"{other}/nope"}).status_code == 404
    assert opened(client, "/unfiled") == f"/documents/{document}"


def test_a_brief_can_be_checked_into_a_task(client):
    matter = new_matter(client, "Acme")["matter"]
    task = new_task(client, matter)
    sent = client.post(
        "/api/checks", files={"file": ("b.txt", BRIEF.encode())}, data={"matter": f"{matter}/{task}"}
    ).json()
    assert opened(client, f"/open/tasks/{task}") == f"/documents/{sent['document']}"


def test_every_page_has_the_menu_even_when_empty(client):
    made = new_matter(client, "Acme")
    task = new_task(client, made["matter"], "Motion")
    pages = ["/", "/check", "/settings", "/unfiled", f"/matters/{made['matter']}", f"/tasks/{task}"]
    for path in [*pages, f"/open/clients/{made['id']}", f"/open/tasks/{task}", f"/matters/{made['matter']}?task=none"]:
        found = client.get(path)
        assert found.status_code == 200 and 'class="menu"' in found.text, path


def test_tasks_and_thumbnails_are_private(hosted):  # noqa: F811
    a, b = hosted(), hosted()
    a.post("/api/sign-in", json={"credential": "a"})
    b.post("/api/sign-in", json={"credential": "b"})
    matter = new_matter(a, "Acme")["matter"]
    task = new_task(a, matter, "Secret motion")
    document = put_in(a, f"{matter}/{task}")
    for path in (
        f"/tasks/{task}",
        f"/open/tasks/{task}",
        f"/open/matters/{matter}",
        f"/documents/{document}/thumbnail",
    ):
        assert b.get(path).status_code == 404, path
    assert b.put(f"/api/tasks/{task}", json={"name": "x"}).status_code == 404
    assert b.post(f"/api/matters/{matter}/tasks", json={"name": "x"}).status_code == 404
    sent = b.post("/api/documents", files={"file": ("b.txt", b"words")}, data={"place": f"{matter}/{task}"})
    assert sent.status_code == 404
    assert "Secret motion" not in b.get("/check").text


def test_a_thumbnail_is_kept_and_deleted_with_its_document(client, config):
    document = put_in(client, "")
    found = client.get(f"/documents/{document}/thumbnail")
    assert found.headers["content-type"] == "image/png"
    saved = config.data_dir / "documents" / f"{document}.png"
    assert saved.read_bytes() == found.content
    client.delete(f"/api/documents/{document}")
    assert not saved.exists()


def test_word_files_keep_their_look():
    file = docx.Document()
    file.add_paragraph("UNITED STATES DISTRICT COURT").alignment = 1
    table = file.add_table(1, 2)
    table.cell(0, 0).text, table.cell(0, 1).text = "ACME <Corp.> & Co.,", "No. 1:26-cv-00123 № 漢"
    file.add_paragraph("").add_run("MEMORANDUM OF LAW").bold = True
    for _ in range(200):
        file.add_paragraph("The court should grant the motion. " * 12)
    out = io.BytesIO()
    file.save(out)
    picture = Image.open(io.BytesIO(first_page("brief.docx", out.getvalue()))).convert("L")
    assert picture.width == 276
    assert picture.getextrema()[0] < 128  # something is drawn


@pytest.mark.parametrize("name", ["bad.pdf", "bad.docx"])
def test_a_file_that_cannot_be_drawn_has_no_thumbnail(name):
    assert first_page(name, b"not a real file") == b""


def test_the_matter_page_adds_to_the_task_in_the_menu(client):
    matter = new_matter(client, "Acme")["matter"]
    task = new_task(client, matter, "Motion")
    assert f'name="task" value="{task}"' in client.get(f"/matters/{matter}?task={task}").text
    sent = client.post(
        f"/api/matters/{matter}/documents", files={"file": ("b.txt", BRIEF.encode())}, data={"task": task}
    ).json()
    assert opened(client, f"/open/tasks/{task}") == f"/documents/{sent['id']}"


def reuse(client, document, place):
    return client.post(f"/api/documents/{document}/places", json={"matter": place})


def set_ai(client, made, ai):
    details = {"client": made["id"], "name": "M", "court": "", "case_number": "", "area": "", "ai": ai}
    assert client.put(f"/api/matters/{made['matter']}", json=details).status_code == 200


def test_a_document_can_be_used_in_a_second_task(client):
    matter = new_matter(client, "Acme")["matter"]
    one, two = new_task(client, matter, "One"), new_task(client, matter, "Two")
    document = put_in(client, f"{matter}/{one}", "shared.txt")
    elsewhere = put_in(client, new_matter(client, "Other client")["matter"], "theirs.txt")
    offered = client.get(f"/tasks/{two}").text
    assert f'data-reuse="{document}"' in offered and elsewhere not in offered
    assert offered.index("data-reuse") < offered.index("New document…")
    assert f'data-reuse="{document}"' not in client.get(f"/tasks/{one}").text

    assert reuse(client, document, f"{matter}/{two}").status_code == 200
    assert opened(client, f"/open/tasks/{one}") == f"/documents/{document}"
    second = opened(client, f"/open/tasks/{two}")
    assert second == f"/documents/{document}?in={matter}/{two}"
    html = client.get(second).text
    assert "<summary><span>Two</span>" in html and "Also in" in html and "Remove from this task" in html

    gone = client.delete(f"/api/documents/{document}/places", params={"place": f"{matter}/{one}"})
    assert gone.status_code == 200
    assert opened(client, f"/open/tasks/{one}") == f"/tasks/{one}"
    assert opened(client, f"/open/tasks/{two}") == f"/documents/{document}"
    last = client.delete(f"/api/documents/{document}/places", params={"place": f"{matter}/{two}"})
    assert last.status_code == 400


def test_using_a_document_with_no_task_gives_it_one(client):
    matter = new_matter(client, "Acme")["matter"]
    task, document = new_task(client, matter), put_in(client, matter)
    reuse(client, document, f"{matter}/{task}")
    html = client.get(f"/documents/{document}").text
    assert "No task yet" not in html and "Also in" not in html


def test_moving_one_place_leaves_the_others(client):
    matter = new_matter(client, "Acme")["matter"]
    one, two, three = (new_task(client, matter, name) for name in ("One", "Two", "Three"))
    document = put_in(client, f"{matter}/{one}")
    reuse(client, document, f"{matter}/{two}")
    path = f"/api/documents/{document}"
    moved = client.put(path, json={"matter": f"{matter}/{three}", "source": f"{matter}/{two}"}).json()
    assert moved["place"] == f"{matter}/{three}"
    assert opened(client, f"/open/tasks/{one}") == f"/documents/{document}"
    assert opened(client, f"/open/tasks/{two}") == f"/tasks/{two}"
    assert client.put(path, json={"matter": "", "source": f"{matter}/{one}"}).status_code == 400
    assert client.put(path, json={"matter": matter, "source": f"{matter}/{two}"}).status_code == 409


def test_deleting_a_matter_keeps_documents_used_in_another(client):
    first, second = new_matter(client, "Acme"), None
    second = client.post(f"/api/clients/{first['id']}/matters", json={"name": "Second"}).json()["matter"]
    shared, alone = put_in(client, first["matter"]), put_in(client, first["matter"])
    reuse(client, shared, second)
    client.delete(f"/api/matters/{first['matter']}")
    assert client.get(f"/documents/{alone}").status_code == 404
    assert opened(client, f"/open/matters/{second}") == f"/documents/{shared}"
    client.delete(f"/api/clients/{first['id']}")
    assert client.get(f"/documents/{shared}").status_code == 404


@pytest.mark.parametrize("how", ["used", "removed", "matter deleted"])
def test_no_ai_follows_a_document_wherever_it_is_used(client, how):
    client.put("/api/keys", json={"service": "anthropic", "key": "k"})
    made = new_matter(client, "Acme")
    other = client.post(f"/api/clients/{made['id']}/matters", json={"name": "Open"}).json()["matter"]
    set_ai(client, made, False)
    document = put_in(client, made["matter"])
    assert "(no AI)" in client.get(f"/matters/{other}").text
    reuse(client, document, other)
    if how == "removed":
        client.delete(f"/api/documents/{document}/places", params={"place": made["matter"]})
    elif how == "matter deleted":
        client.delete(f"/api/matters/{made['matter']}")
    model = "claude-opus-5-6"
    refused = client.post(f"/api/documents/{document}/checks", json={"model": model})
    assert refused.status_code == 400 and "no AI" in refused.json()["detail"]
    refused = client.post(f"/api/matters/{other}/fill", json={"document": document, "model": model})
    assert refused.status_code == 400 and "no AI" in refused.json()["detail"]


def test_others_documents_cannot_be_reused(hosted):  # noqa: F811
    a, b = hosted(), hosted()
    a.post("/api/sign-in", json={"credential": "a"})
    b.post("/api/sign-in", json={"credential": "b"})
    theirs, mine = new_matter(a, "Acme")["matter"], new_matter(b, "Mine")["matter"]
    document, own = put_in(a, theirs), put_in(b, mine)
    assert reuse(b, document, mine).status_code == 404
    assert reuse(b, own, theirs).status_code == 404
    assert b.delete(f"/api/documents/{document}/places", params={"place": theirs}).status_code == 404
