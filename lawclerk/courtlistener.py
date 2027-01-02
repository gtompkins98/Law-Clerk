"""Client for Free Law Project's CourtListener API.

A citation check sends only citation strings such as "517 U.S. 370", never the brief's own words. A legal
question also sends the searches that the AI model writes.
Limits on a free account are 5 requests a minute, 50 an hour and 125 a day, so the caller
is told when to come back rather than being made to wait here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

BASE = "https://www.courtlistener.com"
LOOKUP_BATCH = 60  # the service looks up at most 60 citations a minute

# The ids of the federal courts that a search can be limited to.
COURTS = {
    *"scotus cafc cadc ca1 ca2 ca3 ca4 ca5 ca6 ca7 ca8 ca9 ca10 ca11 almd alnd alsd akd azd ared arwd cacd".split(),
    *"caed cand casd cod ctd ded dcd flmd flnd flsd gamd gand gasd hid idd ilcd ilnd ilsd innd insd iand iasd".split(),
    *"ksd kyed kywd laed lamd lawd med mdd mad mied miwd mnd msnd mssd moed mowd mtd ned nvd nhd njd nmd nyed".split(),
    *"nynd nysd nywd nced ncmd ncwd ndd ohnd ohsd oked oknd okwd ord paed pamd pawd rid scd sdd tned tnmd".split(),
    *"tnwd txed txnd txsd txwd utd vtd vaed vawd waed wawd wvnd wvsd wied wiwd wyd".split(),
}


class CourtListenerError(Exception):
    """One request failed. Trying again later can work."""


class CourtListenerAccessError(CourtListenerError):
    """The token is missing or wrong."""


class RateLimited(CourtListenerError):
    def __init__(self, until: datetime):
        super().__init__("CourtListener's request limit was reached.")
        self.until = until


@dataclass
class Lookup:
    status: int  # 200 found, 300 several matches, 400 unknown reporter, 404 not found
    clusters: list[dict[str, Any]]


class CourtListener:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(
            base_url=BASE,
            headers={"Authorization": f"Token {token}", "User-Agent": "law-clerk"},
            timeout=60,
            transport=transport,
        )

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as error:
            raise CourtListenerError("CourtListener could not be reached.") from error
        if response.status_code in (401, 403):
            raise CourtListenerAccessError("CourtListener did not accept your token.")
        if response.status_code == 429:
            raise RateLimited(_wait_until(response))
        if response.status_code >= 400:
            raise CourtListenerError(f"CourtListener returned an error ({response.status_code}).")
        try:
            return response.json()
        except ValueError as error:
            raise CourtListenerError("CourtListener returned something unreadable.") from error

    def test_token(self) -> None:
        """Make one small request. CourtListener refuses a wrong token whatever is asked for."""
        self._request("GET", "/api/rest/v4/courts/scotus/", params={"fields": "id"})

    def look_up(self, cites: list[str]) -> dict[str, Lookup]:
        """Look up reporter citations. A citation missing from the result was not looked up."""
        lines = cites[:LOOKUP_BATCH]
        text = "\n".join(lines)
        rows = self._request("POST", "/api/rest/v4/citation-lookup/", data={"text": text})
        starts: dict[int, str] = {}
        offset = 0
        for line in lines:
            starts[offset] = line
            offset += len(line) + 1
        results = {}
        for row in rows:
            cite = starts.get(row.get("start_index", -1)) or _same_cite(row.get("citation", ""), lines)
            if cite and row.get("status") in (200, 300, 400, 404):
                results[cite] = Lookup(row["status"], [_slim(c) for c in row.get("clusters") or []])
        return results

    def opinion(self, opinion_id: str) -> dict[str, str]:
        fields = "id,type,html_with_citations,plain_text"
        data = self._request("GET", f"/api/rest/v4/opinions/{opinion_id}/", params={"fields": fields})
        return {
            "type": str(data.get("type") or ""),
            "html": data.get("html_with_citations") or "",
            "plain": data.get("plain_text") or "",
        }

    def search(self, query: str, by_meaning: bool, courts: list[str], after: str) -> list[dict[str, Any]]:
        """Search decisions. Nonprecedential ones are included, and say so in their status."""
        params = {"type": "o", "q": query, "stat_Published": "on", "stat_Unpublished": "on", "stat_Unknown": "on"}
        params |= {"semantic": "true"} if by_meaning else {"order_by": "score desc"}
        if courts:
            params["court"] = " ".join(courts)
        if after:
            params["filed_after"] = after
        data = self._request("GET", "/api/rest/v4/search/", params=params)
        return [_result(row) for row in data.get("results") or []]


def _result(row: dict[str, Any]) -> dict[str, Any]:
    path = str(row.get("absolute_url") or "")
    opinions = row.get("opinions") or []
    cites = [str(cite) for cite in row.get("citation") or []]
    # Courts cite the official reporters, so prefer those to U.S.P.Q. and the like.
    official = [c for series in (r" U\.S\. ", r" F\.", r" S\. Ct\. ") for c in cites if re.search(series, c)]
    number = str(row.get("docketNumber") or "")
    court = str(row.get("court_citation_string") or "")
    snippet = next((str(o["snippet"]) for o in opinions if o.get("snippet")), "")
    return {
        "case": str(row.get("cluster_id") or ""),
        "name": row.get("caseName") or row.get("caseNameFull") or "",
        "cite": (official or cites or [f"No. {number.removeprefix('No. ')}" if number else ""])[0],
        "court": "" if court == "SCOTUS" else court,
        "date": str(row.get("dateFiled") or ""),
        "url": BASE + path if path.startswith("/opinion/") else "",
        "opinions": [str(i) for i in row.get("sibling_ids") or [o["id"] for o in opinions if o.get("id")]],
        "cited": int(row.get("citeCount") or 0),
        "status": str(row.get("status") or ""),
        "snippet": " ".join(re.sub(r"<[^>]+>", "", snippet).split())[:400],
    }


def _same_cite(cite: str, lines: list[str]) -> str | None:
    wanted = re.sub(r"[\s.]", "", cite).lower()
    return next((line for line in lines if re.sub(r"[\s.]", "", line).lower() == wanted), None)


def _slim(cluster: dict[str, Any]) -> dict[str, Any]:
    """Keep only what the report needs. Opinion links become bare ids, never URLs to follow."""
    ids = [re.search(r"/opinions/(\d+)/?$", str(url)) for url in cluster.get("sub_opinions") or []]
    path = str(cluster.get("absolute_url") or "")
    return {
        "id": str(cluster.get("id") or ""),
        "name": cluster.get("case_name") or cluster.get("case_name_full") or cluster.get("case_name_short") or "",
        "full_name": cluster.get("case_name_full") or "",
        "date": str(cluster.get("date_filed") or ""),
        "url": BASE + path if path.startswith("/opinion/") else "",
        "opinions": [match.group(1) for match in ids if match],
    }


def _wait_until(response: httpx.Response) -> datetime:
    now = datetime.now(UTC)
    until = now + timedelta(seconds=60)
    try:
        stamp = response.json().get("wait_until")
        if stamp:
            until = datetime.fromisoformat(str(stamp))
            until = until if until.tzinfo else until.replace(tzinfo=UTC)
            return max(until, now + timedelta(seconds=1))
    except (ValueError, AttributeError):
        pass
    after = response.headers.get("retry-after", "")
    if after.isdigit():
        until = now + timedelta(seconds=int(after) + 1)
    elif after:
        try:
            until = parsedate_to_datetime(after)
        except ValueError:
            pass
    return until
