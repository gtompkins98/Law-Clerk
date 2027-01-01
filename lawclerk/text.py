"""Split legal writing into sentences without tripping on its abbreviations."""

from __future__ import annotations

import re

ABBREVIATIONS = {
    *"v vs inc corp co ltd llc cir no nos fed mr mrs ms dr eg ie cf id art sec et al app dist ct".split(),
    *"supp rev stat reg cl pub pat jr sr st ed eds pp p n nn fig figs ex exs op slip cert ann const".split(),
    *"amend appx d j jj c s u f e g i assn bros mfg intl elec elecs sys tech techs labs prods indus".split(),
    *"ins am nat natl univ dept govt assoc assocs ctr comm commn see also jan feb mar apr aug sept oct nov dec".split(),
}


def sentence_starts(text: str, protected: list[tuple[int, int]]) -> list[int]:
    starts = [0]
    for match in re.finditer(r"([.?!])([\"”’)\]]*)\s+(?=[\"“‘(\[]{0,3}[A-Z0-9])|\n", text):
        if match.group() != "\n":
            if any(a <= match.start() < b - 1 for a, b in protected):
                continue
            if match.group(1) == "." and not match.group(2):
                word = re.search(r"([\w.']+)$", text[max(0, match.start() - 20) : match.start()])
                bare = re.sub(r"[.']", "", word.group(1)).lower() if word else ""
                if bare in ABBREVIATIONS:
                    continue
        starts.append(match.end())
    return starts
