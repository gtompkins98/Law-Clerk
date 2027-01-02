import json

import pytest

from lawclerk import research
from lawclerk.models import MODELS, ModelError
from lawclerk.research import Answer, Copied, Notes, Plan, Point, Search, clean, unread

QUESTION = "How do courts decide what a claim term means?"


@pytest.fixture
def model(client, monkeypatch):
    """A stand-in AI model that searches, reads one case and answers."""
    client.put("/api/keys", json={"service": "anthropic", "key": "secret"})

    class Model:
        seen: list = []
        plans = [
            Plan(
                searches=[
                    Search(how="meaning", query="claim meaning", courts=["cafc", "nonsense"], filed_after="soon")
                ],
                citations=["287 F.2d 492", "not a cite"],
                read=[],
            ),
            Plan(searches=[], citations=[], read=[2, 2, 99]),
        ]
        notes = Notes(
            useful=True,
            court="",
            notes="Ordinary meaning controls.",
            passages=[
                Copied(
                    text="Words carry their ordinary and customary meaning to a skilled reader.", speaker="this_court"
                ),
                Copied(text="This sentence was invented by the model and is nowhere in it.", speaker="this_court"),
            ],
        )
        answer = Answer(
            short_answer="By their *ordinary* meaning.",
            points=[
                Point(text="Phillips v. AWH Corp. says so.", support=["1.1", "1.2", "7.1", "x"]),
                Point(text="So does Nobody v. Nowhere.", support=[]),
            ],
            caution="",
        )

        def __call__(self, model, key, system, prompt, shape):
            self.seen.append((shape, prompt))
            if shape is Plan:
                return self.plans.pop(0) if self.plans else Plan(searches=[], citations=[], read=[])
            return self.notes if shape is Notes else self.answer

    fake = Model()
    fake.seen, fake.plans = [], list(Model.plans)
    monkeypatch.setattr(research, "ask", fake)
    return fake


def post(client, **given):
    body = {"text": QUESTION, "model": "claude-opus-5-6", "research": True}
    return client.post("/api/questions", json=body | given)


def finish(client, question_id, **body):
    for _ in range(30):
        question = client.post(f"/api/questions/{question_id}/step", json=body).json()
        if question["status"] != "running":
            return question
    raise AssertionError("The question never finished.")


def test_answer_rests_on_passages_really_in_the_case(client, court, model):
    made = post(client).json()
    done = finish(client, made["id"])
    assert done["status"] == "done", done
    [source] = done["sources"]
    # The search result with no official citation first, then the one found by citation is not listed twice.
    assert (source["name"], source["cite"], source["court"]) == ("Phillips v. AWH Corp.", "415 F.3d 1303", "Fed. Cir.")
    [passage] = source["passages"]
    assert passage["text"].startswith("Words carry") and passage["page"] == "1313"
    assert [point["support"] for point in done["answer"]["points"]] == [["1.1"], []]
    assert done["answer"]["short_answer"] == "By their ordinary meaning."
    assert done["answer"]["unread"] == ["Nobody v. Nowhere"]
    search = next(r for r in court.requests if "/search/" in r.url.path)
    assert search.url.params["court"] == "cafc" and search.url.params["semantic"] == "true"
    assert "filed_after" not in search.url.params
    page = client.get(f"/questions/{made['thread']}").text
    assert QUESTION in page and "question.js" in page
    assert QUESTION in client.get("/ask").text


def test_without_courtlistener_nothing_is_looked_up(client, court, model):
    client.put("/api/keys", json={"service": "courtlistener", "key": ""})
    assert post(client).status_code == 400
    done = finish(client, post(client, research=False).json()["id"])
    assert done["status"] == "done" and not court.requests and len(model.seen) == 1
    assert done["sources"] == [] and done["answer"]["points"][0]["support"] == []
    assert done["answer"]["unread"] == ["Phillips v. AWH Corp", "Nobody v. Nowhere"]


def test_limit_waits_and_can_answer_early(client, court, model):
    court.limit_after = 2  # the citation lookup and the search
    question = post(client).json()["id"]
    waiting = finish(client, question)
    assert waiting["status"] == "waiting" and waiting["until"] and not waiting["sources"]
    court.limit_after = None
    client.post(f"/api/questions/{question}/step", json={})  # reads the case
    early = finish(client, question, finish=True)
    assert early["status"] == "done" and len(early["sources"]) == 1


