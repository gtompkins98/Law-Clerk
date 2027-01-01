import conftest
import pytest
from fastapi.testclient import TestClient

from lawclerk import app as app_module
from lawclerk import support
from lawclerk.app import create_app
from lawclerk.checker import assess, other_series
from lawclerk.config import Config, from_environment
from lawclerk.models import ModelAccessError, ModelError
from lawclerk.names import misspelled
from lawclerk.store import SqliteStore
from lawclerk.support import Finding, Findings

BRIEF = """
Judges start with the claims.
“[T]he claims of a patent define the invention.”
Phillips v. AWH Corp., 415 F.3d 1303, 1312 (Fed. Cir. 2005).

Words keep their “ordinary and usual meaning to a skilled reader.” Id. at 1312.

Yet “dictionaries always control the outcome.” Id. at 1330.

Eight factors apply. Smith v. Jones, 287 F.2d 492, 495 (2d Cir. 1961).

A made up rule. Nobody v. Nowhere, 999 F.3d 123 (Fed. Cir. 2021). See 35 U.S.C. § 101.
"""


def start(client, model="", text=BRIEF):
    response = client.post("/api/checks", files={"file": ("brief.txt", text.encode())}, data={"model": model})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def finish(client, check_id, limit=30):
    for _ in range(limit):
        report = client.post(f"/api/checks/{check_id}/step").json()
        if report["status"] != "running":
            return report
    raise AssertionError("The check never finished.")


def flags(report, name):
    return " | ".join(flag["text"] for a in report["authorities"] if a["name"] == name for flag in a["flags"])


def test_whole_check(client, court):
    report = finish(client, start(client))
    assert report["status"] == "done"
    levels = {a["name"] or a["cites"][0]: a["level"] for a in report["authorities"]}
    assert levels == {
        "Phillips v. AWH Corp.": "problem",
        "Smith v. Jones": "problem",
        "Nobody v. Nowhere": "problem",
        "35 U.S.C. § 101": "partial",
    }
    phillips = flags(report, "Phillips v. AWH Corp.")
    assert "define the invention" not in phillips
    assert "“ordinary and usual meaning to a skilled reader.” does not match" in phillips
    assert "is on page 1313, not 1312" in phillips
    assert "separate opinion (dissent)" in phillips
    assert "different case: Polaroid" in flags(report, "Smith v. Jones")
    assert "No case was found" in flags(report, "Nobody v. Nowhere")


def test_only_citations_are_sent_and_repeat_checks_use_the_cache(client, court):
    finish(client, start(client))
    lookup = court.requests[0].content.decode()
    assert "415+F.3d+1303" in lookup and "Judges" not in lookup and "Phillips" not in lookup
    first = len(court.requests)
    finish(client, start(client))
    # Only the citation that was not found is asked about again, and then its volume and page in other series.
    assert len(court.requests) == first + 2


def test_limit_pauses_and_then_continues(client, court):
    court.limit_after = 1
    check_id = start(client)
    report = finish(client, check_id)
    assert report["status"] == "waiting" and report["until"]
    court.limit_after = None
    assert finish(client, check_id)["status"] == "done"


def test_bad_token_pauses_with_an_explanation(client):
    client.put("/api/keys", json={"service": "courtlistener", "key": "bad"})
    report = finish(client, start(client))
    assert report["status"] == "paused" and "token" in report["message"]


def finding(**given):
    usual = {
        "use": "relied_on",
        "parenthetical": "none",
        "unsupported_part": "",
        "parenthetical_reason": "",
        "better_signal": "keep",
        "signal_reason": "",
        "passage_speaker": "this_court",
    }
    return Finding(**usual | given)


def use_model(client, monkeypatch, answer):
    client.put("/api/keys", json={"service": "anthropic", "key": "secret"})
    seen = []

    def ask(model, key, system, prompt, shape):
        seen.append((key, prompt))
        if isinstance(answer, Exception):
            raise answer
        return Findings(findings=answer)

    monkeypatch.setattr(support, "ask", ask)
    return seen


