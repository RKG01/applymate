"""Eligibility is plain code. Missing data is never treated as a pass."""

from __future__ import annotations

import re

from applymate.config import Settings, get_settings
from applymate.schemas import EligibilitySpec


def _norm(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def _canonical_branches(value: str, equivalents: dict[str, list[str]]) -> set[str]:
    text = _norm(value)
    found: set[str] = set()
    for key, names in equivalents.items():
        if any(_norm(name) == text or _norm(name) in text.split() or text == _norm(name) for name in names):
            found.add(key)
        if text == key:
            found.add(key)
    if not found and text:
        found.add(text)
    return found


def _branch_match(student_branch: str | None, required: list[str], equivalents: dict[str, list[str]]) -> str:
    if not required:
        return "skip"
    if any(word in _norm(" ".join(required)) for word in ("related", "any", "all branches", "open to")):
        return "soft"
    if not student_branch:
        return "soft"
    student = _canonical_branches(student_branch, equivalents)
    wanted: set[str] = set()
    for item in required:
        wanted |= _canonical_branches(item, equivalents)
    if student & wanted:
        return "pass"
    return "fail"


def _degree_match(student_degree: str | None, required: list[str]) -> str:
    if not required:
        return "skip"
    if any(word in _norm(" ".join(required)) for word in ("any", "related")):
        return "soft"
    if not student_degree:
        return "soft"
    student = _norm(student_degree).replace(" ", "")
    for item in required:
        wanted = _norm(item).replace(" ", "")
        if wanted and (wanted in student or student in wanted):
            return "pass"
    aliases = {
        "btech": "bacheloroftechnology",
        "mtech": "masteroftechnology",
        "bsc": "bachelorofscience",
    }
    student_alias = aliases.get(student, student)
    for item in required:
        wanted = _norm(item).replace(" ", "")
        if aliases.get(wanted, wanted) == student_alias:
            return "pass"
    return "fail"


def assess_eligibility(
    *,
    branch: str | None,
    cgpa: float | None,
    graduation_year: int | None,
    degree: str | None,
    spec: EligibilitySpec,
    settings: Settings | None = None,
) -> str:
    settings = settings or get_settings()
    stated = bool(spec.branches or spec.min_cgpa is not None or spec.graduation_years or spec.degree)
    if not stated:
        return "insufficient_info"

    marks: list[str] = []
    marks.append(_branch_match(branch, spec.branches, settings.branch_equivalents))
    if spec.min_cgpa is not None:
        if cgpa is None:
            marks.append("soft")
        elif cgpa + 1e-9 >= spec.min_cgpa:
            marks.append("pass")
        else:
            marks.append("fail")
    if spec.graduation_years:
        if graduation_year is None:
            marks.append("soft")
        elif graduation_year in spec.graduation_years:
            marks.append("pass")
        else:
            marks.append("fail")
    marks.append(_degree_match(degree, spec.degree))

    if "fail" in marks:
        return "not_eligible"
    if "soft" in marks:
        return "potentially_eligible"
    if "pass" in marks:
        return "eligible"
    return "insufficient_info"


def priority_for(
    *,
    eligibility: str,
    credibility: str,
    hours_left: float | None,
) -> tuple[int, str]:
    urgent = hours_left is not None and 0 <= hours_left <= 24
    soon = hours_left is not None and 0 <= hours_left <= 72
    if eligibility in {"not_eligible", "insufficient_info"}:
        return 0, "low"
    verified = credibility == "verified"
    if not verified:
        if eligibility == "eligible" and urgent:
            return 2, "high"
        if eligibility == "eligible":
            return 1, "medium"
        return 0, "low"
    if eligibility == "potentially_eligible":
        return 1, "medium"
    if urgent:
        return 3, "critical"
    if soon:
        return 2, "high"
    return 1, "medium"