def test_a_case_that_will_not_load_is_skipped(client, court, model, monkeypatch):
    def broken(*_):
        raise research.CourtListenerError("CourtListener returned an error (500).")

    monkeypatch.setattr(research, "load_opinions", broken)
    done = finish(client, post(client).json()["id"])
    assert done["status"] == "done" and not done["sources"]
    assert any("Skipped Phillips v. AWH Corp." in line for line in done["log"])


def test_model_trouble_pauses_and_resumes(client, model, monkeypatch):
    def broken(*_):
        raise ModelError("Busy.")

    monkeypatch.setattr(research, "ask", broken)
    question = post(client).json()["id"]
    assert finish(client, question)["status"] == "paused"
    monkeypatch.setattr(research, "ask", model)
    assert finish(client, question)["status"] == "done"


def test_follow_up_knows_the_earlier_answer_and_cases(client, court, model):
    first = post(client).json()["id"]
    assert post(client, thread=first).status_code == 400  # the first is not answered yet
    finish(client, first)
    model.seen.clear()
    second = post(client, text="And in the Second Circuit?", thread=first).json()
    assert second["thread"] == first
    done = finish(client, second["id"])
    assert done["status"] == "done" and done["sources"][0]["name"] == "Phillips v. AWH Corp."
    assert QUESTION in model.seen[0][1] and "By their ordinary meaning." in model.seen[0][1]
    assert [q["text"] for q in client.get(f"/api/questions/{first}").json()] == [QUESTION, "And in the Second Circuit?"]
    assert client.get(f"/questions/{second['id']}", follow_redirects=False).headers["location"] == f"/questions/{first}"
    assert "1 follow-up" in client.get("/ask").text
    client.delete(f"/api/questions/{first}")
    assert client.get(f"/questions/{second['id']}").status_code == 404


def matter(client, **given):
    made = client.post("/api/clients", json={"name": "Secret Client"}).json()
    details = {"client": made["id"], "name": "Secret v. Other", "court": "S.D.N.Y.", "case_number": "1:26-cv-1"}
    client.put(f"/api/matters/{made['matter']}", json=details | {"area": "trademark", "ai": True} | given)
    return made["matter"], details


def test_matter_gives_its_court_but_not_its_names(client, model):
    place, _ = matter(client)
    finish(client, post(client, matter=place).json()["id"])
    for _, prompt in model.seen:
        assert "S.D.N.Y." in prompt and "trademark" in prompt
        assert "Secret" not in prompt and "1:26" not in prompt
    assert QUESTION in client.get(f"/matters/{place}").text
    client.delete(f"/api/matters/{place}")
    assert QUESTION not in client.get("/ask").text


def test_no_ai_matter_is_never_sent(client, model):
    place, details = matter(client, ai=False)
    assert post(client, matter=place).status_code == 400
    assert "questions cannot be asked" in client.get(f"/matters/{place}").text
    client.put(f"/api/matters/{place}", json=details | {"area": "trademark", "ai": True})
    question = post(client, matter=place).json()["id"]
    client.put(f"/api/matters/{place}", json=details | {"area": "trademark", "ai": False})
    stopped = finish(client, question)
    assert stopped["status"] == "paused" and "no AI" in stopped["message"] and not model.seen


def test_budgets_hold(client, court, model):
    more = Plan(
        searches=[Search(how="words", query=f"q{n}", courts=[], filed_after="") for n in range(9)],
        citations=[],
        read=[],
    )
    model.plans = [more] * 20
    assert finish(client, post(client).json()["id"])["status"] == "done"
    assert sum("/search/" in r.url.path for r in court.requests) == research.MAX_SEARCHES


def test_case_names_and_emphasis():
    text = "In Phillips v. AWH Corp., and under In re Cray Inc., unlike Abitron Austria GmbH v. Hetronic Int'l, Inc."
    assert unread(text, ["Edward H. Phillips v. AWH Corporation", "In re Cray Inc."]) == [
        "Abitron Austria GmbH v. Hetronic Int'l, Inc"
    ]
    assert (
        clean("**Yes.** See *Phillips v. AWH*, snake_case_name, 2 * 3")
        == "Yes. See Phillips v. AWH, snake_case_name, 2 * 3"
    )


@pytest.mark.parametrize("shape", [Plan, Notes, Answer])
def test_shapes_require_every_field(shape):
    """OpenAI refuses a shape with an optional field."""

    def check(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert set(node["required"]) == set(node["properties"])
            for child in node.values():
                check(child)

    check(shape.model_json_schema())
    assert json.dumps(shape.model_json_schema()) and MODELS