def test_ai_review(client, monkeypatch):
    real = "the claims of a patent define the invention"
    seen = use_model(
        client,
        monkeypatch,
        [
            finding(place=0, verdict="supports", reason="Yes.", passage=real),
            finding(place=1, verdict="does_not", reason="No.", passage="The court never wrote these particular words."),
            finding(place=7, verdict="supports", reason="Not a real place.", passage=""),
        ],
    )
    report = finish(client, start(client, "claude-opus-5-6"))
    assert report["status"] == "done"
    # Only Phillips reaches the model: the others are missing or a different case.
    assert len(seen) == 1 and seen[0][0] == "secret"
    [phillips] = [a for a in report["authorities"] if a["name"].startswith("Phillips")]
    findings = [use["finding"] for use in phillips["uses"]]
    assert (
        real in findings[0]["passage"]
        and findings[0]["passage"].endswith("its limits.")
        and findings[0]["page"] == "1312"
    )
    assert findings[1]["passage_failed"] and findings[1]["passage"] == ""
    assert findings[2]["verdict"] == "unclear"
    assert "do not rely on its view" in flags(report, "Phillips v. AWH Corp.")


def test_model_that_keeps_failing_is_reported_not_hidden(client, monkeypatch):
    use_model(client, monkeypatch, ModelError("It broke."))
    report = finish(client, start(client, "claude-opus-5-6"))
    assert report["status"] == "done"
    assert "AI review did not finish. It broke." in flags(report, "Phillips v. AWH Corp.")


def test_bad_model_key_pauses(client, monkeypatch):
    use_model(client, monkeypatch, ModelAccessError("Anthropic did not accept your API key."))
    assert finish(client, start(client, "claude-opus-5-6"))["status"] == "paused"


def test_model_needs_a_key(client):
    response = client.post("/api/checks", files={"file": ("b.txt", b"x")}, data={"model": "gpt-6.3-astra"})
    assert response.status_code == 400 and "OpenAI key" in response.json()["detail"]


def test_two_tabs_do_not_work_at_once(client, config):
    check_id = start(client)
    store = SqliteStore(config.data_dir / "test.db")
    assert store.lease(check_id, 60)
    assert client.post(f"/api/checks/{check_id}/step").json()["busy"]


def test_keys_are_encrypted_and_never_shown(client, config):
    client.put("/api/keys", json={"service": "openai", "key": "sk-very-secret"})
    assert b"sk-very-secret" not in (config.data_dir / "test.db").read_bytes()
    assert "sk-very-secret" not in client.get("/settings").text


def test_delete(client):
    check_id = start(client)
    assert client.delete(f"/api/checks/{check_id}").status_code == 200
    assert client.get(f"/api/checks/{check_id}").status_code == 404


def test_other_sites_cannot_make_changes(client):
    response = client.put("/api/keys", json={"service": "openai", "key": "x"}, headers={"sec-fetch-site": "cross-site"})
    assert response.status_code == 403


@pytest.fixture
def hosted(config, court, monkeypatch):
    hosted = Config(
        local=False,
        session_secret="s",
        encryption_key=config.encryption_key,
        google_client_id="id",
        allowed_emails=frozenset({"a@example.com", "b@example.com"}),
    )
    people = {
        "a": {"sub": "1", "email": "A@example.com", "email_verified": True},
        "b": {"sub": "2", "email": "b@example.com", "email_verified": True},
        "stranger": {"sub": "3", "email": "c@example.com", "email_verified": True},
        "unverified": {"sub": "4", "email": "a@example.com", "email_verified": False},
    }
    monkeypatch.setattr(app_module.id_token, "verify_oauth2_token", lambda token, *_: people[token])
    app = create_app(hosted, SqliteStore(config.data_dir / "hosted.db"))
    return lambda: TestClient(app, base_url="https://testserver", follow_redirects=False)


def test_sign_in_is_required(hosted):
    client = hosted()
    assert client.get("/").headers["location"] == "/sign-in"
    assert client.get("/api/checks/x").status_code == 401
    for person in ("stranger", "unverified"):
        assert client.post("/api/sign-in", json={"credential": person}).status_code == 403
    assert client.get("/").status_code == 303


def test_people_cannot_see_each_others_checks(hosted):
    a, b = hosted(), hosted()
    assert a.post("/api/sign-in", json={"credential": "a"}).status_code == 200
    assert b.post("/api/sign-in", json={"credential": "b"}).status_code == 200
    check_id = start(a)
    assert a.get(f"/checks/{check_id}").status_code == 200
    for method, path in [
        ("GET", f"/checks/{check_id}"),
        ("GET", f"/api/checks/{check_id}"),
        ("POST", f"/api/checks/{check_id}/step"),
        ("DELETE", f"/api/checks/{check_id}"),
    ]:
        assert b.request(method, path).status_code == 404
    assert check_id not in b.get("/").text


