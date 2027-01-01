"""A small picture of a document's first page.

A PDF is drawn as it is. Word and text files have no fixed pages, so their opening is laid out again in
Times from the file's own words, alignment, bold and tables. That is close to the real page, not exact.
"""

from __future__ import annotations

import io
import logging
import re
import threading
import zipfile
from typing import Any, Literal
from xml.sax.saxutils import escape

import pypdfium2  # type: ignore[import-untyped]
from lxml import etree
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Table

from .documents import W, _split_txt, _xml

WIDTH, HEIGHT = 276, 560  # pixels: three times the size it is shown, for sharp screens
MAX_BLOCKS = 80  # more than fits on a page
MAX_CHARACTERS = 4000  # of one paragraph, which is more than a page too
ALIGN: dict[str, Literal[1, 2, 4]] = {"center": 1, "right": 2, "end": 2, "both": 4}

_pdfium = threading.Lock()  # it must not be used from two threads at once


def first_page(filename: str, data: bytes) -> bytes:
    """The picture as a PNG, or nothing if one cannot be made."""
    try:
        suffix = filename.rsplit(".", 1)[-1].lower()
        if suffix == "docx":
            data = _layout(_word(data))
        elif suffix != "pdf":
            data = _layout([_paragraph(escape(text[:MAX_CHARACTERS])) for text, _, _ in _split_txt(data)[:MAX_BLOCKS]])
        return _draw(data)
    except Exception as error:  # a picture is never worth failing a page for
        logging.getLogger(__name__).warning("No thumbnail could be made: %s", type(error).__name__)
        return b""


def _draw(pdf: bytes) -> bytes:
    with _pdfium:
        document = pypdfium2.PdfDocument(pdf)
        try:
            page = document[0]
            width, height = page.get_size()
            picture = page.render(scale=min(WIDTH / width, HEIGHT / height)).to_pil()
            out = io.BytesIO()
            picture.convert("RGB").save(out, "PNG", optimize=True)
            return out.getvalue()
        finally:
            document.close()


def _layout(blocks: list[Any]) -> bytes:
    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=letter).build(blocks)
    return out.getvalue()


def _paragraph(markup: str, align: Literal[0, 1, 2, 4] = 0, size: float = 12) -> Paragraph:
    style = ParagraphStyle(
        "p", fontName="Times-Roman", fontSize=size, leading=size * 1.25, alignment=align, spaceAfter=size * 0.8
    )
    # The built-in fonts have only Western European letters.
    return Paragraph(markup.encode("cp1252", "replace").decode("cp1252") or "&nbsp;", style)


# --- Word -----------------------------------------------------------------------------


def _word(data: bytes) -> list[Any]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document, sheet = _xml(archive, "word/document.xml"), _xml(archive, "word/styles.xml")
    styles = {s.get(f"{W}styleId"): s for s in sheet.iter(f"{W}style")} if sheet is not None else {}
    body = document.find(f"{W}body") if document is not None else None
    blocks: list[Any] = []
    for node in body if body is not None else []:
        if node.tag == f"{W}p":
            blocks.append(_word_paragraph(node, styles))
            if any(b.get(f"{W}type") == "page" for b in node.iter(f"{W}br")):
                blocks.append(PageBreak())
        elif node.tag == f"{W}tbl":
            blocks.append(_word_table(node, styles))
        if len(blocks) >= MAX_BLOCKS:
            break
    return blocks


def _setting(node: etree._Element, styles: dict[Any, Any], part: str, name: str) -> etree._Element | None:
    """A paragraph's own setting, or the one from its style or a style that is based on."""
    own = node.find(f"{W}pPr/{W}{name}") if part == "pPr" else None
    style = node.find(f"{W}pPr/{W}pStyle")
    key = style.get(f"{W}val") if style is not None else "Normal"
    for _ in range(10):
        if own is not None or key not in styles:
            break
        own = styles[key].find(f"{W}{part}/{W}{name}")
        based = styles[key].find(f"{W}basedOn")
        key = based.get(f"{W}val") if based is not None else None
    return own


def _on(mark: etree._Element | None) -> bool:
    return mark is not None and mark.get(f"{W}val") not in ("0", "false", "none", "off")


def _word_paragraph(node: etree._Element, styles: dict[Any, Any]) -> Paragraph:
    jc = _setting(node, styles, "pPr", "jc")
    bold, caps = _setting(node, styles, "rPr", "b"), _setting(node, styles, "rPr", "caps")
    size = _setting(node, styles, "rPr", "sz")
    pieces: list[str] = []
    length = 0
    for run in node.iter(f"{W}r"):
        own = {name: run.find(f"{W}rPr/{W}{name}") for name in ("b", "i", "u", "caps", "sz")}
        text = ""
        for part in run:
            if part.tag == f"{W}t":
                text += part.text or ""
            elif part.tag in (f"{W}tab", f"{W}br", f"{W}cr"):
                text += "\n" if part.tag != f"{W}tab" and part.get(f"{W}type") is None else " "
        text = text[: MAX_CHARACTERS - length]
        length += len(text)
        if not text:
            continue
        if _on(own["caps"] if own["caps"] is not None else caps):
            text = text.upper()
        text = escape(text).replace("\n", "<br/>")
        for tag, mark in (("b", own["b"] if own["b"] is not None else bold), ("i", own["i"]), ("u", own["u"])):
            if _on(mark):
                text = f"<{tag}>{text}</{tag}>"
        pieces.append(text)
        size = own["sz"] if own["sz"] is not None else size
    points = re.fullmatch(r"\d{1,3}", size.get(f"{W}val") or "") if size is not None else None
    return _paragraph(
        "".join(pieces),
        ALIGN.get((jc.get(f"{W}val") or "") if jc is not None else "", 0),
        min(max(int(points[0]) / 2, 6), 36) if points else 12,
    )


def _word_table(node: etree._Element, styles: dict[Any, Any]) -> Table | Paragraph:
    """Most often the caption, with the parties on the left and the case number on the right."""
    rows = [
        [[_word_paragraph(p, styles) for p in cell.findall(f"{W}p")] for cell in row.findall(f"{W}tc")]
        for row in node.findall(f"{W}tr")[:20]
    ]
    columns = max((len(row) for row in rows), default=0)
    if not columns:
        return _paragraph("")
    for row in rows:
        row += [[]] * (columns - len(row))
    return Table(rows, colWidths=[6.5 * 72 / columns] * columns, style=[("VALIGN", (0, 0), (-1, -1), "TOP")])
