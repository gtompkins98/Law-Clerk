import pytest

from lawclerk.citations import extract
from lawclerk.documents import read_document


def run(text: str):
    result = extract(read_document("brief.txt", text.encode()))
    return result, {authority.name or authority.cites[0]: authority for authority in result.authorities}


PHILLIPS = "Phillips v. AWH Corp., 415 F.3d 1303, 1312–14 (Fed. Cir. 2005) (en banc)"
ALICE = "Alice Corp. v. CLS Bank Int’l, 573 U.S. 208, 217 (2014)"


def test_quotation_goes_with_the_citation_that_follows_it():
    _, found = run(f"Terms matter. Courts say “the claims define the invention.” {PHILLIPS}. Next point.")
    [use] = found["Phillips v. AWH Corp."].uses
    assert use.quotes == ["the claims define the invention."]
    assert use.proposition.startswith("Courts say")
    assert (use.pin, found["Phillips v. AWH Corp."].year) == ("1312-14", "2005")


def test_year_is_the_citations_own_and_not_a_later_one():
    _, found = run(f"One rule applies. Markman v. Westview, 517 U.S. 370, 372 (1996). Another rule. {PHILLIPS}.")
    assert found["Markman v. Westview"].year == "1996"


def test_parallel_citations_are_one_authority():
    _, found = run("A rule. Markman v. Westview, 517 U.S. 370, 372, 116 S. Ct. 1384, 1390 (1996). Id. at 380.")
    markman = found["Markman v. Westview"]
    assert markman.cites == ["517 U.S. 370", "116 S. Ct. 1384"]
    assert [use.pin for use in markman.uses] == ["372", "380"]


def test_id_skips_a_case_quoted_in_a_parenthetical():
    text = f"A rule. {PHILLIPS} (quoting Innova v. Safari, 381 F.3d 1111, 1115 (Fed. Cir. 2004)). More. Id. at 1313."
    _, found = run(text)
    assert [use.pin for use in found["Phillips v. AWH Corp."].uses] == ["1312-14", "1313"]
    assert len(found["Innova v. Safari"].uses) == 1


def test_id_after_a_record_citation_is_not_given_to_the_case():
    _, found = run(f"A rule. {PHILLIPS}. Smith agreed. (D.I. 45 at 3.) Smith repeated it. Id. at 4.")
    assert len(found["Phillips v. AWH Corp."].uses) == 1


def test_short_forms_and_supra_find_their_case():
    _, found = run(
        f"One rule. {ALICE}. A second. {PHILLIPS}. A third. Alice, 573 U.S. at 217–18. More. Phillips, supra, at 1320."
    )
    assert [use.pin for use in found["Alice Corp. v. CLS Bank Int'l"].uses] == ["217", "217-18"]
    assert [use.pin for use in found["Phillips v. AWH Corp."].uses] == ["1312-14", "1320"]


def test_short_form_without_a_full_citation_is_reported():
    result, _ = run("The rule is clear. Alice, 573 U.S. at 217.")
    assert result.unresolved[0]["text"].endswith("573 U.S. at 217.")


def test_string_citation_shares_the_sentence():
    _, found = run(f"Eight factors govern confusion. See Polaroid v. Polarad, 287 F.2d 492 (2d Cir. 1961); {ALICE}.")
    assert {a.uses[0].proposition for a in found.values()} == {"Eight factors govern confusion."}


def test_citation_that_opens_its_sentence_gets_what_follows():
    _, found = run(f"Other text here. In {ALICE}, the Court looked for an “inventive concept” in the claims.")
    [use] = found["Alice Corp. v. CLS Bank Int'l"].uses
    assert use.quotes == ["inventive concept"]
    assert "the Court looked for" in use.proposition


def test_table_of_authorities_is_not_a_use():
    _, found = run(f"TABLE OF AUTHORITIES\n\n{ALICE} ........ 3, 4\n\nINTRODUCTION\n\nA rule applies here. {ALICE}.")
    assert len(found["Alice Corp. v. CLS Bank Int'l"].uses) == 1