def test_local_mode_refuses_to_run_on_cloud_run(monkeypatch):
    monkeypatch.setenv("LAWCLERK_LOCAL", "1")
    monkeypatch.setenv("K_SERVICE", "law-clerk")
    with pytest.raises(RuntimeError):
        from_environment()


def test_settings_has_a_way_back_to_checking(client):
    assert '<a href="/check" >Check citations</a>' in client.get("/settings").text


def test_passage_shown_is_the_opinions_text_even_if_the_model_slips(client, monkeypatch):
    slip = "Words carry their usual and customary meaning to a skilled reader."
    use_model(client, monkeypatch, [finding(place=1, verdict="supports", reason="Yes.", passage=slip)])
    report = finish(client, start(client, "claude-opus-5-6"))
    [phillips] = [a for a in report["authorities"] if a["name"].startswith("Phillips")]
    judged = phillips["uses"][1]["finding"]
    assert "ordinary and customary meaning to a skilled reader" in judged["passage"]
    assert "usual" not in judged["passage"] and "passage_failed" not in judged


def test_without_a_model_a_matched_quotation_shows_its_whole_sentence(client):
    report = finish(client, start(client))
    [phillips] = [a for a in report["authorities"] if a["name"].startswith("Phillips")]
    [result] = phillips["uses"][0]["quote_results"]
    assert result["sentence"] == "It is a rule that the claims of a patent define the invention and its limits."


def test_a_case_is_called_clear_only_when_a_model_judged_it(client, monkeypatch):
    text = (
        "Claims matter. “[T]he claims of a patent define the invention.” "
        "Phillips v. AWH Corp., 415 F.3d 1303 (Fed. Cir. 2005)."
    )
    [without] = finish(client, start(client, text=text))["authorities"]
    assert without["level"] == "partial"
    assert "the quotation matches. Whether it supports this statement was not checked" in without["flags"][0]["text"]
    use_model(client, monkeypatch, [finding(place=0, verdict="supports", reason="Yes.", passage="")])
    [judged] = finish(client, start(client, "claude-opus-5-6", text))["authorities"]
    assert judged["level"] == "clear"


def test_saving_a_key_tests_it(client, monkeypatch):
    def save(service, key):
        return client.put("/api/keys", json={"service": service, "key": key})

    assert save("courtlistener", "good").json()["test"] == "accepted"
    assert save("courtlistener", "bad").json()["test"] == "refused"
    assert save("google", "fine").json()["test"] == "accepted"
    for error, result in ((ModelAccessError("No."), "refused"), (ModelError("Down."), "unknown")):

        def refuse(provider, key, error=error):
            raise error

        monkeypatch.setattr(app_module, "test_key", refuse)
        assert save("google", "odd").json() == {"saved": True, "test": result, "message": str(error)}
    assert save("google", "two words").status_code == 400
    assert save("google", "").json() == {"saved": False}


DISTINGUISHED = (
    "The marks differ. Defendants insist that strength never matters, citing authority on very different facts. "
    "Polaroid Corp. v. Polarad Elecs. Corp., 287 F.2d 492, 495 (2d Cir. 1961) (listing strength as a factor). "
    "Here, by contrast, strength is conceded."
)


def test_the_model_sees_the_parenthetical_and_what_follows_the_citation(client, monkeypatch):
    seen = use_model(client, monkeypatch, [])
    finish(client, start(client, "claude-opus-5-6", DISTINGUISHED))
    [(_, prompt)] = seen
    assert "<parenthetical>listing strength as a factor</parenthetical>" in prompt
    assert "citing authority on very different facts.</statement>" in prompt
    assert "Here, by contrast, strength is conceded." in prompt


@pytest.mark.parametrize(
    "use, verdict, parenthetical, level, text",
    [
        ("distinguished", "supports", "accurate", "clear", None),
        ("distinguished", "does_not", "accurate", "problem", "may not differ in the way the brief says"),
        ("others_argument", "does_not", "accurate", "clear", None),
        ("others_argument", "partly", "inaccurate", "problem", "parenthetical may not describe"),
        ("relied_on", "supports", "partly", "look", "parenthetical may overstate"),
        ("relied_on", "partly", "none", "look", "only part of this point"),
        ("contrary", "supports", "none", "clear", None),
        ("described", "does_not", "none", "problem", "may not describe this case accurately"),
        ("described", "unclear", "none", "look", "could not tell"),
    ],
)
def test_a_finding_is_read_in_light_of_how_the_case_is_used(
    client, monkeypatch, use, verdict, parenthetical, level, text
):
    answer = finding(place=0, use=use, verdict=verdict, reason="Why.", parenthetical=parenthetical, passage="")
    use_model(client, monkeypatch, [answer])
    [case] = finish(client, start(client, "claude-opus-5-6", DISTINGUISHED))["authorities"]
    assert case["level"] == level
    assert [text in flag["text"] for flag in case["flags"]] == ([True] if text else [])


