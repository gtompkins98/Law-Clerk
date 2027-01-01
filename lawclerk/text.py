"""Split legal writing into sentences, and read case names, despite all the abbreviations."""

from __future__ import annotations

import re

ALWAYS = {
    *"v vs no nos mr mrs ms messrs dr prof hon rev sen rep eg ie cf id art sec et al supp stat reg cl ch".split(),
    *"pp p n nn fig figs ex exs op slip cert ann const amend appx app d j jj jan feb mar apr aug sept oct".split(),
    *"nov dec rel dkt para paras vol approx tit pt pts subd subdiv subpt subch subsec ser".split(),
}
# Words the Bluebook shortens in case names, court names, rules, statutes and court papers.
# They count only when capitalized.
CAPITALIZED = {
    *"acad acct admin admr admx adver advert agric all am amer ams ass assn assoc assocs atl auth auto ave".split(),
    *"bankr bd behav bhd bldg blvd bos broad bros brotherhd bus cablevision cas cath cent chem cir civ coal".split(),
    *"co coll com comm commc commcn commcns commn commr comp condo cong consol constr cont contl coop corp".split(),
    *"corr cosm cosms cnty ct ctr ctrs cty def dep dept dev dir disc dist distrib distribs div drs eng engg".split(),
    *"ed educ elec elecs emp emps enter enters ent envt envtl equal equip est exam exch exec execs exp expl".split(),
    *"fac fam fed fedn fid fin found ft gen glob govt grp guar gtd hist holdg hosp hosps hous ill imp imps".split(),
    *"inc indem indep indus info ins inst insts intell intl inv invs jr jud lab labs laby liab litig ltd mach".split(),
    *"maint mar mech med mem merch metro mfg mfr mfrs mgmt mkt mktg mktgs mktpl mortg mun mut nat natl ne".split(),
    *"nw off org pac par pat pats pers pharm pharma pharmas pharmaceut pharms photo pres prob proc prod prods".split(),
    *"prof prop props prot ptnr ptnrs pship pub publg publn publns pubs rec ref reg rehab rel res resol rest".split(),
    *"rests ret rev rr rts ry sav sch schs sci scis se sec secs serv servs soc solic solut sols sr st sts stds".split(),
    *"subcomm sur sw sys tech techs tel telecomm telecomms telegr temp tp transcon transp trs tr twp unif".split(),
    *"univ util utils vill whol wrks wkrs wldwide workers".split(),
    *"ala alas ariz ark cal cali colo conn del fla ga haw ind kan ky la mass md me mich minn miss mo mont".split(),
    *"rem pl pls evid juris crim prac jud sup loc restat gaz man trad gen laws".split(),
    *"decl decls compl opp br mot resp stip answ ans interrog interrogs hrg ord mem memo dep aff".split(),
    *"neb nev okla or ore penn pa puget ri tenn tex va vt wash wis wyo phila balt".split(),
}
INITIALS = re.compile(r"(?:[A-Z]\.)*[A-Z]\.?$")
# A capitalized abbreviation before one of these does end its sentence: "sued Acme Inc. The court".
OPENERS = {
    *"the this that these those it its he she they we in on at by for from to as if when while where after".split(),
    *"before because although though but however moreover furthermore thus therefore accordingly here there".split(),
    *"nor yet so such under see accord first second third finally instead indeed rather even each both".split(),
    *"defendant defendants plaintiff plaintiffs".split(),
}


def _bare(word: str) -> str:
    return re.sub(r"[^a-z]", "", word.lower())


def is_abbreviation(word: str) -> bool:
    """`word` ends with a period. Is the period part of it?"""
    word = word.strip('("“‘[')
    if INITIALS.match(word) or _bare(word) in ALWAYS:
        return True
    last = re.split(r"[-/.]", word.rstrip("."))[-1] + "."  # Ga.-Pac. and Fed.R.Civ.
    if INITIALS.match(last) or _bare(last) in ALWAYS:
        return True
    return last[:1].isupper() and _bare(last) in CAPITALIZED


def sentence_starts(text: str, protected: list[tuple[int, int]]) -> list[int]:
    starts = [0]
    for match in re.finditer(r"([.?!])([\"”’)\]]*)\s+(?=[\"“‘(\[]{0,3}[A-Z0-9])|\n", text):
        if any(a <= match.start() < b - 1 for a, b in protected):
            continue
        if match.group() != "\n":
            if match.group(1) == "." and not match.group(2):
                word = re.search(r"\S+$", text[max(0, match.start() - 30) : match.start() + 1])
                following = re.match(r"[A-Za-z]*", text[match.end() :])
                opens = bool(following) and following.group().lower() in OPENERS  # type: ignore[union-attr]
                if re.match(r"\d[\d.-]*\(\w{1,3}\)", text[match.end() :]):
                    continue  # no sentence starts "13(a)"
                rule = re.search(
                    r"\b(?:Civ|Crim|App|Bankr)\.\s*P\.$", text[max(0, match.start() - 12) : match.start() + 1]
                )
                closes = opens and word is not None and (bool(rule) or _bare(word.group()) not in ALWAYS)
                if word and is_abbreviation(word.group()) and not closes:
                    continue
        starts.append(match.end())
    return starts


