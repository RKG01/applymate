import hashlib
from datetime import datetime, timezone
from typing import Optional


def content_hash(*, platform: str, sender: Optional[str], subject: Optional[str], body: str) -> str:
    raw = "\n".join(
        [
            platform.strip().lower(),
            (sender or "").strip().lower(),
            (subject or "").strip(),
            body.strip(),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