def test_a_check_made_before_uses_were_recorded_still_opens():
    old = {"verdict": "partly", "reason": "Why.", "passage": ""}
    record = {
        "kind": "case", "unverifiable": "", "found": "found", "lookup": "done", "text": "done", "ai": "done",
        "case": {"name": "A v. B", "date": "2001-01-01"}, "name_match": "same", "year": "2001",
        "split_cites": False, "missing_cites": [], "uses": [{"finding": old}], "name": "A v. B", "cites": [],
    }  # fmt: skip
    assert [flag["text"] for flag in assess(record)["flags"]] == ["The case may support only part of this point."]


def test_comments_are_sorted_by_kind(client, monkeypatch):
    text = (
        "Strength matters. “The strength of the product is one factor.” "
        "Polaroid Corp. v. Polarad Elecs. Corp., 287 F.2d 492, 495 (2d Cir. 1962)."
    )
    use_model(client, monkeypatch, [finding(place=0, verdict="partly", reason="Why.", passage="")])
    [case] = finish(client, start(client, "claude-opus-5-6", text))["authorities"]
    kinds = {flag["kind"]: flag["text"] for flag in case["flags"]}
    assert "only part of this point" in kinds["substance"]
    assert "The brief has “product” where the opinion has “mark”." in kinds["quotations"]
    assert "dated 1961" in kinds["citation"]


def test_the_model_is_told_when_the_case_was_decided(client, monkeypatch):
    seen = use_model(client, monkeypatch, [finding(place=0, verdict="supports", reason="Filed then.", passage="")])
    text = "The court ruled on February 28, 1961. Polaroid Corp. v. Polarad Elecs. Corp., 287 F.2d 492 (2d Cir. 1961)."
    [case] = finish(client, start(client, "claude-opus-5-6", text))["authorities"]
    assert "Date filed: 1961-02-28" in seen[0][1] and case["level"] == "clear"


def test_a_case_cited_through_another_is_judged_for_the_same_statement(client, monkeypatch):
    seen = use_model(client, monkeypatch, [])
    text = (
        "Strength matters. Phillips v. AWH Corp., 415 F.3d 1303 (Fed. Cir. 2005) "
        "(citing Polaroid Corp. v. Polarad Elecs. Corp., 287 F.2d 492, 495 (2d Cir. 1961))."
    )
    finish(client, start(client, "claude-opus-5-6", text))
    assert len(seen) == 2 and all("<statement>Strength matters.</statement>" in prompt for _, prompt in seen)


def test_a_misspelled_party_is_mentioned(client):
    text = "Strength matters. Polaroyd Corp. v. Polarad Elecs. Corp., 287 F.2d 492 (2d Cir. 1961)."
    [case] = finish(client, start(client, text=text))["authorities"]
    assert any("“Polaroyd”, but CourtListener has “Polaroid”" in flag["text"] for flag in case["flags"])


@pytest.mark.parametrize(
    "signal, better, verdict, shown",
    [
        ("", "see, e.g.,", "partly", "see, e.g.,"),
        ("See, e.g., ", "see, e.g.,", "supports", ""),  # already there
        ("", "no signal", "supports", ""),
        ("See ", "no signal", "supports", "no signal"),
        ("", "keep", "supports", ""),
        ("", "cf.", "does_not", ""),  # a signal cannot cure a case that does not support the point
    ],
)
def test_a_better_signal_is_suggested_only_when_it_helps(client, monkeypatch, signal, better, verdict, shown):
    answer = finding(place=0, verdict=verdict, reason="Why.", passage="", better_signal=better, signal_reason="So.")
    seen = use_model(client, monkeypatch, [answer])
    text = f"Most courts weigh strength. {signal}Polaroid Corp. v. Polarad Elecs. Corp., 287 F.2d 492 (2d Cir. 1961)."
    [case] = finish(client, start(client, "claude-opus-5-6", text))["authorities"]
    assert f"<signal>{signal.lower().strip(' ,') or 'none'}</signal>" in seen[0][1]
    assert case["uses"][0]["finding"]["signal"] == shown
    assert any("Another signal" in flag["text"] for flag in case["flags"]) == bool(shown)


