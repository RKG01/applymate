"""Deterministic credibility checks. A hard warning always forces suspicious."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from rapidfuzz import fuzz

from applymate.config import Settings, get_settings
from applymate.models import WatchedSender

PAYMENT = re.compile(
    r"\b(registration fee|processing fee|application fee|fees?|security deposit|pay\s+rs|pay\s+₹|payment of|"
    r"send money|upi id|refundable deposit)\b",
    re.I,
)
SENSITIVE = re.compile(
    r"\b(aadhaar|aadhar|bank (account|details?)|account number|ifsc|one[- ]time password|"
    r"\botp\b|pan card|passport number)\b",
    re.I,
)


def _host(url: str | None) -> str:
    if not url:
        return ""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _registrable(host: str) -> str:
    parts = host.split(".")
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def sender_is_trusted(
    sender: str | None,
    source_label: str | None,
    watchers: list[WatchedSender],
) -> bool:
    sender_l = (sender or "").strip().lower()
    domain = sender_l.split("@", 1)[1] if "@" in sender_l else ""
    label = (source_label or "").strip().lower().lstrip("#")
    for watcher in watchers:
        value = watcher.value.strip().lower().lstrip("@")
        if watcher.kind == "email_address" and sender_l == value:
            return True
        if watcher.kind == "email_domain" and domain == value:
            return True
        if watcher.trusted_tag and label and label == watcher.label.strip().lower().lstrip("#"):
            return True
    return False


def _is_shortener(host: str, shorteners: list[str]) -> bool:
    return any(host == item or host.endswith("." + item) for item in shorteners)


def _is_platform(host: str, platforms: list[str]) -> bool:
    return any(host == item or host.endswith("." + item) for item in platforms)


def _lookalike(host: str, platforms: list[str]) -> bool:
    if not host or _is_platform(host, platforms):
        return False
    registered = _registrable(host)
    for platform in platforms:
        target = _registrable(platform)
        if registered == target:
            return False
        if fuzz.ratio(registered, target) >= 88:
            return True
    return False


def _company_lookalike(host: str, company: str | None) -> bool:
    if not host:
        return False
    label = _registrable(host).split(".", 1)[0].replace("-", "")
    if not label:
        return False
    for token in _company_tokens(company):
        if label == token:
            return False
        if fuzz.ratio(label, token) >= 88:
            return True
    return False


def _text_hosts(text: str) -> list[str]:
    urls = re.findall(r"https?://[^\s<>\"')\]]+", text or "", flags=re.I)
    return [_host(url.rstrip(".,;:)>")) for url in urls]


def _company_tokens(company: str | None) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", (company or "").lower())
    return [token for token in tokens if len(token) >= 4 and token not in {"labs", "corp", "inc"}]


def assess_credibility(
    *,
    sender: str | None,
    source_label: str | None,
    watchers: list[WatchedSender],
    application_url: str | None,
    company: str | None,
    text: str,
    settings: Settings | None = None,
) -> tuple[str, list[str]]:
    settings = settings or get_settings()
    reasons: list[str] = []
    hard = False
    host = _host(application_url)
    candidate_hosts = set(_text_hosts(text))
    if host:
        candidate_hosts.add(host)
    trusted = sender_is_trusted(sender, source_label, watchers)
    if trusted:
        reasons.append("trusted_sender")

    if any(_is_shortener(candidate, settings.url_shortener_domains) for candidate in candidate_hosts):
        hard = True
        reasons.append("url_shortener")
    if PAYMENT.search(text or ""):
        hard = True
        reasons.append("payment_request")
    if SENSITIVE.search(text or ""):
        hard = True
        reasons.append("sensitive_documents")
    if any(
        _lookalike(candidate, settings.known_hiring_platforms)
        or (
            candidate != host
            and _company_lookalike(candidate, company)
        )
        for candidate in candidate_hosts
    ) or _company_lookalike(host, company):
        hard = True
        reasons.append("lookalike_domain")

    score = 0
    if trusted:
        score += settings.credibility_weight_trusted_sender
    if host and _is_platform(host, settings.known_hiring_platforms):
        reasons.append("known_hiring_platform")
        score += settings.credibility_weight_known_platform
    elif host and any(token in host for token in _company_tokens(company)):
        reasons.append("company_domain_match")
        score += settings.credibility_weight_company_domain
    elif host:
        reasons.append("unrecognized_application_domain")

    if hard:
        return "suspicious", reasons
    if trusted and score >= settings.credibility_verified_threshold:
        return "verified", reasons
    return "needs_review", reasons
