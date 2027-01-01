"""Abbreviated party names must neither split a sentence nor lose their first words."""

import pytest

from lawclerk.citations import extract
from lawclerk.documents import read_document

NAMES = [
    "S. Constr. Co. v. Pickard, 371 U.S. 57, 60 (1962)",
    "Graver Tank & Mfg. Co. v. Linde Air Prods. Co., 339 U.S. 605 (1950)",
    "In re Hearing Components, Inc., 600 F.3d 1357 (Fed. Cir. 2010)",
    "Ex parte Peru, 318 U.S. 578 (1943)",
    "E. I. du Pont de Nemours & Co. v. Train, 430 U.S. 112 (1977)",
    "U.S. Pat. & Trademark Off. v. Booking.com B.V., 591 U.S. 549 (2020)",
    "J.E.M. Ag Supply, Inc. v. Pioneer Hi-Bred Int’l, Inc., 534 U.S. 124 (2001)",
    "Ill. Tool Works Inc. v. Indep. Ink, Inc., 547 U.S. 28 (2006)",
    "Ga.-Pac. Corp. v. U.S. Plywood Corp., 318 F. Supp. 1116 (S.D.N.Y. 1970)",
    "Minn. Mining & Mfg. Co. v. Chemque, Inc., 303 F.3d 1294 (Fed. Cir. 2002)",
    "Nat’l Presto Indus., Inc. v. W. Bend Co., 76 F.3d 1185 (Fed. Cir. 1996)",
    "O2 Micro Int’l Ltd. v. Beyond Innovation Tech. Co., 521 F.3d 1351 (Fed. Cir. 2008)",
    "3M Innovative Props. Co. v. Avery Dennison Corp., 350 F.3d 1365 (Fed. Cir. 2003)",
    "United States ex rel. Marcus v. Hess, 317 U.S. 537 (1943)",
    "Bd. of Trs. of Leland Stanford Junior Univ. v. Roche Molecular Sys., Inc., 563 U.S. 776 (2011)",
    "The Gillette Co. v. Energizer Holdings, Inc., 405 F.3d 1367 (Fed. Cir. 2005)",
]
RULE = "The court has broad power over its docket"


def cases(text: str):
    found = extract(read_document("a.txt", text.encode())).authorities
    return [authority for authority in found if authority.kind == "case"]


@pytest.mark.parametrize("lead", [". ", ". See ", ". See also ", ". See, e.g., ", ", "])
@pytest.mark.parametrize("cite", NAMES)
def test_whole_name_and_statement(cite, lead):
    [case] = cases(f"Earlier words stand here. {RULE}{lead}{cite}. Next point.")
    [use] = case.uses
    assert use.statement.strip(".,") == RULE
    assert use.cite == cite
    assert cite.replace("’", "'").startswith(case.name + ",")


@pytest.mark.parametrize(
    "before",
    ["It was sold to Acme, Inc.", "It was invented by Pickard.", "It was filed in the U.S.", "He sued Acme Mfg. Co."],
)
def test_sentence_that_ends_in_a_name_is_not_swallowed(before):
    [case] = cases(f"{before} The court agreed. Smith v. Jones, 287 F.2d 492 (2d Cir. 1961).")
    assert (case.name, case.uses[0].statement) == ("Smith v. Jones", "The court agreed.")


def test_short_forms_keep_their_whole_name():
    [case] = cases(f"Rule one. {NAMES[0]}. Rule two is here. S. Constr., 371 U.S. at 60. Rule three here. Id. at 61.")
    assert [(use.statement, use.cite) for use in case.uses[1:]] == [
        ("Rule two is here.", "S. Constr., 371 U.S. at 60"),
        ("Rule three here.", "Id. at 61"),
    ]


AUTHORITIES = """Fed. R. Civ. P. 13(a)|Fed.R.Civ.P. 13(a)|Fed.R.Civ. P. 13(a)|Fed. R.Civ.P. 13|Fed. R. Evid. 702
Fed.R.Evid. 702|Fed. R. App. P. 4(a)|Fed. R. Bankr. P. 7001|Patent L.R. 4-1|Loc. R. 56.1|Sup. Ct. R. 10
37 C.F.R. Part 2|Pub. L. No. 112-29|84 Fed. Reg. 50|U.S. Const. art. I|Mass. Gen. Laws ch. 93A|tit. 35|subd. 4
Tex. Bus. & Com. Code Ann. 16.29|Fed. Prac. & Proc. Juris. 3523|Am. Compl. Ex. A|Smith Decl. Ex. 4|Opp. Br. 12
Pl. Resp. 3|T.M.E.P. 1207|Restat. 2d Judgments 22|Mass. R. Civ. P. 13(a)""".replace("\n", "|").split("|")


@pytest.mark.parametrize("authority", AUTHORITIES)
def test_rules_and_statutes_do_not_cut_a_statement_short(authority):
    statement = f"The claim is barred under {authority} even though a pleading was never served."
    [case] = cases(f"An earlier point. {statement} Smith v. Jones, 287 F.2d 492 (2d Cir. 1961).")
    assert case.uses[0].statement == statement


def test_a_sentence_can_end_with_a_rule():
    [case] = cases("The motion cites Fed. R. Civ. P. The court agreed. Smith v. Jones, 287 F.2d 492 (2d Cir. 1961).")
    assert case.uses[0].statement == "The court agreed."
