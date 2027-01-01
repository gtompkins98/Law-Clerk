import pytest
from test_app import BRIEF, finish, hosted  # noqa: F401

from lawclerk import details as details_module
from lawclerk.details import END_CHARS, START_CHARS, Details, excerpt, read_details
from lawclerk.documents import Stream
from lawclerk.models import MODELS, ModelError

CAPTION = "UNITED STATES DISTRICT COURT\n\nACME CORP., Plaintiff, v. WIDGET CO., Defendant.\n\nNo. 1:26-cv-00123\n\n"
MODEL = "claude-opus-5-6"
ACME = {
    "client": "Acme Corp.",
    "matter": "Acme Corp. v. Widget Co.",
    "court": "S.D.N.Y.",
    "case_number": "1:26-cv-00123",
    "area": "trademark",
}


@pytest.fixture
def reader(client, monkeypatch):
    """A stand-in for the AI model. Set answer to what it returns, or to an error to raise."""
    client.put("/api/keys", json={"service": "anthropic", "key": "secret"})

    class Reader:
        answer = ACME
        prompts: list = []

        def __call__(self, model, key, system, prompt, shape):
            self.prompts.append(prompt)
            if isinstance(self.answer, Exception):
                raise self.answer
            return Details(**self.answer)

    reader = Reader()
    reader.prompts = []
    monkeypatch.setattr(details_module, "ask", reader)
    return reader


def new_matter(client, name=""):
    return client.post("/api/clients", json={"name": name}).json()


def add(client, matter, text=CAPTION + BRIEF, name="brief.txt"):
    response = client.post(f"/api/matters/{matter}/documents", files={"file": (name, text.encode())})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def fill(client, matter, document):
    return client.post(f"/api/matters/{matter}/fill", json={"document": document, "model": MODEL})


def save(client, made, **fields):
    usual = {"client": made["id"], "name": "", "court": "", "case_number": "", "area": "", "ai": True}
    return client.put(f"/api/matters/{made['matter']}", json=usual | fields)


def test_a_new_client_has_stand_in_names_until_a_document_fills_them_in(client, reader):
    made = new_matter(client)
    new_matter(client)
    home = client.get("/").text
    assert ">New client<" in home and ">New client 2<" in home and ">New matter<" in home
    assert fill(client, made["matter"], add(client, made["matter"])).status_code == 200
    page = client.get(f"/matters/{made['matter']}").text
    for value in ACME.values():
        assert value in page or value == "trademark"
    assert "Filled in by AI from brief.txt" in page and ">Trademark<" in page
    assert ">Acme Corp.<" in client.get("/").text
    # Saving says that a person has looked.
    save(client, made, **{k: ACME[k] for k in ("court", "case_number", "area")}, name=ACME["matter"])
    assert "Filled in by AI" not in client.get(f"/matters/{made['matter']}").text


def test_ai_never_replaces_what_a_person_typed(client, reader):
    made = new_matter(client, "My Client")
    save(client, made, name="My matter", court="E.D. Tex.")
    fill(client, made["matter"], add(client, made["matter"]))
    page = client.get(f"/matters/{made['matter']}").text
    assert "My matter" in page and "E.D. Tex." in page and "My Client" in page
    assert "Acme Corp." not in page and "1:26-cv-00123" in page


def test_a_document_naming_a_known_client_joins_it(client, reader):
    known = new_matter(client, "ACME Corp")
    made = new_matter(client)
    fill(client, made["matter"], add(client, made["matter"]))
    assert client.get(f"/clients/{made['id']}").status_code == 404
    assert ACME["matter"] in client.get(f"/clients/{known['id']}").text
    assert "moved to that client" in client.get(f"/matters/{made['matter']}").text


def test_a_second_matter_with_the_same_case_number_is_pointed_out(client, reader):
    first, second = new_matter(client), new_matter(client)
    for made in (first, second):
        fill(client, made["matter"], add(client, made["matter"]))
    said = "already has this case number"
    assert said not in client.get(f"/matters/{first['matter']}").text
    assert said in client.get(f"/matters/{second['matter']}").text


def test_no_ai_matters_are_never_sent(client, reader):
    made = new_matter(client)
    document = add(client, made["matter"])
    save(client, made, ai=False)
    assert fill(client, made["matter"], document).status_code == 400
    assert client.post(f"/api/documents/{document}/checks", json={"model": MODEL}).status_code == 400
    sent = client.post(
        "/api/checks", files={"file": ("b.txt", BRIEF.encode())}, data={"model": MODEL, "matter": made["matter"]}
    )
    assert sent.status_code == 400 and reader.prompts == []
    check = client.post(f"/api/documents/{document}/checks", json={"model": ""}).json()["id"]
    assert finish(client, check)["status"] == "done"


def test_turning_ai_off_stops_a_check_under_way(client, reader):
    made = new_matter(client)
    document = add(client, made["matter"])
    check = client.post(f"/api/documents/{document}/checks", json={"model": MODEL}).json()["id"]
    save(client, made, ai=False)
    report = finish(client, check)
    assert report["status"] == "paused" and "no AI" in report["message"]


def test_a_failed_reading_keeps_the_document_and_says_why(client, reader):
    reader.answer = ModelError("It broke.")
    made = new_matter(client)
    assert fill(client, made["matter"], add(client, made["matter"])).status_code == 502
    page = client.get(f"/matters/{made['matter']}").text
    assert "not filled in. It broke." in page and "brief.txt" in page and "New matter" in page


