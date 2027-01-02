"""Run a check one small step at a time.

The browser asks for each step. That keeps Cloud Run simple (no background workers), lets a
check pause when CourtListener's limits are reached, and lets it pick up where it left off.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime

from .citations import Extraction
from .courtlistener import (
    LOOKUP_BATCH,
    CourtListener,
    CourtListenerAccessError,
    CourtListenerError,
    RateLimited,
)
from .models import BY_ID, ModelAccessError, ModelError
from .names import compare_names, misspelled
from .quotes import OpinionText, find_quote, pages_in_pin, parse_opinion
from .store import Record, Store
from .support import judge, kind_label, too_long

# Raise this when a change would give a finished report different results, such as a new prompt or a
# new way of reading citations. Reports made under a lower number are marked as out of date.
RULES = 2
MAX_TRIES = 3
LEASE_SECONDS = 700


def new_records(extraction: Extraction) -> list[Record]:
    records = []
    for authority in extraction.authorities:
        record = asdict(authority)
        checkable = authority.kind == "case" and not authority.unverifiable
        record |= {
            "lookup": "pending" if checkable else "skipped",
            "text": "pending" if checkable else "skipped",
            "ai": "pending" if checkable else "skipped",
            "case": None,
            "tries": 0,
            "error": "",
        }
        records.append(record)
    return records


# The same volume and page in another series of the reporter is the likeliest slip.
SERIES = [
    ["F.", "F.2d", "F.3d", "F.4th"],
    ["F. Supp.", "F. Supp. 2d", "F. Supp. 3d"],
    ["S.W.", "S.W.2d", "S.W.3d"],
    ["P.", "P.2d", "P.3d"],
    ["So.", "So. 2d", "So. 3d"],
    ["A.", "A.2d", "A.3d"],
    ["N.E.", "N.E.2d", "N.E.3d"],
    ["N.W.", "N.W.2d"],
    ["S.E.", "S.E.2d"],
]


def other_series(cite: str) -> list[str]:
    """214 F.2d 770 gives 214 F. 770, 214 F.3d 770 and 214 F.4th 770."""
    parts = re.fullmatch(r"(\d+) (.+) (\d+)", cite)
    if not parts:
        return []

    def plain(reporter: str) -> str:
        return re.sub(r"[\s.]", "", reporter).lower()

    for family in SERIES:
        if plain(parts[2]) in map(plain, family):
            return [f"{parts[1]} {name} {parts[3]}" for name in family if plain(name) != plain(parts[2])]
    return []


def slug(cite: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", cite.lower()).strip("-")


def load_opinions(store: Store, ids: list[str], courtlistener: Callable[[], CourtListener] | None) -> list[OpinionText]:
    """The text of each opinion in a case, kept after the first time. With no courtlistener, only kept ones."""
    opinions = []
    for opinion_id in ids:
        data = store.cache_get(f"opinions/{opinion_id}")
        if data is None:
            if not courtlistener:
                raise CourtListenerError("The opinion is no longer stored.")
            data = courtlistener().opinion(opinion_id)
            store.cache_put(f"opinions/{opinion_id}", data)
        opinions.append(parse_opinion(data["type"], data["html"], data["plain"]))
    return sorted((o for o in opinions if o.text.strip()), key=lambda opinion: opinion.kind)


class Checker:
    def __init__(
        self,
        store: Store,
        check: Record,
        courtlistener: Callable[[], CourtListener],
        model_key: Callable[[str], str],
    ):
        self.store = store
        self.check = check
        self.id = check["id"]
        self._courtlistener = courtlistener
        self._model_key = model_key

    def step(self) -> Record:
        """Do one unit of work and return the fields that changed on the check."""
        fields = self._step()
        self.store.update_check(self.id, fields)
        return fields

    def _step(self) -> Record:
        records = self.store.authorities(self.id)
        limited: RateLimited | None = None
        try:
            if any(r["lookup"] == "pending" for r in records):
                try:
                    return self._look_up(records)
                except RateLimited as error:
                    limited = error
            # Finish cases whose text is already here before asking for more, so that a
            # CourtListener limit does not hold up the AI review.
            if self.check.get("model"):
                for number, record in enumerate(records):
                    if record["text"] == "done" and record["ai"] == "pending":
                        return self._judge(number, record)
            if limited:
                raise limited
            for number, record in enumerate(records):
                if record["lookup"] == "done" and record["text"] == "pending":
                    return self._read(number, record)
        except RateLimited as error:
            return {"status": "waiting", "until": error.until.astimezone(UTC).isoformat(), "message": str(error)}
        except (CourtListenerAccessError, ModelAccessError) as error:
            return {"status": "paused", "message": f"{error} Check your key in Settings, then resume."}
        return {"status": "done", "message": "", "finished": datetime.now(UTC).isoformat()}

    # --- Does the case exist? -------------------------------------------------------

    def _look_up(self, records: list[Record]) -> Record:
        wanted: list[str] = []
        known: dict[str, Record] = {}
        for record in records:
            if record["lookup"] != "pending":
                continue
            for cite in record.get("others") or record["cites"]:
                cached = self.store.cache_get(f"citations/{slug(cite)}")
                if cached:
                    known[cite] = cached
                elif len(wanted) < LOOKUP_BATCH:
                    wanted.append(cite)
        if wanted:
            try:
                found = self._courtlistener().look_up(wanted)
            except (RateLimited, CourtListenerAccessError):
                raise
            except CourtListenerError as error:
                failures = self.check.get("failures", 0) + 1
                if failures >= MAX_TRIES:
                    return {"status": "paused", "message": f"{error} Resume to try again.", "failures": 0}
                return {"status": "running", "failures": failures}
            for cite in wanted:
                if cite in found:
                    known[cite] = asdict(found[cite])
                    if found[cite].status == 200:
                        self.store.cache_put(f"citations/{slug(cite)}", known[cite])
                else:
                    # Sent but not recognized as a citation at all.
                    known[cite] = {"status": 400, "clusters": []}
        for number, record in enumerate(records):
            cites = record.get("others") or record["cites"]
            if record["lookup"] == "pending" and all(cite in known for cite in cites):
                if record.get("others"):
                    self._settle_other(record, dict(zip(cites, [known[cite] for cite in cites], strict=True)))
                else:
                    self._settle(record, [known[cite] for cite in cites])
                    self._try_others(record)
                self.store.save_authority(self.id, number, record)
        return {"status": "running", "message": "", "failures": 0}

    def _settle(self, record: Record, lookups: list[Record]) -> None:
        """Choose the case at the citation and compare it with the one the brief named."""
        record["lookup"] = "done"
        clusters = [cluster for lookup in lookups for cluster in lookup["clusters"]]
        if not clusters:
            unknown = all(lookup["status"] == 400 for lookup in lookups)
            record["found"] = "unknown_reporter" if unknown else "not_found"
            record["text"] = record["ai"] = "skipped"
            return
        order = {"same": 0, "partial": 1, "different": 2}
        ranked = [(compare_names(record["name"], c["name"], c.get("full_name", "")), c) for c in clusters]
        match, best = min(ranked, key=lambda pair: order[pair[0]])
        record["found"] = "found"
        record["name_match"] = match
        record["case"] = best
        record["missing_cites"] = [
            cite for cite, lookup in zip(record["cites"], lookups, strict=True) if not lookup["clusters"]
        ]
        record["split_cites"] = any(
            lookup["clusters"] and best["id"] not in {c["id"] for c in lookup["clusters"]} for lookup in lookups
        )
        if match == "different" or not best["opinions"]:
            # Comparing quotations with some other case would only mislead.
            record["text"] = "skipped" if match == "different" else "unavailable"
            record["ai"] = "skipped"

    def _try_others(self, record: Record) -> None:
        """When a citation leads nowhere, or to some other case, look in the reporter's other series."""
        astray = record["found"] == "not_found" or record.get("name_match") == "different"
        others = other_series(record["cites"][0]) if len(record["cites"]) == 1 and " v. " in record["name"] else []
        if astray and others:
            record["others"], record["lookup"] = others, "pending"

    def _settle_other(self, record: Record, lookups: dict[str, Record]) -> None:
        record["lookup"] = "done"
        record["others"] = []
        for cite, lookup in lookups.items():
            for case in lookup["clusters"]:
                same_year = not record["year"] or case["date"][:4] == record["year"]
                if same_year and compare_names(record["name"], case["name"], case.get("full_name", "")) == "same":
                    record["corrected"] = {"cite": cite, "instead": record["case"]}
                    record |= {"found": "found", "name_match": "same", "case": case}
                    record |= {"missing_cites": [], "split_cites": False}
                    record["text"] = "pending" if case["opinions"] else "unavailable"
                    record["ai"] = "pending" if case["opinions"] else "skipped"
                    return

    # --- Do the quotations match? ---------------------------------------------------

    def _opinions(self, record: Record, fetch: bool) -> list[OpinionText]:
        return load_opinions(self.store, record["case"]["opinions"], self._courtlistener if fetch else None)

    def _read(self, number: int, record: Record) -> Record:
        try:
            opinions = self._opinions(record, fetch=True)
        except (RateLimited, CourtListenerAccessError):
            raise
        except CourtListenerError as error:
            record["tries"] += 1
            if record["tries"] >= MAX_TRIES:
                record["text"], record["ai"], record["error"] = "failed", "skipped", str(error)
            self.store.save_authority(self.id, number, record)
            return {"status": "running", "message": ""}
        record["tries"] = 0
        if opinions:
            for use in record["uses"]:
                use["quote_results"] = [self._compare(quote, use, opinions) for quote in use["quotes"]]
            record["text"] = "done"
            if not self.check.get("model"):
                record["ai"] = "skipped"
            elif too_long(opinions):
                record["ai"], record["error"] = "failed", "This opinion is too long for the AI review."
            elif not any(use["proposition"] for use in record["uses"]):
                record["ai"] = "skipped"
        else:
            record["text"], record["ai"] = "unavailable", "skipped"
        self.store.save_authority(self.id, number, record)
        return {"status": "running", "message": ""}

    @staticmethod
    def _compare(quote: str, use: Record, opinions: list[OpinionText]) -> Record:
        found = find_quote(quote, opinions)
        result = {
            "quote": quote,
            "status": found.status,
            "passage": found.passage,
            "sentence": found.sentence,
            "page": found.page,
            "kind": kind_label(found.kind) if found.kind else "",
            "separate": found.kind[:3] in ("030", "035", "040"),
            # Firestore does not store lists inside lists.
            "diff": [{"side": side, "text": text} for side, text in found.diff or []],
            "wrong_page": False,
        }
        pins = pages_in_pin(use["pin"])
        numbered = {int(label) for opinion in opinions for _, label in opinion.pages}
        # Star pages can come from a different reporter, so only compare when the pin is among them.
        if found.page and pins & numbered:
            covered = set(range(int(found.page), int(found.page_end or found.page) + 1))
            result["wrong_page"] = not covered & pins
        return result

    # --- Does the case support the point? -------------------------------------------

    def _judge(self, number: int, record: Record) -> Record:
        model = BY_ID.get(self.check["model"])
        try:
            if model is None:
                raise ModelAccessError("The model chosen for this check is no longer offered.")
            opinions = self._opinions(record, fetch=False)
            findings = judge(model, self._model_key(model.provider), record, opinions)
        except ModelAccessError:
            raise
        except (ModelError, CourtListenerError) as error:
            record["tries"] += 1
            if record["tries"] >= MAX_TRIES:
                record["ai"], record["error"] = "failed", str(error)
            self.store.save_authority(self.id, number, record)
            return {"status": "running", "message": ""}
        for position, finding in findings.items():
            record["uses"][position]["finding"] = finding
        record["ai"], record["tries"] = "done", 0
        self.store.save_authority(self.id, number, record)
        return {"status": "running", "message": ""}