def test_statutes_are_checked_against_the_section_lists():
    _, found = run("See 35 U.S.C. §§ 101, 112(b), and 190; Lanham Act § 43(a); 28 U.S.C. § 1338; 35 U.S.C. § 104.")
    status = {name: authority.section_status for name, authority in found.items()}
    assert status == {
        "35 U.S.C. § 101": "found",
        "35 U.S.C. § 112": "found",
        "35 U.S.C. § 190": "missing",
        "15 U.S.C. § 1125": "found",
        "28 U.S.C. § 1338": "unchecked",
        "35 U.S.C. § 104": "repealed",
    }


def test_agency_and_database_citations_are_marked_unverifiable():
    text = "A. IPR2015-00123, Paper 12 (P.T.A.B. May 1, 2015). B. In re Bayer AG, 82 U.S.P.Q.2d 1828 (T.T.A.B. 2007). "
    result, _ = run(text + "C. Acme v. Beta, 2019 WL 12345, at *3 (N.D. Cal. Jan. 3, 2019).")
    assert len(result.authorities) == 3 and all(a.unverifiable for a in result.authorities)


def test_quotation_without_a_case_is_listed():
    result, _ = run(f"A rule. {PHILLIPS}. Smith said “the widget was always blue.” (D.I. 45 at 3.)")
    assert [quote["text"] for quote in result.loose_quotes] == ["the widget was always blue."]


def test_statement_is_the_briefs_own_words_and_shared_by_its_citations():
    sentence = "The Court said that “terms matter,” and [b]riefly so"
    text = f"Other text. {sentence}, see {PHILLIPS}; {ALICE}. See 35 U.S.C. § 112."
    _, found = run(text)
    uses = [use for authority in found.values() for use in authority.uses]
    assert {use.statement for use in uses} == {sentence}
    assert len({use.group for use in uses}) == 1


def test_groups_follow_the_order_of_the_brief():
    _, found = run(f"First rule here. {PHILLIPS}. Second rule here. {ALICE}. Third rule here. Id. at 218.")
    uses = sorted((use for a in found.values() for use in a.uses), key=lambda use: use.group)
    assert [use.statement for use in uses] == ["First rule here.", "Second rule here.", "Third rule here."]


def test_statement_starts_at_a_sentence_that_opens_with_a_bracketed_quotation():
    _, found = run(
        f"Judges start there. “[T]he claims define the invention.” {PHILLIPS}. See 35 U.S.C. § 101; id. § 112."
    )
    statements = {use.statement for authority in found.values() for use in authority.uses}
    assert statements == {"“[T]he claims define the invention.”"}


def test_sentence_of_statutes_supports_the_sentence_before_it():
    _, found = run("Patents need utility. See 35 U.S.C. § 101; Lanham Act § 43(a); 35 U.S.C. § 190.")
    assert {use.statement for a in found.values() for use in a.uses} == {"Patents need utility."}


def listed(text):
    return extract(read_document("a.txt", text.encode()))


@pytest.mark.parametrize("cite", ["214 F.3d 770", "214 F.3rd 770", "214 Fed.3d 770", "214 F.3d. 770", "214 F.3d, 770"])
def test_slips_in_a_reporter_do_not_lose_the_case(cite):
    found = listed(
        f"The rule has limits. Blue Co. v. Red, Inc., {cite}, 771 (6th Cir. 2000) (motion denied); "
        "Law v. Oil Co., 299 F.2d 353, 355 (5th Cir. 1962) (motion granted)."
    )
    blue, law = found.authorities
    assert blue.name == "Blue Co. v. Red, Inc." and blue.cites[0].startswith("214 F.3d")
    assert blue.uses[0].statement == law.uses[0].statement == "The rule has limits."