def test_checking_a_brief_can_start_a_new_client(client, reader):
    data = {"model": MODEL, "matter": "new"}
    made = client.post("/api/checks", files={"file": ("b.txt", BRIEF.encode())}, data=data).json()
    assert made["fill"] and made["matter"]
    page = client.get(f"/checks/{made['id']}").text
    assert "New client" in page and f"/documents/{made['document']}" in page
    plain = client.post("/api/checks", files={"file": ("b.txt", BRIEF.encode())}, data={"matter": "new"}).json()
    assert not plain["fill"]


def test_nothing_is_saved_from_a_file_that_cannot_be_checked(client):
    response = client.post("/api/checks", files={"file": ("b.txt", b"No cases.")}, data={"matter": "new"})
    assert response.status_code == 422
    assert "New client and" not in client.get("/").text and "b.txt" not in client.get("/").text


def test_documents_are_kept_moved_and_downloaded(client):
    made = new_matter(client, "Acme")
    sent = client.post("/api/checks", files={"file": ("Résumé “A”.txt", BRIEF.encode())}).json()
    document = sent["document"]
    assert "<h2>Unfiled documents" in client.get("/").text
    assert client.put(f"/api/documents/{document}", json={"matter": made["matter"]}).status_code == 200
    assert "<h2>Unfiled documents" not in client.get("/").text
    assert f"/documents/{document}" in client.get(f"/matters/{made['matter']}").text
    file = client.get(f"/documents/{document}/file")
    assert file.content == BRIEF.encode() and file.headers["content-disposition"].startswith("attachment")
    page = client.get(f"/documents/{document}").text
    assert f"/checks/{sent['id']}" in page and "Check citations again" in page


def test_deleting_a_client_deletes_everything_in_it(client, config):
    made = new_matter(client, "Acme")
    document = add(client, made["matter"])
    check = client.post(f"/api/documents/{document}/checks", json={"model": ""}).json()["id"]
    other = new_matter(client, "Other")
    kept = add(client, other["matter"])
    assert client.delete(f"/api/clients/{made['id']}").status_code == 200
    for path in (f"clients/{made['id']}", f"matters/{made['matter']}", f"documents/{document}", f"checks/{check}"):
        assert client.get(f"/{path}").status_code == 404
    assert [file.name for file in (config.data_dir / "documents").iterdir()] == [kept]


def test_people_cannot_reach_each_others_files(hosted):  # noqa: F811
    a, b = hosted(), hosted()
    a.post("/api/sign-in", json={"credential": "a"})
    b.post("/api/sign-in", json={"credential": "b"})
    made, mine = new_matter(a, "Secret Client"), new_matter(b, "Mine")
    document = add(a, made["matter"])
    matter = {"client": mine["id"], "name": "", "court": "", "case_number": "", "area": "", "ai": True}
    one = {"file": ("b.txt", BRIEF.encode())}
    for method, path, given in [
        ("GET", f"/clients/{made['id']}", {}),
        ("PUT", f"/api/clients/{made['id']}", {"json": {"name": "x"}}),
        ("DELETE", f"/api/clients/{made['id']}", {}),
        ("POST", f"/api/clients/{made['id']}/matters", {"json": {}}),
        ("GET", f"/matters/{made['matter']}", {}),
        ("PUT", f"/api/matters/{made['matter']}", {"json": matter}),
        ("DELETE", f"/api/matters/{made['matter']}", {}),
        ("POST", f"/api/matters/{made['matter']}/documents", {"files": one}),
        ("POST", f"/api/matters/{made['matter']}/fill", {"json": {"document": document, "model": MODEL}}),
        ("POST", f"/api/matters/{mine['matter']}/fill", {"json": {"document": document, "model": MODEL}}),
        ("PUT", f"/api/matters/{mine['matter']}", {"json": matter | {"client": made["id"]}}),
        ("GET", f"/documents/{document}", {}),
        ("GET", f"/documents/{document}/file", {}),
        ("PUT", f"/api/documents/{document}", {"json": {"matter": ""}}),
        ("DELETE", f"/api/documents/{document}", {}),
        ("POST", f"/api/documents/{document}/checks", {"json": {"model": ""}}),
        ("POST", "/api/checks", {"files": one, "data": {"matter": made["matter"]}}),
    ]:
        assert b.request(method, path, **given).status_code == 404, (method, path)
    assert "Secret Client" not in b.get("/").text + b.get("/check").text
    assert a.get(f"/documents/{document}/file").status_code == 200


def test_only_the_beginning_and_end_are_sent():
    text = "A" * START_CHARS + "MIDDLE" + "Z" * END_CHARS
    sent = excerpt([Stream(text, [])])
    assert "MIDDLE" not in sent and "left out" in sent and sent.endswith("Z")
    assert excerpt([Stream("Short.", [])]) == "Short."


def test_a_party_or_number_not_in_the_document_is_dropped(monkeypatch):
    answer = ACME | {"client": "Invented LLC", "case_number": "9:99-cv-99999", "area": "unclear", "court": " - "}
    monkeypatch.setattr(details_module, "ask", lambda *_: Details(**answer))
    assert read_details(MODELS[0], "k", [Stream(CAPTION, [])]) == {"matter": ACME["matter"]}
