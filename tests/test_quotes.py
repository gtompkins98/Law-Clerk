import pytest

from lawclerk.names import compare_names
from lawclerk.quotes import OpinionText, find_quote, pages_in_pin, parse_opinion

TEXT = (
    "The claims of a patent define the invention, and well-known terms carry their ordinary meaning. "
    "A court may look elsewhere."
)


@pytest.mark.parametrize(
    "quote,status",
    [
        ("the claims of a patent define the invention", "exact"),
        ("well known terms", "exact"),
        ("[t]he claims of a patent define the invention", "altered"),
        ("claims ... define the invention", "altered"),
        ("claims . . . carry their ordinary meaning", "altered"),
        ("[t]erms carry [the] ordinary meaning", "altered"),
        ("the claim[] of a patent define[s] the invention", "altered"),
        ("the claims of a patent describe the invention", "close"),
        ("the claims of a patent never define the invention", "close"),
        ("the specification always controls everything", "missing"),
        ("not here", "missing"),
    ],
)
def test_find_quote(quote, status):
    assert find_quote(quote, [OpinionText("020lead", TEXT, [])]).status == status


def test_close_quote_shows_what_differs():
    result = find_quote("the claims of a patent describe the invention", [OpinionText("020lead", TEXT, [])])
    assert ("quote", "describe") in result.diff and ("source", "define") in result.diff


def test_many_ellipses_finish_quickly():
    text = OpinionText("020lead", "a b " * 5000, [])
    assert find_quote(" ... ".join(["a"] * 12) + " ... zebra", [text]).status == "missing"


def test_star_pages_and_footnote_marks_do_not_break_a_quote():
    markup = (
        'One <span class="star-pagination">*12</span> two<sup>3</sup> three '
        '<page-number label="13">*13</page-number> four'
    )
    opinion = parse_opinion("020lead", markup)
    result = find_quote("two three four", [opinion])
    assert (result.status, result.page, result.page_end) == ("exact", "12", "13")


def test_pages_in_pin():
    assert pages_in_pin("1312-14, 1320 n.5") == {1312, 1313, 1314, 1320}
    assert pages_in_pin("*3") == {3}
    assert pages_in_pin("") == set()


@pytest.mark.parametrize(
    "cited,actual,expected",
    [
        ("Phillips v. AWH Corp.", "Edward H. Phillips v. AWH Corporation", "same"),
        ("Polaroid Corp. v. Polarad Elecs. Corp.", "Polaroid Corporation v. Polarad Electronics Corp.", "same"),
        ("Alice Corp. v. CLS Bank Int'l", "Alice Corp. v. CLS Bank International", "same"),
        ("In re Bayer AG", "In Re Bayer Aktiengesellschaft", "same"),
        ("Smith v. AWH Corp.", "Phillips v. AWH Corp.", "partial"),
        ("Smith v. Jones", "Phillips v. AWH Corp.", "different"),
        ("Tech. Servs., Inc. v. United States", "Phillips v. AWH Corp.", "partial"),
    ],
)
def test_compare_names(cited, actual, expected):
    assert compare_names(cited, actual) == expected
