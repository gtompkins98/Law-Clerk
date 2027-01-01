"""Compare quoted language with the text of an opinion, word by word.

Matching ignores capitalization, punctuation, spacing and hyphens. Bracketed changes and
ellipses in the quotation are honored, because they tell the reader that something changed.
"""

from __future__ import annotations

import html
import re
from bisect import bisect_right
from dataclasses import dataclass
from difflib import SequenceMatcher

from lxml import html as lxml_html
from rapidfuzz import fuzz

from .text import sentence_starts

WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
ELLIPSIS = re.compile(r"(?:\[\s*)?(?:…|(?:\.\s*){3,4}|\*\s*\*\s*\*)(?:\s*\])?")
MAX_BRACKET_WORDS = 12
CLOSE_SCORE = 82


@dataclass
class OpinionText:
    """The text of one opinion, with star pages recorded by offset instead of inline."""

    kind: str
    text: str
    pages: list[tuple[int, str]]

    def __post_init__(self) -> None:
        self._words: list[tuple[str, int, int]] | None = None
        self._joined: tuple[str, list[int]] | None = None

    @property
    def words(self) -> list[tuple[str, int, int]]:
        if self._words is None:
            self._words = _words(self.text)
        return self._words

    @property
    def joined(self) -> tuple[str, list[int]]:
        if self._joined is None:
            starts, position, parts = [], 0, []
            for word, _, _ in self.words:
                starts.append(position)
                parts.append(word)
                position += len(word) + 1
            self._joined = (" ".join(parts), starts)
        return self._joined

    def page_at(self, offset: int) -> str | None:
        index = bisect_right([start for start, _ in self.pages], offset) - 1
        return self.pages[index][1] if index >= 0 else None


@dataclass
class QuoteResult:
    status: str  # "exact", "altered", "close" or "missing"
    passage: str = ""
    page: str | None = None
    page_end: str | None = None
    kind: str = ""
    diff: list[tuple[str, str]] | None = None
    sentence: str = ""  # the passage with the rest of its sentence


def _normal(word: str) -> str:
    return word.replace("’", "").replace("'", "").casefold()


def _words(text: str) -> list[tuple[str, int, int]]:
    return [(_normal(m.group()), m.start(), m.end()) for m in WORD.finditer(text)]


BLOCK_TAGS = {"p", "div", "blockquote", "li", "h1", "h2", "h3", "h4", "h5", "br", "tr", "center"}


def parse_opinion(kind: str, markup: str, plain: str = "") -> OpinionText:
    """Read CourtListener's HTML. Star pages become offsets and footnote marks drop out."""
    if not markup.strip():
        return OpinionText(kind, plain, [])
    parts: list[str] = []
    pages: list[tuple[int, str]] = []
    length = 0

    def add(text: str | None) -> None:
        nonlocal length
        if text:
            parts.append(text)
            length += len(text)

    def visit(node: lxml_html.HtmlElement) -> None:
        tag = node.tag if isinstance(node.tag, str) else ""
        classes = (node.get("class") or "") if tag else ""
        if "star-pagination" in classes or tag == "page-number":
            number = re.search(r"\d+", node.get("label") or node.get("number") or node.text_content())
            if number:
                pages.append((length, number.group()))
        elif tag in ("script", "style", "") or _is_note_mark(node, tag, classes):
            pass
        else:
            add(node.text)
            for child in node:
                visit(child)
        if tag in BLOCK_TAGS:
            add("\n")
        add(node.tail)

    root = lxml_html.fragment_fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", markup), create_parent="div")
    visit(root)
    return OpinionText(kind, "".join(parts), pages)


def _is_note_mark(node: lxml_html.HtmlElement, tag: str, classes: str) -> bool:
    content = node.text_content().strip()
    if not re.fullmatch(r"[\[(]?(?:\d{1,3}|\*+)[\])]?", content):
        return False
    return tag in ("sup", "footnotemark") or "footnote" in classes


def _tokens(quote: str) -> list[tuple[str, str]]:
    """Break a quotation into words, gaps (ellipses) and bracketed changes."""
    tokens: list[tuple[str, str]] = []
    position = 0
    pattern = re.compile(rf"(?P<gap>{ELLIPSIS.pattern})|(?P<bracket>\[[^\]]*\])|(?P<word>{WORD.pattern})")
    for match in pattern.finditer(quote):
        if match.lastgroup == "gap":
            tokens.append(("gap", ""))
        elif match.lastgroup == "bracket":
            inside = match.group()[1:-1]
            before = quote[match.start() - 1 : match.start()]
            after = quote[match.end() : match.end() + 1]
            if before.isalnum() and tokens and tokens[-1][0] == "word" and position == match.start():
                # claim[ed]: the original may end differently.
                tokens[-1] = ("prefix", tokens[-1][1])
            elif len(inside) == 1 and after.isalpha():
                # [T]he: one letter changed case.
                tokens.append(("initial", _normal(inside)))
            elif after.isalpha():
                tokens.append(("suffix", ""))
            elif re.search(r"citations?|quotation|emphasis|internal|footnote", inside, re.I):
                tokens.append(("gap", ""))
            else:
                tokens.append(("bracket", ""))
        else:
            word = _normal(match.group())
            if tokens and position == match.start() and tokens[-1][0] == "initial":
                tokens[-1] = ("word", tokens[-1][1] + word)
            elif tokens and position == match.start() and tokens[-1] == ("suffix", ""):
                tokens[-1] = ("suffix", word)
            else:
                tokens.append(("word", word))
        position = match.end()
    tokens = [t for i, t in enumerate(tokens) if t[0] != "gap" or i == 0 or tokens[i - 1][0] != "gap"]
    while tokens and tokens[0][0] == "gap":
        tokens.pop(0)
    while tokens and tokens[-1][0] == "gap":
        tokens.pop()
    return tokens