# --- Case names -----------------------------------------------------------------------

VERSUS = re.compile(r"\s(?:v|vs)\.?\s+(?=\S)")
ONE_PARTY = re.compile(r"\b(?:In re|Ex parte|(?:In the )?Matter of)\s+(?=\S)", re.I)
CONNECTORS = {
    *"of the and de du des del la le van von der den for in on to by a an at ex rel et al &".split(),
    *"d/b/a f/k/a n/k/a dba aka".split(),
}
SUFFIXES = {*"inc corp co ltd llc llp lp plc pc pllc pa na nv bv ag sa spa srl gmbh sarl ab as kg jr sr ii iii".split()}
ENDS_PARTY = {*"inc ltd llc llp plc gmbh".split()}
SIGNALS = {
    *"see also but cf accord compare with contra eg under as and while because whereas citing quoting".split(),
    *"in of for to by on at a an for".split(),
    *"distinguishing overruling overruled reversing reversed affirming affirmed following abrogating abrogated".split(),
    *"applying interpreting discussing noting adopting rejecting modifying vacating superseding cited quoted".split(),
    *"relying explaining disagreeing criticizing".split(),
}
# What a table of authorities leaves in front of the next name: "........ 12 Plant v. Blazer".
TABLE_PAGE = re.compile(
    r"(?:(?:\.\s?){3,}|\)[\s.]*)(?:passim|[\divxl]+(?:\s*[,-]\s*[\divxl]+)*)\s+(?=[A-Z])|\bpassim\s+(?=[A-Z])"
)


def name_before(text: str, end: int, floor: int = 0) -> tuple[int, str] | None:
    """Read the case name that ends just before `end`. Returns where it starts, and the name."""
    floor = max(floor, end - 320, text.rfind("\n", 0, end) + 1)
    floor = max([floor, *(m.end() for m in TABLE_PAGE.finditer(text, floor, end))])
    window = text[floor:end]
    stop = len(window.rstrip(" ,"))
    marks = [m for m in VERSUS.finditer(window, 0, stop)]
    single = [m for m in ONE_PARTY.finditer(window, 0, stop)]
    if marks and (not single or single[-1].start() < marks[-1].start()):
        start = _party_start(window, marks[-1].start())
        last = window[marks[-1].end() : stop]
        name = f"{window[start : marks[-1].start()].strip()} v. {last}"
        if start >= marks[-1].start():
            return None
    elif single:
        start, last = single[-1].start(), window[single[-1].end() : stop]
        name = window[start:stop]
    else:
        return None
    last = re.sub(r",?\s+(?:No|Nos|Case No|Civ(?:il|\.)?\s*(?:A|Action)\.?\s*No)s?\.\s.*$", "", last)
    if re.search(r"[;()“”\"]", last) or len(last) > 180 or not last[:1].strip():
        return None
    # A name that runs over the end of a sentence is two different things.
    if any(0 < s < len(last) for s in sentence_starts(last, [])):
        return None
    name = re.sub(r",?\s+(?:No|Nos|Case No|Civ(?:il|\.)?\s*(?:A|Action)\.?\s*No)s?\.\s.*$", "", name)
    return floor + start, name.strip(" ,")


def short_name_before(text: str, end: int, floor: int = 0) -> int:
    """Where the short name in "S. Constr., 371 U.S. at 60" starts, or `end` if there is none."""
    floor = max(floor, end - 120, text.rfind("\n", 0, end) + 1)
    window = text[floor:end]
    return floor + min(_party_start(window, len(window.rstrip(" ,"))), len(window))


def _party_start(window: str, end: int) -> int:
    """Walk back word by word over one party's name."""
    words = [(m.start(), m.group()) for m in re.finditer(r"\S+", window[:end])]
    first = len(words)
    for index in range(len(words) - 1, -1, -1):
        word = words[index][1]
        after = [w for _, w in words[index + 1 :]]
        bare = _bare(word)
        if re.search(r"[;:()“”\"?!]", word):
            break
        if not (word[0].isupper() or word[0].isdigit() or word.lower().strip(",.") in CONNECTORS):
            break
        if word[0].isdigit() and word.endswith("."):
            break
        if after:
            following = _bare(after[0])
            if word.endswith(",") and following not in SUFFIXES and "&" not in after[:3] and bare not in SUFFIXES:
                break
            if word.endswith("."):
                if not is_abbreviation(word) or following in OPENERS - CONNECTORS:
                    break
                # "... owned by Acme, Inc. Smith v. Jones": the suffix closes the earlier name.
                if bare in ENDS_PARTY and after[0][0].isupper() and following not in SUFFIXES:
                    break
        first = index
    # Drop signals and prose picked up at the front: "See In re", "In Alice", "and Smith".
    while first < len(words):
        word = words[first][1]
        bare = _bare(word)
        following = _bare(words[first + 1][1]) if first + 1 < len(words) else ""
        prose = bare in SIGNALS and not (bare == "in" and following == "re")
        if (
            word == "&"
            or (prose and not INITIALS.match(word))
            or (word[0].islower() and bare in CONNECTORS - {"de", "du", "la", "van", "von"})
        ):
            first += 1
        else:
            break
    return words[first][0] if first < len(words) else end
