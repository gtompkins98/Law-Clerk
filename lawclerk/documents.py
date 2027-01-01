"""Turn an uploaded brief into streams of text blocks that remember where they came from.

A document is a list of streams. The body is one stream and each footnote is its own, so
that an "Id." in a footnote is never resolved against whatever happens to precede it in the
body text.
"""

from __future__ import annotations

import io
import re
import statistics
import zipfile
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field

from lxml import etree
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from .text import is_abbreviation

MAX_XML_BYTES = 60_000_000
MAX_PAGES = 400


class DocumentError(Exception):
    """The file cannot be read. The message is shown to the user."""


@dataclass
class Stream:
    text: str
    # (offset, label) pairs, sorted by offset. The label applies from that offset on.
    marks: list[tuple[int, str]]
    # Spans that are block quotations, and spans that are a table of authorities.
    block_quotes: list[tuple[int, int]] = field(default_factory=list)
    tables: list[tuple[int, int]] = field(default_factory=list)

    def label_at(self, offset: int) -> str:
        index = bisect_right([start for start, _ in self.marks], offset) - 1
        return self.marks[max(index, 0)][1] if self.marks else ""

    def in_table(self, offset: int) -> bool:
        return any(start <= offset < end for start, end in self.tables)


def read_document(filename: str, data: bytes) -> list[Stream]:
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix == "docx":
        streams = _read_docx(data)
    elif suffix == "pdf":
        streams = _read_pdf(data)
    elif suffix == "txt":
        streams = [_from_paragraphs(_split_txt(data), "¶ ")]
    else:
        raise DocumentError("Upload a Word document (.docx), a PDF or a plain text file.")
    if not any(stream.text.strip() for stream in streams):
        raise DocumentError("No text was found in this file.")
    for stream in streams:
        _mark_tables(stream)
    return streams


