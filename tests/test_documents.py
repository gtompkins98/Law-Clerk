import io
import zipfile

import docx
import pytest
from docx.shared import Inches
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen.canvas import Canvas

from lawclerk.documents import DocumentError, _join_pages, read_document

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def pdf(pages: list[list[str]]) -> bytes:
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=letter)
    for lines in pages:
        for row, line in enumerate(lines):
            canvas.drawString(72, 740 - 20 * row, line)
        canvas.showPage()
    canvas.save()
    return out.getvalue()


def test_word_file_keeps_footnotes_apart_and_drops_tracked_deletions():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(
            "word/document.xml",
            f"<w:document {W}><w:body><w:p><w:r><w:t>Kept </w:t></w:r><w:del><w:r><w:delText>gone </w:delText></w:r>"
            "</w:del><w:ins><w:r><w:t>added</w:t></w:r></w:ins></w:p></w:body></w:document>",
        )
        archive.writestr(
            "word/footnotes.xml",
            f'<w:footnotes {W}><w:footnote w:type="separator"><w:p/></w:footnote>'
            "<w:footnote><w:p><w:r><w:t>A note.</w:t></w:r></w:p></w:footnote></w:footnotes>",
        )
    body, note = read_document("a.docx", out.getvalue())
    assert body.text == "Kept added"
    assert (note.text, note.label_at(0)) == ("A note.", "n.1")


def test_word_block_quotes_and_table_entries_are_recognized():
    document = docx.Document()
    document.add_paragraph("Plain text.")
    quote = document.add_paragraph("Indented on both sides.")
    quote.paragraph_format.left_indent = quote.paragraph_format.right_indent = Inches(0.5)
    document.add_paragraph("Case v. Case, 1 U.S. 1 (1800)\t3, 7")
    out = io.BytesIO()
    document.save(out)
    [body] = read_document("a.docx", out.getvalue())
    assert [body.text[a:b] for a, b in body.block_quotes] == ["Indented on both sides."]
    assert body.in_table(body.text.index("Case v."))
    assert not body.in_table(0)


def test_pdf_joins_pages_and_removes_running_heads_and_page_numbers():
    def page(n: int, first: str) -> list[str]:
        words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf"]
        body = [f"{word} {'xyz'[n - 1] * 5} makes a line long enough to look like ordinary text" for word in words]
        head = f"Case 1:20-cv-01234-ABC Document 45 Filed 01/02/20 Page {n} of 3"
        return [head, first, *body, f"the last line of {'xyz'[n - 1] * 5} page ends with a cita-", str(n)]

    pages = [page(n, "tion that runs over the page and keeps going a while") for n in (1, 2, 3)]
    pages[0][1], pages[2][1] = "Opening words of the brief go here", "tion in the third page of the brief"
    [stream] = read_document("a.pdf", pdf(pages))
    assert "Document 45" not in stream.text
    assert "ends with a citation that runs over" in stream.text
    assert stream.label_at(stream.text.index("tion that runs")) == "p. 2"


def test_pdf_keeps_real_hyphens_at_line_ends():
    lines = ["The mark is well-", "known to the public, and the inven-", "tion is known too, as everyone agrees well."]
    [stream] = read_document("a.pdf", pdf([lines]))
    assert "well-known to the public, and the invention is" in stream.text


def test_pdf_line_numbers_are_removed():
    lines = [f"{n} words on this numbered line of pleading paper go on" for n in range(1, 25)]
    [stream] = read_document("a.pdf", pdf([lines]))
    assert "7 words" not in stream.text and "words on this" in stream.text


@pytest.mark.parametrize("name,data", [("a.docx", b"junk"), ("a.pdf", b"junk"), ("a.txt", b"  "), ("a.exe", b"x")])
def test_unreadable_files_are_explained(name, data):
    with pytest.raises(DocumentError):
        read_document(name, data)


def test_scanned_pdf_is_explained():
    with pytest.raises(DocumentError, match="scan"):
        read_document("a.pdf", pdf([["1"], ["2"]]))


def test_a_rule_broken_across_pdf_lines_stays_together():
    long = "The defendant never answered the complaint and so lost its chance to plead any claim"
    stream = _join_pages([[long, "It is barred by Fed. R. Civ.", "P. 13(a) even though no pleading was served.", long]])
    assert "Fed. R. Civ. P. 13(a) even though" in stream.text


def test_a_citation_broken_across_pdf_lines_stays_together():
    long = "The defendant never answered the complaint and so lost its chance to plead any claim"
    stream = _join_pages(
        [[long, "Blue Co. v. Red, Inc., 214 F.3d.", "770, 771 (6th Cir. 2000) held so in a like case.", long]]
    )
    assert "214 F.3d. 770, 771" in stream.text