@pytest.mark.parametrize(
    "cite, name",
    [
        ("Foo Corp. v. Bar LLC, No. 3:08-CV-1234, slip op. at 4 (N.D. Tex. Mar. 3, 2009)", "Foo Corp. v. Bar LLC"),
        ("In re Foo, 12 Xyz. Rptr. 55, 57 (Tex. App. 1990)", "In re Foo"),
        ("6 Charles A. Wright & Arthur R. Miller, Federal Practice & Procedure § 1417 (3d ed. 2010)", ""),
        ("Restatement (Second) of Judgments § 22 (1982)", ""),
        ("Foo Corp. v. Bar LLC, 2009 W.L. 12345, *4 (N.D.Tex.2009)", "Foo Corp. v. Bar LLC"),
        ("Foo Corp. v. Bar LLC, No. 3:08-CV-1234 (N.D.Tex.2009)", "Foo Corp. v. Bar LLC"),
        ("Foo Corp. v. Bar LLC, Civ. A. No. 08-1234, 2009 WL 12345 (N.D. Tex. Mar. 3,2009)", "Foo Corp. v. Bar LLC"),
        ("Foo Corp. v. Bar LLC (N.D. Tex. 2009)", "Foo Corp. v. Bar LLC"),
        ("Foo Corp. v. Bar LLC, No. 3:08-CV-1234", "Foo Corp. v. Bar LLC"),
        ("Tex. Civ. Prac. & Rem. Code § 16.069 (West 2008)", ""),
    ],
)
def test_a_citation_the_app_cannot_check_is_still_listed(cite, name):
    found = listed(f"The rule has limits. “It applies in every such case.” {cite}. More follows.")
    [item] = found.authorities
    assert item.name == name and item.unverifiable
    assert cite.startswith(item.uses[0].cite[:40]) and not found.loose_quotes


def test_dates_and_events_are_not_citations():
    text = "Acme (founded in 2001) sued. In Foo v. Bar the court agreed (Order of 2009). Later (June 3, 2009) it ended."
    assert not listed(text).authorities


def test_names_leave_out_table_pages_and_words_such_as_distinguishing():
    found = listed(
        "TABLE OF AUTHORITIES\n\nOther v. Case, 1 F.3d 2 (5th Cir. 1990) ........ 12 "
        "Plant v. Blazer, Inc., 598 F.2d 1357 (5th Cir. 1979) ........ 15\n\nARGUMENT\n\n"
        "The test is loose. Plant v. Blazer, Inc., 598 F.2d 1357 (5th Cir. 1979) "
        "(distinguishing United States v. Snider, 779 F.2d 1151 (6th Cir. 1985))."
    )
    assert [a.name for a in found.authorities] == ["Other v. Case", "Plant v. Blazer, Inc.", "United States v. Snider"]


def test_a_loose_quotation_shows_what_follows_it():
    [item] = listed("He said “the whole deal is over and done with.” Hr’g at page five.").loose_quotes
    assert item["after"] == "Hr’g at page five."


@pytest.mark.parametrize(
    "before, cited",
    [("Blue Co. v. Red, Inc., 214 Xyz.\n\n", "214 Xyz. 770, 771"), ("Some words that end here.\n\n", "770, 771")],
)
def test_the_end_of_a_broken_citation_is_listed(before, cited):
    found = listed(
        f"The rule has limits. {before}770, 771 (6th Cir. 2000) (motion denied); "
        "Law v. Oil Co., 299 F.2d 353, 355 (5th Cir. 1962) (motion granted)."
    )
    [broken] = [a for a in found.authorities if a.unverifiable]
    assert broken.cites[0].startswith(cited) and len(found.authorities) == 2


def test_a_loose_quotation_that_opens_a_parenthetical_shows_what_is_before_it():
    [item] = listed(
        "The rule holds. Order at page nine (“the claim here is compulsory in nature” to that claim)."
    ).loose_quotes
    assert item["before"].endswith("Order at page nine (") or item["before"].endswith("Order at page nine")


def test_signals():
    found = listed(
        "One rule. Foo v. Bar, 1 F.3d 2 (5th Cir. 1990). Two rule. See Foo v. Baz, 3 F.3d 4 (5th Cir. 1991); "
        "Foo v. Qux, 5 F.3d 6 (5th Cir. 1992); but see Foo v. Zed, 7 F.3d 8 (5th Cir. 1993). Three rule. "
        "See e.g., Foo v. Yew, 9 F.3d 10 (5th Cir. 1994). Four rule. Cf. id. at 11."
    )
    signals = {a.name: [use.signal for use in a.uses] for a in found.authorities}
    assert signals == {
        "Foo v. Bar": [""],
        "Foo v. Baz": ["see"],
        "Foo v. Qux": ["see"],
        "Foo v. Zed": ["but see"],
        "Foo v. Yew": ["see, e.g.", "cf."],
    }
