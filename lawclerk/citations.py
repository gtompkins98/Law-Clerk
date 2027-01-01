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
    FullLawCitation,
    IdCitation,
    ShortCaseCitation,
    SupraCitation,
)

from .documents import Stream
from .statutes import LANHAM_TO_CODE, check_section
from .text import name_before, sentence_starts, short_name_before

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


@dataclass
class Authority:
    kind: str  # "case", "statute" or "agency"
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


@dataclass
class _Mention:
    authority: Authority
    start: int
    end: int
    pin: str
    parenthetical: str
    nested: bool = False
    table: bool = False


def extract(streams: list[Stream]) -> Extraction:
    authorities: list[Authority] = []
    index: dict[str, Authority] = {}
    parsed = []
    for stream in streams:
        plain = stream.text.translate(PLAIN)
        # Straight quotes for eyecite, whose patterns do not know the curly ones.
        found = get_citations(re.sub("[“”]", '"', plain))
        parsed.append((stream, plain, found))
        _collect_full(plain, found, authorities, index)

    result = Extraction(authorities, [], [])
    for number, (stream, plain, found) in enumerate(parsed):
        mentions = _mentions(stream, plain, found, authorities, index, result)
        _attach(number, stream, plain, mentions, result)
    return result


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
    text: str, found: list[CitationBase], authorities: list[Authority], index: dict[str, Authority]
) -> None:
    previous: tuple[Authority, int] | None = None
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
        authority.name = authority.name or _case_name(text, citation)
        authority.year = authority.year or tail.year
        authority.court = authority.court or tail.court
        previous = (authority, end)
    for authority in authorities:
        if authority.kind == "case":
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
    items: list[tuple[int, int, Any]] = [(c.span()[0], c.span()[1], c) for c in found]
    items += extra
    for start, end, item in sorted(items, key=lambda entry: entry[0]):
        if isinstance(item, Authority):
            add(item, start, end, _read_tail(text, end) if item.kind == "agency" else _Tail(end))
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
    outer = [m for m in body if not m.nested and m.authority.kind != "statute"]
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
        else:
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
        shared = (proposition, earlier, lead_end, group)
        # How a brief uses a case, such as to distinguish it, is often said just after the citation.
        context = _clean(original[earlier : max(lead_end, mention.end) + 600])
        # Quotations in the citation's own parenthetical belong to it too.
        inside = [q for q in quotes if mention.start < q.start and q.end <= mention.end and not q.block]
        own = own + [q for q in inside if q.start not in claimed]
        claimed.update(q.start for q in own)
        _add_use(stream, original, mention, proposition, context, [_clean(q.text) for q in own], group)

    for mention in body:
        if mention.authority.kind != "statute" and not mention.nested:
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
        proposition = home.statement if mention.authority.kind == "statute" else ""
        _add_use(stream, original, mention, proposition, "", [], home)

    names = " ".join(a.name.lower() for a in result.authorities)
    for quote in quotes:
        if quote.start in claimed or stream.in_table(quote.start) or len(quote.text.split()) < 4:
            continue
        if quote.text.lower().strip(" ,.") in names:
            continue
        result.loose_quotes.append({"where": stream.label_at(quote.start), "text": _clean(quote.text)[:400]})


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
        )
    )


def _clean(text: str) -> str:
    return re.sub(r"^(?:[\s;,.)]+|(?:See(?: also)?|Accord|Cf\.)\s*$)", "", " ".join(text.split())).strip()