def _split_txt(data: bytes) -> list[tuple[str, bool, bool]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    return [(" ".join(p.split()), False, False) for p in re.split(r"\n\s*\n", text) if p.strip()]


def _from_paragraphs(paragraphs: list[tuple[str, bool, bool]], prefix: str, fixed: str = "") -> Stream:
    """Build a stream from (text, is_block_quote, is_table_entry) paragraphs."""
    parts: list[str] = []
    stream = Stream("", [])
    offset = 0
    for number, (text, is_quote, is_table) in enumerate(paragraphs, 1):
        stream.marks.append((offset, fixed or f"{prefix}{number}"))
        if is_quote:
            stream.block_quotes.append((offset, offset + len(text)))
        if is_table:
            stream.tables.append((offset, offset + len(text)))
        parts.append(text)
        offset += len(text) + 1
    stream.text = "\n".join(parts)
    return stream


# --- Word -----------------------------------------------------------------------------

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _read_docx(data: bytes) -> list[Stream]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            body = _xml(archive, "word/document.xml")
            if body is None:
                raise DocumentError("This Word file has no document text in it.")
            notes = [
                (prefix, _xml(archive, name), tag)
                for prefix, name, tag in (
                    ("n.", "word/footnotes.xml", "footnote"),
                    ("endnote ", "word/endnotes.xml", "endnote"),
                )
            ]
    except (zipfile.BadZipFile, etree.XMLSyntaxError, KeyError, RuntimeError) as error:
        raise DocumentError(
            "This Word file could not be opened. If it has a password, remove it and try again."
        ) from error

    streams = [_from_paragraphs(_docx_paragraphs(body), "¶ ")]
    for prefix, root, tag in notes:
        if root is None:
            continue
        number = 0
        for note in root.iter(f"{W}{tag}"):
            if note.get(f"{W}type") in ("separator", "continuationSeparator", "continuationNotice"):
                continue
            number += 1
            paragraphs = _docx_paragraphs(note)
            if paragraphs:
                streams.append(_from_paragraphs(paragraphs, "", f"{prefix}{number}"))
    return streams


def _xml(archive: zipfile.ZipFile, name: str) -> etree._Element | None:
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_XML_BYTES:
        raise DocumentError("This Word file is too large to read.")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    return etree.fromstring(archive.read(name), parser)


def _docx_paragraphs(root: etree._Element) -> list[tuple[str, bool, bool]]:
    result = []
    for paragraph in root.iter(f"{W}p"):
        pieces: list[str] = []
        for node in paragraph.iter():
            # A text box holds paragraphs of its own, which are visited separately.
            if _nearest_paragraph(node) is not paragraph:
                continue
            # Deleted text is stored as w:delText, so tracked deletions drop out here.
            if node.tag == f"{W}t":
                pieces.append(node.text or "")
            elif node.tag == f"{W}tab" and node.getparent().tag == f"{W}r":  # type: ignore[union-attr]
                pieces.append("\t")
            elif node.tag in (f"{W}br", f"{W}cr"):
                pieces.append(" ")
            elif node.tag == f"{W}noBreakHyphen":
                pieces.append("-")
        raw = "".join(pieces)
        if not raw.strip():
            continue
        table = bool(re.search(r"\t\s*(?:passim|[ivxlc\d]+(?:\s*[,–-]\s*\d+)*)\s*$", raw))
        text = " ".join(raw.split())
        result.append((text, _is_block_quote(paragraph), table))
    return result


def _nearest_paragraph(node: etree._Element) -> etree._Element | None:
    if node.tag == f"{W}p":
        return node
    return next(node.iterancestors(f"{W}p"), None)


def _is_block_quote(paragraph: etree._Element) -> bool:
    properties = paragraph.find(f"{W}pPr")
    if properties is None:
        return False
    style = properties.find(f"{W}pStyle")
    if style is not None:
        name = (style.get(f"{W}val") or "").lower()
        if "quote" in name or "blocktext" in name.replace(" ", ""):
            return True
    indent = properties.find(f"{W}ind")
    if indent is None:
        return False

    def measure(*names: str) -> int:
        for name in names:
            value = indent.get(f"{W}{name}")
            if value and value.lstrip("-").isdigit():
                return int(value)
        return 0

    # Indented on both sides by at least a quarter inch (values are twentieths of a point).
    return measure("left", "start") >= 360 and measure("right", "end") >= 360


# --- PDF ------------------------------------------------------------------------------

ECF_HEADER = re.compile(r"^\s*Case[: ].{3,60}(?:Document|Doc|Dkt|Page|Filed)\b.*$", re.I)


def _read_pdf(data: bytes) -> list[Stream]:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentError("This PDF has a password. Remove it and try again.")
        if len(reader.pages) > MAX_PAGES:
            raise DocumentError(f"This PDF has more than {MAX_PAGES} pages.")
        pages = [(page.extract_text() or "").splitlines() for page in reader.pages]
    except DocumentError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, RecursionError, AttributeError) as error:
        raise DocumentError("This PDF could not be read.") from error
    # A scan can still carry a few characters of ECF header on every page.
    if sum(len("".join(lines)) for lines in pages) < 200 * len(pages) and len(pages) > 1:
        raise DocumentError(
            "This PDF looks like a scan with little or no text. Run text recognition (OCR) on it, "
            "or upload the Word version."
        )
    return [_join_pages(pages)]


def _edge_key(line: str) -> str:
    return re.sub(r"\d+", "#", line.strip())


