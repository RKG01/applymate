"""Match a new extraction to an existing opportunity."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from applymate.models import Opportunity


def normalize_token(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").lower())


def normalize_url(value: str | None) -> str:
    if not value:
        return ""
    parsed = urlsplit(value.strip())
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/").lower()
    return f"{host}{path}"


def find_duplicate(
    db: Session,
    *,
    company: str,
    role: str,
    application_url: str | None,
    summary: str | None = None,
    threshold: int,
) -> Opportunity | None:
    company_key = normalize_token(company)
    role_key = normalize_token(role)
    url_key = normalize_url(application_url)
    if not company_key:
        return None
    rows = list(db.scalars(select(Opportunity)).all())
    best: tuple[int, Opportunity] | None = None
    for row in rows:
        if normalize_token(row.company) != company_key and fuzz.ratio(
            company_key, normalize_token(row.company)
        ) < 92:
            continue
        existing_role = normalize_token(row.role)
        role_similarity = fuzz.ratio(role_key, existing_role)
        same_url = bool(url_key and url_key == normalize_url(row.application_url))
        fuzzy = fuzz.token_set_ratio(
            re.sub(r"[^a-z0-9]+", " ", f"{company} {role} {summary or ''}".lower()).strip(),
            re.sub(
                r"[^a-z0-9]+",
                " ",
                f"{row.company} {row.role} {row.summary or ''}".lower(),
            ).strip(),
        )
        if role_similarity >= threshold and (same_url or fuzzy >= threshold):
            score = (role_similarity + (100 if same_url else fuzzy)) // 2
            if best is None or score > best[0]:
                best = (score, row)
    return best[1] if best else None