# --- What to tell the reader -----------------------------------------------------------

# "partial" means that nothing is wrong so far, but support for the brief's point was not judged.
LEVELS = ["problem", "look", "unchecked", "partial", "clear"]


# The kinds of comment in the report. Anything without a topic is about the citation itself.
KINDS = {"quote": "quotations", "support": "substance", "passage": "substance", "summary": "substance"}


def assess(record: Record) -> Record:
    """Add flags, an overall level and whether work remains. Used each time a report is shown."""
    flags: list[Record] = []

    def flag(level: str, text: str, use: int | None = None, topic: str = "") -> None:
        """A flag about one use names it by position. The rest are about the authority itself."""
        kind = KINDS.get(topic, "citation")
        flags.append({"level": level, "text": text, "use": use, "topic": topic, "kind": kind})

    if record["kind"] == "statute":
        status = record["section_status"]
        if status == "missing":
            flag("problem", record["section_note"])
        elif status == "repealed":
            flag("look", record["section_note"])
        elif status == "unchecked":
            flag("unchecked", record["section_note"])
        else:
            flag("partial", "This section exists. What it says was not compared with the brief.", topic="passage")
    elif record["unverifiable"]:
        flag("unchecked", record["unverifiable"])
    elif record.get("found") == "not_found":
        flag(
            "problem",
            "No case was found at this citation. Confirm it on Westlaw or Lexis, because "
            "CourtListener does not have every decision.",
        )
    elif record.get("found") == "unknown_reporter":
        flag("problem", "This is not a citation CourtListener recognizes. Check the reporter abbreviation.")
    elif record.get("found") == "found":
        _assess_case(record, flag)

    if record.get("found") == "found" and record["text"] == "done" and record["ai"] != "pending":
        for number, use in enumerate(record["uses"]):
            if not use.get("finding"):
                flag("partial", _without_ai(use), number, "summary")

    pending = "pending" in (record["lookup"], record["text"], record["ai"])
    # A case judged everywhere it supports a point is not held back by a passing mention.
    counted = [f for f in flags if f["topic"] != "summary" or record["ai"] != "done"]
    level = min((f["level"] for f in counted), key=LEVELS.index, default="clear")
    return record | {
        "flags": flags,
        "level": "pending" if pending and level != "problem" else level,
        "pending": pending,
    }