def _match(tokens: list[tuple[str, str]], words: list[tuple[str, int, int]]) -> tuple[int, int] | None:
    """Find the tokens in order. Returns the first and last matching word index."""

    def fits(kind: str, value: str, word: str) -> bool:
        if kind == "word":
            return word == value
        if kind == "prefix":
            return word.startswith(value)
        return word.endswith(value)

    dead: set[tuple[int, int]] = set()  # places already known to lead nowhere

    def run(token: int, index: int) -> int | None:
        if (token, index) in dead:
            return None
        end = attempt(token, index)
        if end is None:
            dead.add((token, index))
        return end

    def attempt(token: int, index: int) -> int | None:
        while token < len(tokens):
            kind, value = tokens[token]
            if kind == "bracket":
                # A substituted word or phrase, or an insertion that replaces nothing.
                for skipped in range(min(MAX_BRACKET_WORDS, len(words) - index) + 1):
                    end = run(token + 1, index + skipped)
                    if end is not None:
                        return end
                return None
            if kind == "gap":
                for start in range(index, len(words)):
                    if fits(*tokens[token + 1], words[start][0]) or tokens[token + 1][0] == "bracket":
                        end = run(token + 1, start)
                        if end is not None:
                            return end
                    # An ellipsis can skip sentences, but not the whole opinion.
                    if start - index > 400:
                        return None
                return None
            if index >= len(words) or not fits(kind, value, words[index][0]):
                return None
            token += 1
            index += 1
        return index

    first = next((i for i, (kind, _) in enumerate(tokens) if kind not in ("bracket", "gap")), None)
    if first is None:
        return None
    lead = tokens[first:]
    tokens = lead
    for start, (word, _, _) in enumerate(words):
        if fits(*lead[0], word):
            end = run(0, start)
            if end is not None:
                return start, end - 1
    return None


def find_quote(quote: str, opinions: list[OpinionText]) -> QuoteResult:
    quote = html.unescape(quote)
    tokens = _tokens(quote)
    if not any(kind == "word" for kind, _ in tokens):
        return QuoteResult("missing")
    changed = any(kind != "word" for kind, _ in tokens) or "[" in quote

    # Lead opinions come first, so a passage the dissent repeats is credited to the majority.
    for opinion in opinions:
        span = _match(tokens, opinion.words)
        if span:
            start, end = opinion.words[span[0]][1], opinion.words[span[1]][2]
            return QuoteResult(
                "altered" if changed else "exact",
                " ".join(opinion.text[start:end].split()),
                opinion.page_at(start),
                opinion.page_at(end - 1),
                opinion.kind,
                sentence=_whole_sentence(opinion.text, start, end),
            )

    needle = " ".join(value for kind, value in tokens if value)
    best: tuple[float, OpinionText, int, int] | None = None
    if len(needle.split()) >= 4:
        for opinion in opinions:
            haystack, starts = opinion.joined
            if not haystack:
                continue
            found = fuzz.partial_ratio_alignment(needle, haystack, score_cutoff=CLOSE_SCORE)
            if found and (best is None or found.score > best[0]):
                first = max(bisect_right(starts, found.dest_start) - 1, 0)
                last = max(bisect_right(starts, max(found.dest_end - 1, 0)) - 1, first)
                best = (found.score, opinion, first, last)
    if best is None:
        return QuoteResult("missing")
    _, opinion, first, last = best
    start, end = opinion.words[first][1], opinion.words[last][2]
    passage = " ".join(opinion.text[start:end].split())
    return QuoteResult(
        "close",
        passage,
        opinion.page_at(start),
        opinion.page_at(end - 1),
        opinion.kind,
        word_diff(quote, passage),
        _whole_sentence(opinion.text, start, end),
    )


def _whole_sentence(text: str, start: int, end: int) -> str:
    low, high = max(0, start - 800), min(len(text), end + 800)
    window = text[low:high]
    starts = sentence_starts(window, [])
    begin = max((s for s in starts if s <= start - low), default=0)
    finish = min((s for s in starts if s >= end - low), default=len(window))
    return " ".join(window[begin:finish].split())


def word_diff(quote: str, source: str) -> list[tuple[str, str]]:
    """Runs of ("same" | "quote" | "source", text), comparing words and ignoring punctuation."""
    left, right = quote.split(), source.split()

    def key(word: str) -> str:
        return "".join(w for w, _, _ in _words(word)) or word

    result: list[tuple[str, str]] = []
    matcher = SequenceMatcher(None, [key(w) for w in left], [key(w) for w in right], autojunk=False)
    for operation, a, b, c, d in matcher.get_opcodes():
        if operation == "equal":
            result.append(("same", " ".join(left[a:b])))
            continue
        if b > a:
            result.append(("quote", " ".join(left[a:b])))
        if d > c:
            result.append(("source", " ".join(right[c:d])))
    return result


def pages_in_pin(pin: str) -> set[int]:
    """Expand "1312-14, 1320 n.5" to page numbers."""
    pages: set[int] = set()
    cleaned = re.sub(r"(?:&\s*)?nn?\.\s*\d+(?:\s*[-–]\s*\d+)?", "", pin.replace("*", ""))
    for match in re.finditer(r"(\d+)(?:\s*[-–]\s*(\d+))?", cleaned):
        first = int(match.group(1))
        last = first
        if match.group(2):
            tail = match.group(2)
            last = int(str(first)[: -len(tail)] + tail) if len(tail) < len(str(first)) else int(tail)
        if first <= last <= first + 200:
            pages.update(range(first, last + 1))
        else:
            pages.add(first)
    return pages
