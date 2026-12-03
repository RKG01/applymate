"""Fetch announcement links with manual redirects and per-hop SSRF checks."""

from __future__ import annotations

import io
import re
from contextlib import closing
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from applymate.config import Settings, get_settings
from applymate.services.ssrf import SSRFError, check_url

URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
FOLLOW_HINT = re.compile(r"(apply|career|job|opening|description|intern)", re.I)
JS_SHELL = re.compile(r"(enable javascript|turn on javascript|you need to enable javascript)", re.I)
MIN_TEXT = 80


@dataclass
class FetchedPage:
    url: str
    kind: str
    status: str
    text: str = ""
    html: str = ""
    depth: int = 0
    child_links: list[str] = field(default_factory=list)


def extract_urls(text: str, limit: int) -> list[str]:
    if limit <= 0:
        return []
    found: list[str] = []
    for match in URL_RE.findall(text or ""):
        url = match.rstrip(".,;:)>")
        if url not in found:
            found.append(url)
        if len(found) >= limit:
            break
    return found


def _kind_for(url: str, content_type: str) -> str:
    ctype = content_type.lower()
    path = urlsplit(url).path.lower()
    if "pdf" in ctype or path.endswith(".pdf"):
        return "linked_pdf"
    return "linked_page"


def _html_to_text(html: str) -> str:
    try:
        import trafilatura

        extracted = trafilatura.extract(html) or ""
    except Exception:
        extracted = ""
    if extracted.strip():
        return extracted.strip()
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return soup.get_text("\n", strip=True)


def _pdf_to_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages).strip()


def _docx_to_text(data: bytes) -> str:
    from docx import Document

    document = Document(io.BytesIO(data))
    return "\n".join(p.text for p in document.paragraphs).strip()


def _links_from_html(html: str, base: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    links: list[str] = []
    for anchor in soup.find_all("a", href=True):
        href = urljoin(base, anchor["href"])
        label = anchor.get_text(" ", strip=True)
        if not href.startswith(("http://", "https://")):
            continue
        if FOLLOW_HINT.search(href) or FOLLOW_HINT.search(label):
            if href not in links:
                links.append(href)
    return links


def _looks_like_shell(text: str, html: str) -> bool:
    if JS_SHELL.search(text) or JS_SHELL.search(html):
        return True
    return len(text.strip()) < MIN_TEXT


def _read_body(response: httpx.Response, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise ValueError("response too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _decode_page(url: str, content_type: str, body: bytes) -> tuple[str, str, str]:
    """Return kind, text, html."""
    kind = _kind_for(url, content_type)
    path = urlsplit(url).path.lower()
    ctype = content_type.lower()
    if kind == "linked_pdf" or body[:4] == b"%PDF":
        return "linked_pdf", _pdf_to_text(body), ""
    if "wordprocessingml" in ctype or path.endswith(".docx"):
        return "linked_page", _docx_to_text(body), ""
    html = body.decode("utf-8", errors="replace")
    return "linked_page", _html_to_text(html), html


def fetch_one(client: httpx.Client, url: str, settings: Settings) -> FetchedPage:
    current = url
    hops = 0
    while True:
        try:
            check_url(current)
        except SSRFError:
            return FetchedPage(url=current, kind="linked_page", status="blocked")
        try:
            # A redirect response can set cookies before its destination is checked.
            client.cookies.clear()
            request = client.build_request(
                "GET",
                current,
                headers={"User-Agent": "ApplyMate/0.2", "Accept": "*/*"},
                cookies={},
                timeout=settings.fetch_timeout_seconds,
            )
            request.headers.pop("authorization", None)
            request.headers.pop("cookie", None)
            with closing(
                client.send(
                    request,
                    stream=True,
                    follow_redirects=False,
                    auth=None,
                )
            ) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        return FetchedPage(url=current, kind="linked_page", status="failed")
                    hops += 1
                    if hops > settings.fetch_max_redirects:
                        return FetchedPage(url=current, kind="linked_page", status="failed")
                    current = urljoin(current, location)
                    client.cookies.clear()
                    continue
                if response.status_code >= 400:
                    return FetchedPage(url=current, kind="linked_page", status="failed")
                try:
                    body = _read_body(response, settings.fetch_max_bytes)
                except ValueError:
                    return FetchedPage(url=current, kind="linked_page", status="failed")
                content_type = response.headers.get("content-type", "")
                client.cookies.clear()
        except httpx.HTTPError:
            return FetchedPage(url=current, kind="linked_page", status="failed")
        try:
            kind, text, html = _decode_page(current, content_type, body)
        except Exception:
            return FetchedPage(url=current, kind="linked_page", status="failed")
        if _looks_like_shell(text, html):
            return FetchedPage(
                url=current,
                kind=kind,
                status="too_short_or_js_shell",
                text=text,
                html=html,
            )
        children = _links_from_html(html, current) if html else []
        return FetchedPage(url=current, kind=kind, status="ok", text=text, html=html, child_links=children)


def fetch_message_links(
    texts: list[str],
    *,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> list[FetchedPage]:
    settings = settings or get_settings()
    own_client = client is None
    if client is None:
        client = httpx.Client(follow_redirects=False, trust_env=False)
    try:
        seeds = []
        for text in texts:
            seeds.extend(extract_urls(text, settings.fetch_max_links_per_message))
        queue: list[tuple[str, int]] = []
        seen: set[str] = set()
        for url in seeds[: settings.fetch_max_links_per_message]:
            if url not in seen:
                seen.add(url)
                queue.append((url, 0))
        pages: list[FetchedPage] = []
        while queue and len(pages) < settings.fetch_max_pages_per_message:
            url, depth = queue.pop(0)
            page = fetch_one(client, url, settings)
            page.depth = depth
            pages.append(page)
            if page.status != "ok" or depth >= settings.fetch_max_depth:
                continue
            for child in page.child_links:
                if child in seen:
                    continue
                if len(seen) >= settings.fetch_max_pages_per_message:
                    break
                seen.add(child)
                queue.append((child, depth + 1))
        return pages
    finally:
        if own_client:
            client.close()
