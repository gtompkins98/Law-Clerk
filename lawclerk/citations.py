"""Find the authorities a brief cites, and what the brief says each one stands for."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from eyecite import get_citations
from eyecite.models import (
    CaseCitation,
    CitationBase,
    FullCaseCitation,
    FullJournalCitation,
    FullLawCitation,
    IdCitation,
    ShortCaseCitation,
    SupraCitation,
    UnknownCitation,
)

from .documents import Stream
from .statutes import LANHAM_TO_CODE, check_section
from .text import VERSUS, name_before, sentence_starts, short_name_before

# Every replacement is one character for one character, so offsets still line up.
PLAIN = str.maketrans({"–": "-", "—": "-", "‑": "-", "\u00a0": " ", "\u2009": " ", "\u202f": " ", "’": "'"})

DATABASES = re.compile(r"\b(?:WL|LEXIS)\b")
AGENCY_REPORTERS = re.compile(r"U\.?\s?S\.?\s?P\.?\s?Q")
RECORD_CITE = re.compile(
    r"\b(?:D\.\s?I\.|Dkt\.|ECF\s+No|Doc\.\s+\d|Exs?\.\s|Decl\.|Compl\.|Tr\.\s|Dep\.|J\.?A\.?\s?\d|Appx|A\d{2,})"
)
AGENCY_PROCEEDING = re.compile(r"\b(?:IPR|PGR|CBM|DER)\s?(\d{4})-(\d{5})\b")
PAPER = re.compile(r",?\s*(?:Paper|Pap\.)\s*(?:No\.\s*)?\d+(?:,?\s*at\s+\d+(?:-\d+)?)?")
TTAB_PROCEEDING = re.compile(r"\b(Opposition|Cancellation)\s+No\.\s+([\d,-]*\d)", re.I)
LANHAM_SECTION = re.compile(
    r"(?:Lanham\s+Act\s+(?:§|[Ss]ections?)\s*(\d+[AB]?)((?:\([^)\s]{1,4}\))*)"
    r"|(?:§|[Ss]ection)\s*(\d+[AB]?)((?:\([^)\s]{1,4}\))*)\s+of\s+the\s+Lanham\s+Act)"
)
MORE_SECTIONS = re.compile(
    r"\s*(?:,\s*(?:and\s+|or\s+|&\s*)?|and\s+|or\s+|&\s*|-\s*)(\d+[a-zA-Z]?)((?:\([^)\s]{1,4}\))*)(?!\s*(?:F\.|U\.|S\.|\d))"
)
AT_PIN = re.compile(r"\s*(?:,?\s*at\s+)(\*?\d+(?:-\d+)?(?:,\s*\d+(?:-\d+)?(?!\s+[A-Z]))*(?:\s*nn?\.\s?\d+)?)")
SIGNAL_WORDS = re.compile(r"\b(?:see|also|cf|accord|but|eg|in|e\.g\.)\b", re.I)
MONTH_DAY = re.compile(r"\b(?:Jan|Feb|Mar|Apr|May|June?|July?|Aug|Sept?|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s*$")
SIGNALS_ONLY = re.compile(
    r"[\s;,.]*(?:(?:see also|see|accord|cf\.|e\.g\.,?|and|also|citing|quoting|but see|&)[\s,]*)*", re.I
)
TRAILING_SIGNAL = re.compile(r"(?:[,;]?\s+(?:see,?|see also,?|accord|cf\.|e\.g\.,?|citing|quoting))+\s*$", re.I)
# Common reporters by their letters and digits alone, so that slips such as "F.3rd" can still be looked up.
REPORTERS = {
    re.sub(r"[\s.']", "", name).lower(): name
    for name in [
        *["U.S.", "S. Ct.", "L. Ed.", "L. Ed. 2d", "F.", "F.2d", "F.3d", "F.4th", "F. Supp.", "F. Supp. 2d"],
        *["F. Supp. 3d", "F. App'x", "F.R.D.", "B.R.", "S.W.2d", "S.W.3d", "N.E.2d", "N.E.3d", "N.W.2d", "P.2d"],
        *["P.3d", "A.2d", "A.3d", "So. 2d", "So. 3d", "S.E.2d", "N.Y.S.2d", "Cal. Rptr. 2d", "Cal. Rptr. 3d", "WL"],
    ]
}
LOOSE_CITE = re.compile(
    r"(?<![\w.])(\d{1,4})\s+([A-Z][A-Za-z.'\s]{0,14}?(?:\d(?:d|nd|rd|th))?[.,]{0,2})\s+(\d{1,7})(?!\w)"
)
COURT_YEAR = re.compile(
    r"\((?P<court>[A-Z\d][\w.,'& ]{0,45}?[\s,.]+)?(?:[A-Z][a-z]{2,8}\.?\s*\d{1,2},\s*)?(?:1[789]|20)\d{2}\)"
)
ALL_NAME = re.compile(r"(?:(?:[A-Z&][\w.,'&-]*|of|the|and)\s*)+")
CITE_LIKE = re.compile(
    r",\s+(?:(?:Civ|Case|Cause|C\.A|Nos?\b)[^(;]{0,20}?\d[\w:.-]*(?:,\s+(?:slip op|\d{4}\s+[A-Z])[^(;]*)?"
    r"|\d{1,4}\s+[A-Z][\w.' ]{0,25}?\s+\d{1,7}(?:,\s*\*?[\d-]+)*|slip op[^(;]*)"
)
SECONDARY = re.compile(r"§|\bed\.|Restatement|Treatise|Am\. Jur|C\.J\.S|\bsupp\.\s", re.I)
UNREAD = "The app could not read this citation, so nothing about it was checked. Check it by hand."

SIGNAL = re.compile(
    r"(?:^|(?<=[\s(;,.”\"]))(but see,? e\.g\.|but see|but cf\.|see,? e\.g\.|see also|see generally"
    r"|see|accord|cf\.|contra|compare|e\.g\.)[\s,]*$",
    re.I,
)
OTHER_WRITING = re.compile(r"\b(dissent|concurr|plurality)", re.I)


@dataclass
class Quote:
    text: str
    start: int
    end: int
    block: bool = False


@dataclass
class Use:
    """One place where the brief cites an authority."""

    where: str
    cite: str
    pin: str
    proposition: str
    context: str
    quotes: list[str]
    # The brief's own words, unaltered, that the citation is offered to support.
    statement: str = ""
    # Citations that support the same statement share a group. Groups sort in reading order.
    group: str = ""
    order: int = 0
    writing: str = ""  # "dissent", "concurr" or "plurality" when the brief says so
    parenthetical: str = ""
    signal: str = ""  # "see", "cf." and so on, in lower case


@dataclass
class Authority:
    kind: str  # "case", "statute" (U.S. Code), "law" (other statutes and rules), "agency" or "other"
    name: str
    cites: list[str]
    year: str = ""
    court: str = ""
    uses: list[Use] = field(default_factory=list)
    # Set when the source used here cannot contain the authority.
    unverifiable: str = ""
    section_status: str = ""
    section_note: str = ""


@dataclass
class Extraction:
    authorities: list[Authority]
    loose_quotes: list[dict[str, str]]
    unresolved: list[dict[str, str]]


@dataclass
class _Group:
    key: str
    statement: str
    start: int
    end: int
    context: str = ""


@dataclass
class _Mention:
    authority: Authority
    start: int
    end: int
    pin: str
    parenthetical: str
    nested: bool = False
    table: bool = False
    signal: str = ""


def extract(streams: list[Stream]) -> Extraction:
    authorities: list[Authority] = []
    index: dict[str, Authority] = {}
    parsed = []
    for stream in streams:
        plain = stream.text.translate(PLAIN)
        # Straight quotes for eyecite, whose patterns do not know the curly ones.
        found = _find(re.sub("[“”]", '"', plain))
        parsed.append((stream, plain, found))
        _collect_full(stream, plain, found, authorities, index)

    result = Extraction(authorities, [], [])
    for number, (stream, plain, found) in enumerate(parsed):
        mentions = _mentions(stream, plain, found, authorities, index, result)
        _attach(number, stream, plain, mentions, result)
    return result


def _find(text: str) -> list[CitationBase]:
    """Run eyecite, then again with small slips in reporter names repaired where it saw nothing."""
    found = get_citations(text)
    covered = [citation.span() for citation in found]
    repaired = text
    starts: dict[int, int] = {}  # where each repaired citation ends, and where it really starts
    for match in LOOSE_CITE.finditer(text):
        if any(a < match.end() and match.start() < b for a, b in covered):
            continue
        letters = re.sub(r"[\s.,']", "", match.group(2)).lower()
        letters = re.sub(r"^fed(?=\d|supp|appx)", "f", letters.replace("2nd", "2d").replace("3rd", "3d"))
        if letters in REPORTERS:
            cite = f"{match.group(1)} {REPORTERS[letters]} {match.group(3)}"
            if len(cite) > len(match.group()):
                cite = f"{match.group(1)} {REPORTERS[letters].replace(' ', '')} {match.group(3)}"
            # Pad in front, so that every offset after the citation still lines up.
            if len(cite) <= len(match.group()):
                repaired = repaired[: match.start()] + cite.rjust(len(match.group())) + repaired[match.end() :]
                starts[match.end()] = match.start()
    if repaired == text:
        return found
    found = get_citations(repaired)
    for citation in found:
        if citation.span()[1] in starts:
            citation.span_start = starts[citation.span()[1]]
    return found


# --- Full citations -------------------------------------------------------------------


def _cite_text(citation: CitationBase) -> str:
    groups = citation.groups
    return f"{groups['volume']} {groups['reporter']} {groups['page']}"


def _key(cite: str) -> str:
    return re.sub(r"[\s.]", "", cite).lower()


@dataclass
class _Tail:
    end: int
    pin: str = ""
    year: str = ""
    court: str = ""
    parenthetical: str = ""


def _closing(text: str, start: int) -> int:
    """Offset just past the parenthesis that closes the one at `start`."""
    depth = 0
    for position in range(start, min(len(text), start + 1500)):
        if text[position] == "(":
            depth += 1
        elif text[position] == ")":
            depth -= 1
            if depth == 0:
                return position + 1
    return start


PIN = re.compile(
    r"(?:\s*,)?(?:\s*at)?\s+(\*?\d+(?:-\*?\d+)?(?:\s*(?:&\s*)?nn?\.\s?\d+(?:-\d+)?)?"
    r"(?:,\s*\*?\d+(?:-\*?\d+)?(?!\d)(?!\s+[A-Z]))*)"
)


def _read_tail(text: str, end: int) -> _Tail:
    """Read what follows a citation: pin cite, (court year), and parentheticals."""
    tail = _Tail(end)
    pin = PIN.match(text, end)
    if pin and (text[end : end + 1] == "," or " at " in pin.group() or pin.group().startswith("at")):
        # Skip the volume number of a parallel citation: "517 U.S. 370, 116 S. Ct. 1384".
        if not re.match(r"\s+(?:[A-Z][\w.]*\s?){1,4}\d", text[pin.end() :]):
            tail.pin = pin.group(1)
            tail.end = pin.end()
    position = tail.end
    while True:
        opening = re.compile(r"\s*\(").match(text, position)
        if not opening:
            break
        close = _closing(text, opening.end() - 1)
        if close <= opening.end():
            break
        inside = text[opening.end() : close - 1]
        dated = re.search(r"\b((?:1[789]|20)\d{2})\s*$", inside)
        if dated and not tail.year and len(inside) < 60:
            tail.year = dated.group(1)
            tail.court = MONTH_DAY.sub("", inside[: dated.start()]).strip(" ,")
        elif not tail.parenthetical:
            tail.parenthetical = inside
        position = tail.end = close
    return tail


def _collect_full(
    stream: Stream, text: str, found: list[CitationBase], authorities: list[Authority], index: dict[str, Authority]
) -> None:
    previous: tuple[Authority, int] | None = None
    tabled: set[str] = set()  # cases named so far only in the table of authorities
    for citation in found:
        if not isinstance(citation, FullCaseCitation) or not citation.groups.get("page"):
            continue
        start, end = citation.span()
        cite = _cite_text(citation)
        key = _key(cite)
        tail = _read_tail(text, end)
        # "517 U.S. 370, 372, 116 S. Ct. 1384": only pins stand between parallel citations.
        parallel = previous is not None and bool(re.fullmatch(r"[\s,\d*-]*", text[previous[1] : start]))
        authority = index.get(key)
        if authority is None and parallel and previous:
            authority = previous[0]
            authority.cites.append(cite)
            index[key] = authority
        if authority is None:
            authority = Authority("case", _case_name(text, citation), [cite])
            authorities.append(authority)
            index[key] = authority
            if stream.in_table(start):
                tabled.add(key)
        elif key in tabled and not stream.in_table(start):
            # The table runs page numbers and names together, so the text is the better source.
            tabled.remove(key)
            read = name_before(text, start)
            authority.name = read[1] if read else authority.name
        authority.name = authority.name or _case_name(text, citation)
        authority.year = authority.year or tail.year
        authority.court = authority.court or tail.court
        previous = (authority, end)
    for authority in authorities:
        if authority.kind == "case" and not authority.unverifiable:
            authority.unverifiable = _why_unverifiable(authority)


def _case_name(text: str, citation: FullCaseCitation) -> str:
    read = name_before(text, citation.span()[0])
    if read:
        return read[1]
    # eyecite can run back past a line break into a heading, so keep only the last line.
    plaintiff = (citation.metadata.plaintiff or "").split("\n")[-1].strip(" ,")
    defendant = (citation.metadata.defendant or "").split("\n")[-1]
    defendant = re.sub(r",?\s+Nos?\.\s.*$", "", defendant).strip(" ,")
    plaintiff = re.sub(r"^(?:See(?:,? e\.g\.,?| also)?|Cf\.|But see|Accord|Compare|In)\s+(?!re\b)", "", plaintiff)
    if plaintiff and defendant:
        return f"{plaintiff} v. {defendant}"
    if defendant and re.search(
        rf"In re\s+{re.escape(defendant[:20])}", citation.document.plain_text if citation.document else ""
    ):
        return f"In re {defendant}"
    return defendant or plaintiff


def _why_unverifiable(authority: Authority) -> str:
    if all(DATABASES.search(cite) for cite in authority.cites):
        return "Westlaw and Lexis numbers cannot be looked up in CourtListener."
    if all(AGENCY_REPORTERS.search(cite) for cite in authority.cites):
        return "U.S.P.Q. citations, including PTAB and TTAB decisions, cannot be looked up in CourtListener."
    if re.search(r"T\.?T\.?A\.?B|P\.?T\.?A\.?B|B\.?P\.?A\.?I", authority.court):
        return "PTAB and TTAB decisions are not checked yet."
    return ""


# --- Every mention, including short forms ---------------------------------------------


def _short_name_matches(guess: str, authority: Authority) -> bool:
    guess = guess.strip(" ,.").lower()
    return bool(guess) and re.search(rf"\b{re.escape(guess)}\b", authority.name.lower()) is not None


def _mentions(
    stream: Stream,
    text: str,
    found: list[CitationBase],
    authorities: list[Authority],
    index: dict[str, Authority],
    result: Extraction,
) -> list[_Mention]:
    mentions: list[_Mention] = []
    last: _Mention | None = None

    def add(authority: Authority, start: int, end: int, tail: _Tail) -> None:
        nonlocal last
        # A case quoted or cited inside another citation's parenthetical. "Id." skips these.
        nested = any(m.start < start < m.end for m in mentions)
        mention = _Mention(authority, start, tail.end, tail.pin, tail.parenthetical, nested, stream.in_table(start))
        mentions.append(mention)
        if not nested:
            last = mention

    extra = _statutes(text, found, authorities, index) + _agency(text, authorities, index)
    extra += _unread(stream, text, [*found, *extra], authorities, index)
    items: list[tuple[int, int, Any]] = [(c.span()[0], c.span()[1], c) for c in found]
    items += extra
    for start, end, item in sorted(items, key=lambda entry: entry[0]):
        if isinstance(item, Authority):
            tail = _Tail(end) if item.kind in ("statute", "law") else _read_tail(text, end)
            item.year, item.court = item.year or tail.year, item.court or tail.court
            add(item, start, end, tail)
        elif isinstance(item, FullCaseCitation) and item.groups.get("page"):
            authority = index[_key(_cite_text(item))]
            tail = _read_tail(text, end)
            if last and last.authority is authority and not text[last.end : start].strip(" ,"):
                last.end = max(last.end, tail.end)  # the second half of a parallel citation
                last.parenthetical = last.parenthetical or tail.parenthetical
                continue
            read = name_before(text, start)
            add(authority, read[0] if read else _name_start(text, start, authority.name.split(" v. ")[0]), end, tail)
        elif isinstance(item, ShortCaseCitation):
            tail = _short_tail(text, item)
            owner = _resolve_short(item, authorities)
            if owner:
                add(owner, _name_start(text, start, item.metadata.antecedent_guess or ""), end, tail)
            else:
                _unresolved(result, stream, text, start, tail.end, "No full citation for this short form.")
        elif isinstance(item, SupraCitation):
            guess = item.metadata.antecedent_guess or ""
            matches = [a for a in authorities if a.kind == "case" and _short_name_matches(guess, a)]
            if len(matches) == 1:
                add(matches[0], _name_start(text, start, guess), end, _short_tail(text, item))
            elif guess and not re.match(r"(?:note|Part|Section|§)", guess):
                _unresolved(result, stream, text, start, end, "It is unclear which case this refers to.")
        elif isinstance(item, IdCitation):
            tail = _short_tail(text, item)
            if last is None:
                _unresolved(result, stream, text, start, tail.end, "Nothing before this “Id.” to refer to.")
            elif RECORD_CITE.search(text[last.end : start]):
                last = None  # The brief cited the record in between, so "Id." means the record.
            else:
                add(last.authority, start, end, tail)
    return mentions


def _name_start(text: str, start: int, guess: str) -> int:
    """Move back over a short name so that it is not read as part of the sentence before."""
    position = short_name_before(text, start)
    if position < start and guess and guess.strip(" ,.") in text[position:start]:
        return position
    position = text.rfind(guess, max(0, start - 250), start) if guess else -1
    return position if position >= 0 else start


def _short_tail(text: str, citation: CitationBase) -> _Tail:
    end = citation.span()[1]
    tail = _read_tail(text, end)
    pin = getattr(citation.metadata, "pin_cite", None)
    if not tail.pin and isinstance(citation, ShortCaseCitation):
        # The page in "415 F.3d at 1314" is the pin; a range or list may follow it.
        more = re.compile(r"(?:-\d+)?(?:,\s*\d+(?:-\d+)?(?!\s+[A-Z]))*(?:\s*nn?\.\s?\d+)?").match(text, end)
        tail.pin = (pin or citation.groups.get("page") or "") + (more.group() if more else "")
        if more and more.end() > end:
            rest = _read_tail(text, more.end())
            tail.end, tail.parenthetical = rest.end, rest.parenthetical
    elif not tail.pin and pin:
        tail.pin = re.sub(r"^\s*at\s+", "", pin)
    # eyecite can swallow the space after "Id."; the pin is what matters here.
    if isinstance(citation, IdCitation | SupraCitation):
        match = AT_PIN.match(text, len(text[:end].rstrip()))
        if match:
            rest = _read_tail(text, match.end())
            return _Tail(rest.end, match.group(1), "", "", rest.parenthetical)
    return tail


def _resolve_short(citation: CaseCitation, authorities: list[Authority]) -> Authority | None:
    prefix = _key(f"{citation.groups['volume']} {citation.groups['reporter']} ")
    page = citation.groups.get("page") or ""
    candidates = []
    for authority in authorities:
        for cite in authority.cites:
            volume_reporter, _, first = cite.rpartition(" ")
            if _key(volume_reporter) == prefix and first.isdigit() and page.isdigit() and int(first) <= int(page):
                candidates.append((int(first), authority))
    guess = getattr(citation.metadata, "antecedent_guess", None) or ""
    named = [c for c in candidates if _short_name_matches(guess, c[1])]
    pool = named or candidates
    return max(pool, key=lambda c: c[0])[1] if pool else None


def _unresolved(result: Extraction, stream: Stream, text: str, start: int, end: int, reason: str) -> None:
    if stream.in_table(start):
        return
    snippet = " ".join(stream.text[max(0, start - 60) : end + 10].split())
    result.unresolved.append({"where": stream.label_at(start), "text": snippet, "reason": reason})


def _statutes(
    text: str, found: list[CitationBase], authorities: list[Authority], index: dict[str, Authority]
) -> list[tuple[int, int, Authority]]:
    spans: list[tuple[int, int, Authority]] = []

    def statute(title: str, section: str, label: str = "") -> Authority:
        key = f"statute:{title}:{section.lower()}"
        if key not in index:
            status, note = check_section(title, section)
            index[key] = Authority(
                "statute",
                label,
                [f"{title} U.S.C. § {section}"],
                section_status=status,
                section_note=note,
            )
            authorities.append(index[key])
        return index[key]

    for citation in found:
        if isinstance(citation, FullJournalCitation) or (
            isinstance(citation, FullLawCitation) and citation.groups.get("reporter") != "U.S.C."
        ):
            start, end = citation.span()
            law = isinstance(citation, FullLawCitation)
            note = "Only sections of the United States Code are checked." if law else "Articles are not checked."
            spans.append(
                (start, end, _by_hand("law" if law else "other", "", text[start:end], note, authorities, index))
            )
            continue
        if not isinstance(citation, FullLawCitation) or citation.groups.get("reporter") != "U.S.C.":
            continue
        title, section = citation.groups.get("title") or "", citation.groups.get("section") or ""
        section = section.strip(" .,;")
        if not title or not re.fullmatch(r"\d+[a-zA-Z]?(?:-\d+\w?)?", section):
            continue
        start, end = citation.span()
        dashed = re.fullmatch(r"(\d+)-(\d+\w?)", section)
        sections = [dashed.group(1), dashed.group(2)] if dashed and title in ("15", "35") else [section]
        subsection = re.compile(r"(?:\([^)\s]{1,4}\))*").match(text, end)
        end = subsection.end() if subsection else end
        if "§§" in citation.matched_text():
            while more := MORE_SECTIONS.match(text, end):
                sections.append(more.group(1))
                end = more.end()
        for one in sections:
            spans.append((start, end, statute(title, one)))
    for match in LANHAM_SECTION.finditer(text):
        code = LANHAM_TO_CODE.get(match.group(1) or match.group(3))
        if code:
            spans.append((match.start(), match.end(), statute("15", code)))
    return spans


def _by_hand(
    kind: str, name: str, cite: str, why: str, authorities: list[Authority], index: dict[str, Authority]
) -> Authority:
    """An authority that is listed so that the reader knows it was not checked."""
    cite = " ".join(cite.split()).strip(" ,;")
    key = f"by hand:{(name or cite).lower()}"
    if key not in index:
        index[key] = Authority(kind, name, [cite], unverifiable=why)
        authorities.append(index[key])
    return index[key]


def _unread(
    stream: Stream, text: str, known: list[Any], authorities: list[Authority], index: dict[str, Authority]
) -> list[tuple[int, int, Authority]]:
    """Find citations that nothing else recognized, by the court and year that end them.

    A citation must never drop out of the report without a word.
    """
    covered = []
    for item in known:
        if isinstance(item, UnknownCitation):
            continue  # eyecite marks a lone section sign this way
        start, end = item[:2] if isinstance(item, tuple) else item.span()
        covered.append((start, max(end, _read_tail(text, end).end)))
    spans = []
    for dated in COURT_YEAR.finditer(text):
        if stream.in_table(dated.start()) or any(a <= dated.start() < b for a, b in covered):
            continue
        line = text.rfind("\n", 0, dated.start()) + 1
        if line and re.fullmatch(r"[\s\d,*-]*", text[line : dated.start()]):
            line = text.rfind("\n", 0, line - 1) + 1  # a break fell inside the citation
        floor = max([0, dated.start() - 300, line])
        floor = max([floor, *(b for _, b in covered if b <= dated.start())])
        window = text[floor : dated.start()]
        end = floor + len(window.rstrip())
        begin = max(sentence_starts(window, []))
        versus = list(VERSUS.finditer(window)) or list(re.finditer(r"\b(?:In re|Ex parte)\s", window))
        bare = re.search(r"(?<!\w)\d{1,4}\s+[A-Z][\w.' ]{0,25}?\s+\d{1,5}(?:,\s*\*?[\d-]+)*\s*$", window)
        if versus:
            # "Foo Corp. v. Bar LLC, No. 3:08-CV-1234, slip op. at 4": the name ends where the numbers begin.
            stop = re.compile(r",\s+(?=\d|Nos?\.|Case\s|Civ|C\.A|Cause|slip|_|-)").search(window, versus[-1].end())
            if not stop and not (dated.group("court") and ALL_NAME.fullmatch(window[versus[-1].end() :])):
                continue
            read = name_before(text, floor + stop.start() if stop else end, floor)
            start = read[0] if read else floor + begin
            cite = text[floor + stop.end() : end] if stop else dated.group()
            item = _by_hand("case", read[1] if read else "", cite, UNREAD, authorities, index)
        elif SECONDARY.search(window[begin:] + dated.group()):
            lead = re.match(r"(?:(?:See|also|e\.g\.,?|accord|cf\.|citing|quoting|in|[,;.)])\s*)*", window[begin:], re.I)
            start = floor + begin + (lead.end() if lead else 0)
            if end - start < 8:
                continue
            note = "Treatises, other secondary sources and state codes are not checked."
            item = _by_hand("other", "", text[start:end], note, authorities, index)
        elif bare:
            start = floor + bare.start()
            item = _by_hand("case", "", bare.group(), UNREAD, authorities, index)
        elif (pages := re.search(r"(?<!\w)\d{1,5}(?:,\s*\*?[\d-]+)*\s*$", window)) and dated.group("court"):
            # Only the end of the citation survived. Say so, with whatever there is.
            start = floor + pages.start()
            item = _by_hand("case", "", text[start : dated.end()], UNREAD, authorities, index)
        else:
            continue
        spans.append((start, end, item))
        covered.append((start, _read_tail(text, end).end))

    # Last, any "X v. Y" followed by something like a citation that still belongs to nothing.
    for named in VERSUS.finditer(text):
        at = named.start()
        if stream.in_table(at) or any(a <= at < b for a, b in covered):
            continue
        stop = re.compile(r"[(;\n“”\"]").search(text, named.end(), named.end() + 250)
        limit = stop.start() if stop else min(len(text), named.end() + 250)
        if any(named.end() <= a <= limit for a, _ in covered):
            continue  # the name of a citation that was read
        cited = CITE_LIKE.search(text, named.end(), limit)
        read = name_before(text, cited.start()) if cited else None
        if cited and read:
            end = cited.start() + len(cited.group().rstrip(" ,."))
            item = _by_hand("case", read[1], text[cited.start() : end].strip(" ,"), UNREAD, authorities, index)
            spans.append((read[0], end, item))
            covered.append((read[0], _read_tail(text, end).end))
    return spans


def _agency(text: str, authorities: list[Authority], index: dict[str, Authority]) -> list[tuple[int, int, Authority]]:
    spans = []
    for pattern, board in ((AGENCY_PROCEEDING, "PTAB"), (TTAB_PROCEEDING, "TTAB")):
        for match in pattern.finditer(text):
            number = " ".join(match.group().split())
            key = f"agency:{number.lower()}"
            if key not in index:
                index[key] = Authority(
                    "agency", number, [number], unverifiable=f"{board} proceedings are not checked yet."
                )
                authorities.append(index[key])
            paper = PAPER.match(text, match.end())
            spans.append((match.start(), paper.end() if paper else match.end(), index[key]))
    return spans


# --- What the brief says --------------------------------------------------------------


def find_quotes(text: str, blocks: list[tuple[int, int]]) -> list[Quote]:
    quotes = [Quote(text[a:b], a, b, True) for a, b in blocks]
    open_at: int | None = None
    for position, char in enumerate(text):
        if char == "\n":
            open_at = None  # a quotation never runs past its paragraph
        elif char == "“" or (char == '"' and open_at is None):
            if open_at is None:
                open_at = position
        elif char in '”"' and open_at is not None:
            inner = text[open_at + 1 : position]
            inside_block = any(a <= open_at < b for a, b in blocks)
            if len(re.findall(r"\w+", inner)) >= 2 and not inside_block:
                quotes.append(Quote(inner, open_at, position + 1))
            open_at = None
    return sorted(quotes, key=lambda q: q.start)


def _attach(number: int, stream: Stream, text: str, mentions: list[_Mention], result: Extraction) -> None:
    original = stream.text
    quotes = find_quotes(original, stream.block_quotes)
    body = [m for m in mentions if not m.table]
    # Statutes do not divide a sentence: "Under § 101, X. Alice, 573 U.S. at 217."
    outer = [m for m in body if not m.nested and m.authority.kind not in ("statute", "law")]
    protected = [(q.start, q.end) for q in quotes] + [(m.start, m.end) for m in outer]
    starts = sentence_starts(text, protected)
    claimed: set[int] = set()
    groups: list[_Group] = []

    def sentence_of(offset: int) -> tuple[int, int]:
        begin = max(s for s in starts if s <= offset)
        end = min((s for s in starts if s > offset), default=len(text))
        return begin, end

    shared: tuple[str, int, int, _Group] | None = None
    for position, mention in enumerate(outer):
        before = outer[position - 1] if position else None
        begin, finish = sentence_of(mention.start)
        gap = text[before.end : mention.start] if before else ""
        after = text[mention.end : finish].strip(" .,;")
        opens_sentence = len(re.findall(r"\w+", after)) >= 4 and text[mention.end : mention.end + 1] not in ".;"
        if before and shared and SIGNALS_ONLY.fullmatch(gap) and not opens_sentence:
            # "A; B. See also C." all support the same sentence. Only the first is
            # credited with the quotation, since the brief quotes one source.
            proposition, earlier, lead_end, group = shared
            group.end = mention.end
            own = []
            # In a string of citations, a signal carries on until the next one.
            mention.signal = _signal(text, mention.start) or before.signal
        else:
            mention.signal = _signal(text, mention.start)
            lead = text[max(begin, before.end if before else 0) : mention.start]
            lead_start = mention.start - len(lead)
            signal_only = len(re.findall(r"\w+", SIGNAL_WORDS.sub("", lead)))
            if signal_only < 3:
                if opens_sentence:
                    # "In Alice, 573 U.S. at 217, the Court held ..."
                    lead_start, lead_end = mention.end, finish
                    later = next((m for m in outer[position + 1 :] if m.start < finish), None)
                    lead_end = later.start if later else finish
                else:
                    # The citation is its own sentence, so it supports the one before it.
                    lead_end = begin
                    lead_start = max((s for s in starts if s < begin), default=0) if begin else 0
                    if before and before.end > lead_start:
                        lead_start = min(before.end, lead_end)
            else:
                lead_end = mention.start
                following = text[mention.end : finish].strip(" .,;)")
                if len(re.findall(r"\w+", following)) >= 4 and not any(m.start < finish for m in outer[position + 1 :]):
                    lead_end = finish  # the citation sits in the middle of its sentence
            own = [q for q in quotes if q.start >= lead_start - 1 and q.end <= lead_end + 1 and q.start not in claimed]
            # A citation in the middle of its sentence stays in, since its case name is the subject.
            middle = lead_start <= mention.end <= lead_end and lead_end > mention.end
            if middle:
                lead_start = min(lead_start, begin if signal_only < 3 else lead_start)
            proposition = _clean(TRAILING_SIGNAL.sub("", original[lead_start:lead_end]))
            group = _Group(f"{number:04}:{lead_start:08}", proposition, min(lead_start, mention.start), mention.end)
            group.end = max(mention.end, lead_end)
            groups.append(group)
            earlier = max(0, original.rfind("\n", 0, max(lead_start - 1, 0)) + 1, lead_start - 500)
        group.context = group.context or _clean(original[earlier : max(lead_end, mention.end) + 600])
        shared = (proposition, earlier, lead_end, group)
        # How a brief uses a case, such as to distinguish it, is often said just after the citation.
        context = _clean(original[earlier : max(lead_end, mention.end) + 600])
        # Quotations in the citation's own parenthetical belong to it too.
        inside = [q for q in quotes if mention.start < q.start and q.end <= mention.end and not q.block]
        own = own + [q for q in inside if q.start not in claimed]
        claimed.update(q.start for q in own)
        _add_use(stream, original, mention, proposition, context, [_clean(q.text) for q in own], group)

    for mention in body:
        if mention.authority.kind not in ("statute", "law") and not mention.nested:
            continue
        home = next((g for g in groups if g.start <= mention.start <= g.end), None)
        if home is None:
            begin, finish = sentence_of(mention.start)
            # What the sentence says apart from its citations.
            others = "".join(
                char
                for at, char in enumerate(original[begin:finish], begin)
                if not any(m.start <= at < m.end for m in body)
            )
            if len(re.findall(r"\w+", SIGNAL_WORDS.sub("", others))) < 3 and begin:
                # The citation is its own sentence, so it supports the one before it.
                home = next((g for g in groups if g.start < begin <= g.end + 3), None)
                begin = max((s for s in starts if s < begin), default=0)
                statement = _clean(original[begin : sentence_of(begin)[1]])
            else:
                statement = _clean(original[begin:finish])
            if home is None:
                home = _Group(f"{number:04}:{begin:08}", statement, begin, finish)
                groups.append(home)
        # A case cited through another, as in "(citing Simon v. United States, ...)", is offered for the same
        # statement unless the words around it say otherwise, which the AI review works out.
        _add_use(stream, original, mention, home.statement, home.context, [], home)

    names = " ".join(a.name.lower() for a in result.authorities)
    for quote in quotes:
        if quote.start in claimed or stream.in_table(quote.start) or len(quote.text.split()) < 4:
            continue
        if quote.text.lower().strip(" ,.") in names:
            continue
        after = original[quote.end : quote.end + 160].split("\n")[0]
        item = {
            "where": stream.label_at(quote.start),
            "text": _clean(quote.text)[:400],
            # What stands before it matters only when the quotation opens a parenthetical.
            "before": " ".join(original[max(0, quote.start - 120) : quote.start - 1].split("\n")[-1].split())
            if original[max(0, quote.start - 1) : quote.start] == "("
            else "",
            "after": " ".join(after.split()) + ("…" if len(after) == 160 else ""),
        }
        if not any(item["text"] == other["text"] and item["where"] == other["where"] for other in result.loose_quotes):
            result.loose_quotes.append(item)


def _signal(text: str, start: int) -> str:
    """The signal just before a citation, or "" when there is none."""
    found = SIGNAL.search(text[max(0, start - 24) : start])
    return re.sub(r"see e", "see, e", " ".join(found.group(1).lower().split())) if found else ""


def _add_use(
    stream: Stream, original: str, mention: _Mention, proposition: str, context: str, quotes: list[str], group: _Group
) -> None:
    writing = OTHER_WRITING.search(mention.parenthetical[:80]) if mention.parenthetical else None
    mention.authority.uses.append(
        Use(
            stream.label_at(mention.start),
            _clean(original[mention.start : mention.end]),
            mention.pin,
            proposition,
            context,
            quotes,
            group.statement,
            group.key,
            mention.start,
            writing.group(1).lower() if writing else "",
            _clean(mention.parenthetical),
            mention.signal,
        )
    )


def _clean(text: str) -> str:
    return re.sub(r"^(?:[\s;,.)]+|(?:See(?: also)?|Accord|Cf\.)\s*$)", "", " ".join(text.split())).strip()
