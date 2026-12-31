"""Section lists for the Patent Act and the Lanham Act.

Only the section number is checked, not the subsection or what the statute says. The lists
were taken on 2026-12-31 from uscode.house.gov (Title 35) and law.cornell.edu (Title 15,
chapter 22).
"""

from __future__ import annotations


def _expand(spec: str) -> set[str]:
    sections: set[str] = set()
    for part in spec.split():
        first, _, last = part.partition("-")
        if last:
            sections.update(str(n) for n in range(int(first), int(last) + 1))
        else:
            sections.add(first)
    return sections


PATENT_ACT = _expand(
    "1-13 21-28 32-33 41-42 100-103 105 111-123 131-135 141-146 151-154 156 161-164 171-173 "
    "181-188 200-212 251-257 261-262 267 271-273 281-299 301-307 311-319 321-329 351 361-368 "
    "371-372 374-376 381-390"
)
PATENT_ACT_REPEALED = {"31", "104", "155", "155A", "157", "266", "373"}

LANHAM_ACT = _expand("1051-1066 1067-1072 1091-1096 1111-1127 1141") | {
    "1066a",
    "1066b",
    *(f"1141{letter}" for letter in "abcdefghijklmn"),
}
LANHAM_ACT_REPEALED = {"1121a", "1128", "1129"}

# Lanham Act section numbers and where they are codified.
LANHAM_TO_CODE = {
    **{str(n): str(1050 + n) for n in range(1, 23)},
    "16A": "1066a",
    "16B": "1066b",
    **{str(n): str(1068 + n) for n in range(23, 29)},
    **{str(n): str(1082 + n) for n in range(29, 46)},
    "60": "1141",
    **{str(61 + i): f"1141{letter}" for i, letter in enumerate("abcdefghijklmn")},
}


def check_section(title: str, section: str) -> tuple[str, str]:
    """Return (status, note). Status is "found", "missing", "repealed" or "unchecked"."""
    if title == "35":
        current, old, name = PATENT_ACT, PATENT_ACT_REPEALED, "Title 35 (the Patent Act)"
    elif title == "15" and section[:2] in ("10", "11"):
        current, old, name = LANHAM_ACT, LANHAM_ACT_REPEALED, "the Lanham Act (15 U.S.C. §§ 1051 to 1141n)"
        # 1051 to 1141n is the Lanham Act. Other 10xx and 11xx sections belong to other laws.
        number = int("".join(ch for ch in section if ch.isdigit()) or 0)
        if not 1051 <= number <= 1141:
            return "unchecked", "Only the Patent Act and the Lanham Act are checked."
    else:
        return "unchecked", "Only the Patent Act and the Lanham Act are checked."
    wanted = section.lower()
    if wanted in {s.lower() for s in old}:
        return "repealed", f"§ {section} has been repealed or moved."
    if wanted in {s.lower() for s in current}:
        return "found", ""
    return "missing", f"There is no § {section} in {name}."