def _join_pages(pages: list[list[str]]) -> Stream:
    pages = [[line for line in lines if line.strip()] for lines in pages]
    # Running heads and page numbers: short lines at a page edge that repeat across pages.
    edges: Counter[str] = Counter()
    for lines in pages:
        edges.update({_edge_key(line) for line in lines[:3] + lines[-3:]})
    repeated = {key for key, count in edges.items() if count >= 3 and count >= len(pages) * 0.4}

    kept: list[tuple[int, str]] = []
    for number, lines in enumerate(pages, 1):
        numbered = _has_line_numbers(lines)
        for index, line in enumerate(lines):
            at_edge = index < 3 or index >= len(lines) - 3
            if at_edge and (
                ECF_HEADER.match(line)
                or _edge_key(line) in repeated
                or re.fullmatch(r"\W*(?:Page\s+)?(?:\d{1,3}|[ivxl]+)\W*", line, re.I)
            ):
                continue
            if numbered:
                line = re.sub(r"^\s*\d{1,2}(?:\s+|$)", "", line)
                if not line.strip():
                    continue
            kept.append((number, " ".join(line.split())))

    width = statistics.median([len(line) for _, line in kept]) if kept else 0
    parts: list[str] = []
    marks: list[tuple[int, str]] = []
    whole = "\n".join(line for _, line in kept).lower()
    words = set(re.findall(r"[a-z]+", re.sub(r"[a-z]+-\n[a-z]+", " ", whole)))
    offset = 0
    page = 0
    for number, line in kept:
        if parts:
            previous = parts[-1]
            if previous.endswith("-") and re.search(r"[a-z]-$", previous) and line[:1].islower():
                separator = ""
                if not _real_hyphen(previous, line, whole, words):
                    parts[-1] = previous[:-1]
                    offset -= 1
            elif _runs_on(previous, line):
                separator = " "
            elif len(previous) < width * 0.75 and re.search(r"[.?!:;][\"”’)]*\s*$|\d$", previous):
                separator = "\n"
            else:
                separator = " "
            parts[-1] += separator
            offset += len(separator)
        if number != page:
            marks.append((offset, f"p. {number}"))
            page = number
        parts.append(line)
        offset += len(line)
    return Stream("".join(parts), marks)


def _runs_on(previous: str, line: str) -> bool:
    """Does a line break fall inside something like "Fed. R. Civ. / P. 13(a)" or "35 U.S.C. / § 101"?"""
    if re.search(r"(?<!\S)\d{1,4}\s+[A-Z][A-Za-z.' ]*\.[A-Za-z.' ]*(?:\d(?:d|th|nd|rd))?[.,]{0,2}$", previous):
        return bool(re.match(r"\d+(?!\d|\.\s)", line))  # "214 F.3d / 770"
    last = previous.split()[-1] if previous.split() else ""
    if not last.endswith(".") or not is_abbreviation(last):
        return False
    # "2. Heading" starts a new line, but "13(a)" and "P. 13" carry on.
    return bool(re.match(r"(?:[A-Z][a-z]*\.\s*){0,3}(?:§|\d+(?![\d.]))", line))


def _real_hyphen(previous: str, line: str, whole: str, words: set[str]) -> bool:
    """Tell "well-known" from "inven-tion" when a line ends in a hyphen, using the rest of the brief."""
    first = re.search(r"([a-z]+)-$", previous.lower())
    second = re.match(r"[a-z]+", line.lower())
    if not first or not second:
        return True
    left, right = first.group(1), second.group()
    if left + right in words:
        return False
    return f"{left}-{right}" in whole or (left in words and right in words)


def _has_line_numbers(lines: list[str]) -> bool:
    """Pleading paper numbers its lines 1 to 28 down the left margin."""
    numbers = [int(m.group(1)) for line in lines if (m := re.match(r"\s*(\d{1,2})(?:\s|$)", line))]
    in_order = sum(1 for a, b in zip(numbers, numbers[1:], strict=False) if b == a + 1)
    return len(numbers) >= 12 and in_order >= 10


# --- Table of authorities ---------------------------------------------------------------

LEADER = re.compile(r"(?:\.\s?){5,}\s*(?:passim|[\divxlc]+(?:\s*[,–-]\s*\d+)*)|\bpassim\b", re.I)


def _mark_tables(stream: Stream) -> None:
    """Cover everything from the table heading to its last dot leader."""
    heading = re.search(r"TABLE\s+OF\s+(?:AUTHORITIES|CONTENTS)|INDEX\s+OF\s+AUTHORITIES", stream.text)
    if not heading:
        return
    end = heading.end()
    for leader in LEADER.finditer(stream.text, heading.end()):
        # Entries run close together. A long gap means the table is over.
        if leader.start() - end > 1500:
            break
        end = leader.end()
    if end > heading.end():
        stream.tables.append((heading.start(), end))
