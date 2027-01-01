"""Decide whether the case at a citation is the case the brief named."""

from __future__ import annotations

import re

from rapidfuzz.distance import OSA

# Words that appear in too many captions to identify a party.
COMMON = {
    *"inc incorporated corp corporation co company ltd limited llc lp llp plc gmbh sa ag the of and in re".split(),
    *"ex parte et al for a an v vs matter application united states us america director patents trademarks".split(),
    *"commissioner patent trademark office international intl int'l national natl group holdings".split(),
    *"industries indus products prods systems sys technologies techs technology tech laboratories labs".split(),
    *"services servs".split(),
}


def _tokens(name: str) -> list[str]:
    name = name.lower().replace("’", "'").replace("&", " ")
    return [word.replace("'", "") for word in re.findall(r"[a-z0-9][a-z0-9']*", name)]


def _same_word(a: str, b: str) -> bool:
    """True for equal words and for abbreviations, such as Elecs and Electronics."""
    if a == b:
        return True
    short, long = sorted((a, b), key=len)
    if len(short) < 3 or short[0] != long[0]:
        return False
    if long.startswith(short):
        return True
    # A contraction keeps its letters in order and starts the same way: Intl, Mfg, Commcns.
    remaining = iter(long)
    return short[:2] == long[:2] and len(short) >= 4 and all(letter in remaining for letter in short.rstrip("s"))


def _party_matches(party: str, caption: list[str]) -> bool | None:
    """None when the party's name has no word distinctive enough to compare."""
    words = _tokens(party)
    distinctive = [w for w in words if w not in COMMON and len(w) > 1]
    if not distinctive:
        return None
    return any(_same_word(word, other) for word in distinctive for other in caption)


def compare_names(cited: str, *captions: str) -> str:
    """Return "same", "partial" or "different"."""
    caption = [word for text in captions for word in _tokens(text)]
    if not cited or not caption:
        return "partial"
    parties = re.split(r"\s+v\.?s?\.?\s+", cited, maxsplit=1)
    results = [r for r in (_party_matches(p, caption) for p in parties) if r is not None]
    if not results:
        return "partial"
    if all(results):
        return "same"
    return "partial" if any(results) else "different"


def misspelled(cited: str, *captions: str) -> tuple[str, str] | None:
    """A party's name that is a letter or two off from the caption, such as Marshal for Marshall."""
    words = {word.lower(): word for text in captions for word in re.findall(r"[A-Za-z]+", text)}
    for match in re.finditer(r"(?<![\w'’&-])[A-Z][A-Za-z]{4,}(?![\w'’.&-])", cited):
        word = match.group()
        if word.lower() in words or word.lower() in COMMON:
            continue
        for other in words.values():
            if len(other) < 5 or other.lower() in COMMON or word.lower().rstrip("s") == other.lower().rstrip("s"):
                continue
            if OSA.distance(word.lower(), other.lower()) <= (1 if len(word) < 8 else 2):
                return word, other.capitalize() if other.isupper() else other
    return None