def _without_ai(use: Record) -> str:
    results = use.get("quote_results", [])
    if results and all(result["status"] in ("exact", "altered") for result in results):
        matched = "the quotation matches" if len(results) == 1 else "the quotations match"
        return f"The case exists and {matched}. Whether it supports this statement was not checked."
    return "The case exists. Whether it supports this statement was not checked."


# What a verdict means depends on how the brief uses the case.
VERDICT_FLAGS = {
    "relied_on": {
        "does_not": ("problem", "The case may not support this point."),
        "partly": ("look", "The case may support only part of this point."),
    },
    "distinguished": {
        "does_not": ("problem", "The case may not differ in the way the brief says."),
        "partly": ("look", "The case may bear out only part of the difference the brief describes."),
    },
    # A case that fails to support someone else's argument is not a mistake in the brief.
    "others_argument": {},
    "contrary": {
        "does_not": ("problem", "The case may not go the other way, as the brief says it does."),
        "partly": ("look", "The case may go the other way only in part."),
    },
    "described": {
        "does_not": ("problem", "The brief may not describe this case accurately."),
        "partly": ("look", "The brief's description of this case may be incomplete."),
    },
}
UNCLEAR = ("look", "The AI model could not tell whether the case bears out what the brief says.")
PARENTHETICAL_FLAGS = {
    "inaccurate": ("problem", "The parenthetical may not describe this case accurately."),
    "partly": ("look", "The parenthetical may overstate this case or leave something out."),
    "unclear": ("look", "The AI model could not tell whether the parenthetical is accurate."),
}


