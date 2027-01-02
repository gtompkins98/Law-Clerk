from __future__ import annotations

import json
import re
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from lawclerk import app as app_module
from lawclerk.app import create_app
from lawclerk.config import Config
from lawclerk.courtlistener import CourtListener
from lawclerk.store import SqliteStore

# The names and citations below are real; the opinion text is made up for the tests.
CASES = {
    "415 F.3d 1303": {
        "id": 1,
        "case_name": "Edward H. Phillips v. AWH Corporation",
        "date_filed": "2005-07-12",
        "absolute_url": "/opinion/1/phillips/",
        "sub_opinions": [
            "https://www.courtlistener.com/api/rest/v4/opinions/11/",
            "https://www.courtlistener.com/api/rest/v4/opinions/12/",
        ],
    },
    "287 F.2d 492": {
        "id": 2,
        "case_name": "Polaroid Corporation v. Polarad Electronics Corp.",
        "date_filed": "1961-02-28",
        "absolute_url": "/opinion/2/polaroid/",
        "sub_opinions": ["https://www.courtlistener.com/api/rest/v4/opinions/21/"],
    },
}
OPINIONS = {
    "11": {
        "type": "020lead",
        "html_with_citations": '<p>Intro. <span class="star-pagination">*1312</span> It is a rule that the claims of a '
        'patent define the invention<sup>4</sup> and its limits. <span class="star-pagination">*1313</span> Words '
        "carry their ordinary and customary meaning to a skilled reader.</p>",
        "plain_text": "",
    },
    "12": {
        "type": "040dissent",
        "html_with_citations": "<p>I would hold that dictionaries always control the outcome.</p>",
        "plain_text": "",
    },
    "21": {"type": "010combined", "html_with_citations": "", "plain_text": "The strength of the mark is one factor."},
}

# In the shape the search documentation shows.
FOUND = [
    {
        "cluster_id": 1,
        "caseName": "Phillips v. AWH Corp.",
        "citation": ["75 U.S.P.Q.2d 1321", "415 F.3d 1303"],
        "court_citation_string": "Fed. Cir.",
        "court_id": "cafc",
        "dateFiled": "2005-07-12",
        "docketNumber": "03-1269",
        "absolute_url": "/opinion/1/phillips/",
        "sibling_ids": [11, 12],
        "citeCount": 9000,
        "status": "Published",
        "opinions": [{"id": 11, "snippet": "the <mark>claims</mark> of a\n patent"}],
    },
    {
        "cluster_id": 2,
        "caseName": "Polaroid Corp. v. Polarad Electronics Corp.",
        "citation": [],
        "court_citation_string": "2d Cir.",
        "dateFiled": "1961-02-28",
        "docketNumber": "No. 123",
        "absolute_url": "/opinion/2/polaroid/",
        "sibling_ids": [21],
        "citeCount": None,
        "status": "Unpublished",
        "opinions": [],
    },
]


class FakeCourtListener:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.limit_after: int | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.limit_after is not None and len(self.requests) >= self.limit_after:
            return httpx.Response(429, headers={"retry-after": "90"}, json={"detail": "throttled"})
        self.requests.append(request)
        if request.headers["authorization"] != "Token good":
            return httpx.Response(401, json={})
        if "citation-lookup" in request.url.path:
            text = parse_qs(request.content.decode())["text"][0]
            rows, offset = [], 0
            for line in text.split("\n"):
                hit = CASES.get(line)
                rows.append(
                    {
                        "citation": line,
                        "start_index": offset,
                        "end_index": offset + len(line),
                        "status": 200 if hit else 404,
                        "clusters": [hit] if hit else [],
                    }
                )
                offset += len(line) + 1
            return httpx.Response(200, json=rows)
        if "/search/" in request.url.path:
            return httpx.Response(200, json={"count": len(FOUND), "results": FOUND})
        if "/courts/" in request.url.path:
            return httpx.Response(200, json={"id": "scotus"})
        number = re.search(r"opinions/(\d+)/", request.url.path)
        assert number
        return httpx.Response(200, content=json.dumps(OPINIONS[number.group(1)]))


@pytest.fixture
def court(monkeypatch):
    fake = FakeCourtListener()
    monkeypatch.setattr(
        app_module, "CourtListener", lambda token: CourtListener(token, transport=httpx.MockTransport(fake))
    )
    monkeypatch.setattr(app_module, "test_key", lambda provider, key: None)
    return fake


@pytest.fixture
def config(tmp_path):
    key = Fernet.generate_key().decode()
    return Config(local=True, session_secret=key, encryption_key=key, data_dir=tmp_path)


@pytest.fixture
def client(config, court):
    app = create_app(config, SqliteStore(config.data_dir / "test.db"))
    with TestClient(app) as client:
        client.put("/api/keys", json={"service": "courtlistener", "key": "good"})
        court.requests.clear()  # saving the token tests it
        yield client