def test_a_report_made_under_older_rules_says_so(client, config):
    check_id = start(client)
    finish(client, check_id)
    page = f"/checks/{check_id}"
    assert "out of date" not in client.get(page).text and "Out of date" not in client.get("/").text
    store = SqliteStore(config.data_dir / "test.db")
    store.update_check(check_id, {"rules": 0})
    assert "Check it again" in client.get(page).text and "Out of date" in client.get("/").text


@pytest.mark.parametrize("has_signal", [True, False])
def test_a_report_from_before_rules_were_numbered_is_sorted_out(client, config, has_signal):
    store = SqliteStore(config.data_dir / "test.db")
    use = {"where": "p. 1", "cite": "x"} | ({"signal": ""} if has_signal else {})
    check = {"owner": "local", "title": "Old", "model": "", "status": "done", "created": "2027-01-01T00:00:00+00:00"}
    store.create_check("old", check | {"count": 1}, [{"uses": [use]}])
    assert "upload it again" in client.get("/checks/old").text
    assert store.get_check("old")["rules"] == (1 if has_signal else 0)


@pytest.mark.parametrize(
    "part, verdict, shown",
    [
        ("in the vast majority of cases", "supports", "in the vast majority of cases"),
        ("In The Vast Majority of cases.", "partly", "in the vast majority of cases"),
        ("words the brief never used", "supports", ""),
        ("in the vast majority of cases", "does_not", ""),  # the verdict already says it all
    ],
)
def test_the_part_a_case_does_not_support_is_reported(client, monkeypatch, part, verdict, shown):
    answer = finding(place=0, verdict=verdict, reason="Why.", passage="", unsupported_part=part)
    seen = use_model(client, monkeypatch, [answer])
    text = (
        "Strength matters in the vast majority of cases where marks are close. {}"
        "Polaroid Corp. v. Polarad Elecs. Corp., 287 F.2d 492 (2d Cir. 1961)."
    )
    [case] = finish(client, start(client, "claude-opus-5-6", text.format("See ")))["authorities"]
    assert case["uses"][0]["finding"]["beyond"] == shown
    assert any("The case may not support “" in flag["text"] for flag in case["flags"]) == bool(shown)
    assert "The statement says “vast majority”" in seen[0][1]
    finish(client, start(client, "claude-opus-5-6", text.format("See, e.g., ")))
    assert "The statement says" not in seen[1][1]


def test_the_right_case_is_found_in_another_series(client, court, monkeypatch):
    seen = use_model(client, monkeypatch, [finding(place=0, verdict="supports", reason="Yes.", passage="")])
    moved = conftest.CASES["287 F.2d 492"] | {"case_name": "Burdick v. Green"}
    right = conftest.CASES["287 F.2d 492"] | {"id": 3, "date_filed": "2001-02-28"}
    monkeypatch.setitem(conftest.CASES, "287 F.2d 492", moved)
    monkeypatch.setitem(conftest.CASES, "287 F.3d 492", right)
    text = "Strength matters. Polaroid Corp. v. Polarad Elecs. Corp., 287 F.2d 492 (2d Cir. {})."
    [case] = finish(client, start(client, "claude-opus-5-6", text.format(2001)))["authorities"]
    assert "leads to Burdick v. Green (1961). The case the brief names is at 287 F.3d 492" in case["flags"][0]["text"]
    assert case["level"] == "problem" and case["uses"][0]["finding"]["verdict"] == "supports" and len(seen) == 1
    # A case from some other year is not offered.
    [case] = finish(client, start(client, "claude-opus-5-6", text.format(1999)))["authorities"]
    assert "belongs to a different case: Burdick v. Green" in case["flags"][0]["text"] and len(seen) == 1


def test_other_series():
    assert other_series("214 F.2d 770") == ["214 F. 770", "214 F.3d 770", "214 F.4th 770"]
    assert other_series("571 F.Supp.2d 33") == ["571 F. Supp. 33", "571 F. Supp. 3d 33"]
    assert other_series("371 U.S. 57") == [] and other_series("35 U.S.C. § 101") == []


def test_letters_in_the_wrong_order_are_a_misspelling():
    assert misspelled("Blue Hoseiry, Inc. v. Red", "BLUE HOSIERY, INC. v. RED") == ("Hoseiry", "Hosiery")