def _assess_case(record: Record, flag: Callable[..., None]) -> None:
    case = record["case"]
    if record["name_match"] == "different":
        flag("problem", f"This citation belongs to a different case: {case['name']} ({case['date'][:4]}).")
        return
    if record.get("corrected"):
        wrong = record["corrected"]["instead"]
        leads = f"leads to {wrong['name'].rstrip('.')} ({wrong['date'][:4]})" if wrong else "leads to no case"
        text = f"{record['cites'][0]} {leads}. The case the brief names is at {record['corrected']['cite']}, "
        flag("problem", text + "and the rest of this entry is about that case.")
    spelling = misspelled(record["name"], case["name"], case.get("full_name", ""))
    if spelling:
        flag("look", f"The brief spells a party “{spelling[0]}”, but CourtListener has “{spelling[1]}”.")
    elif record["name_match"] == "partial":
        caption = case["name"].rstrip(".")
        flag("look", f"The case at this citation is captioned {caption}. Confirm that it is the same case.")
    if record["year"] and case["date"] and record["year"] != case["date"][:4]:
        flag("look", f"The brief says {record['year']}, but this case is dated {case['date'][:4]}.")
    if record["split_cites"]:
        flag("problem", "The parallel citations lead to different cases.")
    for cite in record["missing_cites"]:
        flag("look", f"No case was found at the parallel citation {cite}.")

    for number, use in enumerate(record["uses"]):
        for result in use.get("quote_results", []):
            short = _shorten(result["quote"])
            if result["status"] == "missing":
                flag("problem", f"“{short}” was not found in the opinion.", number, "quote")
            elif result["status"] == "close":
                flag(
                    "problem", f"“{short}” does not match the opinion word for word.{_changes(result)}", number, "quote"
                )
            if result["wrong_page"]:
                flag("look", f"“{short}” is on page {result['page']}, not {use['pin']}.", number, "page")
            if result["separate"] and not use["writing"]:
                kind = result["kind"].lower()
                text = f"“{short}” comes from a separate opinion ({kind}), and the brief does not say so."
                flag("problem", text, number, "quote")
        finding = use.get("finding")
        if finding and finding.get("passage_failed"):
            text = "The AI model quoted language that is not in the opinion, so do not rely on its view here."
            flag("look", text, number, "passage")
        elif finding:
            # Checks made before uses were recorded treated every case as relied on.
            verdicts = VERDICT_FLAGS[finding.get("use", "relied_on")] | {"unclear": UNCLEAR}
            for found in (
                verdicts.get(finding["verdict"]),
                PARENTHETICAL_FLAGS.get(finding.get("parenthetical", "none")),
            ):
                if found:
                    flag(*found, number, "support")
            if finding.get("beyond"):
                flag("look", f"The case may not support “{finding['beyond']}”.", number, "support")
            if finding.get("signal"):
                flag("look", f"Another signal may fit better here: {finding['signal'].rstrip(',')}", number, "support")
    if record["text"] == "unavailable":
        text = "CourtListener has no text for this opinion, so nothing beyond the citation was checked."
        flag("unchecked", text, topic="passage")
    elif record["text"] == "failed":
        flag("unchecked", f"The opinion could not be read. {record['error']}", topic="passage")
    if record["ai"] == "failed":
        flag("unchecked", f"The AI review did not finish. {record['error']}", topic="passage")


def _changes(result: Record) -> str:
    """Name the differences when there are only one or two, such as "request" for "inquest"."""
    runs = [(run["side"], run["text"].strip(' ,.;:“”"')) for run in result["diff"]]
    said = []
    position = 0
    while position < len(runs):
        side, text = runs[position]
        following = runs[position + 1] if position + 1 < len(runs) else ("", "")
        if side == "quote" and following[0] == "source":
            said.append(f"The brief has “{text}” where the opinion has “{following[1]}”.")
            position += 1
        elif side == "quote":
            said.append(f"The brief adds “{text}”.")
        elif side == "source":
            said.append(f"The brief leaves out “{text}”.")
        position += 1
    return " " + " ".join(said) if len(said) <= 2 and len(" ".join(said)) <= 240 else ""


def _shorten(text: str) -> str:
    words = text.split()
    return text if len(words) <= 9 else " ".join(words[:8]) + " …"
