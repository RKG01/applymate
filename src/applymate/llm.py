"""LLM client. Gemini is the live backend. FakeLLMClient is for tests and offline runs."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from applymate.config import Settings, get_settings

T = TypeVar("T", bound=BaseModel)

_MISSING_KEY = (
    "GEMINI_API_KEY is not set. Add it to .env, or set APPLYMATE_LLM=fake to run without a key."
)
TEXT_MAX_OUTPUT_TOKENS = 512
JSON_MAX_OUTPUT_TOKENS = 2048
IMAGE_MAX_OUTPUT_TOKENS = 1024


class LLMError(RuntimeError):
    pass


class LLMNotConfigured(LLMError):
    pass


class InvalidJSON(LLMError):
    pass


class LLMClient(Protocol):
    def generate_text(self, prompt: str, system: str) -> str: ...

    def generate_json(self, prompt: str, system: str, schema: type[T]) -> T: ...

    def describe_image(self, image_bytes: bytes, mime_type: str, prompt: str) -> str: ...


def _is_rate_limit(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code is None:
        code = getattr(exc, "status_code", None)
    if code == 429:
        return True
    text = str(exc).lower()
    return "429" in text or "resource_exhausted" in text or "rate limit" in text


class _MinuteCap:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._times: deque[float] = deque()

    def acquire(self) -> None:
        now = time.monotonic()
        while self._times and now - self._times[0] >= 60:
            self._times.popleft()
        if len(self._times) >= self.limit:
            raise LLMError(
                f"Gemini per-minute cap reached ({self.limit}). Wait a minute and retry."
            )
        self._times.append(now)


class GeminiClient:
    def __init__(self, settings: Settings | None = None, sleeper: Callable[[float], None] | None = None) -> None:
        self.settings = settings or get_settings()
        self._sdk: Any = None
        self._cap = _MinuteCap(self.settings.gemini_calls_per_minute)
        self._sleep = sleeper or time.sleep
        self.last_finish_reason: str | None = None

    def _require_key(self) -> None:
        if not self.settings.gemini_api_key:
            raise LLMNotConfigured(_MISSING_KEY)

    def _client(self) -> Any:
        self._require_key()
        if self._sdk is None:
            from google import genai

            self._sdk = genai.Client(api_key=self.settings.gemini_api_key)
        return self._sdk

    def _generation_config(self, **values: Any) -> Any:
        from google.genai import types

        if self.settings.gemini_model.lower().startswith("gemini-2.5-"):
            values["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
        return types.GenerateContentConfig(**values)

    def _response_text(self, response: Any) -> str:
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            reason = getattr(candidates[0], "finish_reason", None)
            if reason is not None:
                self.last_finish_reason = getattr(reason, "name", None) or str(reason)
            else:
                self.last_finish_reason = None
        else:
            self.last_finish_reason = None
        return response.text or ""

    def _with_retry(self, fn: Callable[[], Any]) -> Any:
        delay = 1.0
        last: Exception | None = None
        for attempt in range(3):
            self._cap.acquire()
            try:
                return fn()
            except LLMNotConfigured:
                raise
            except Exception as exc:
                last = exc
                if _is_rate_limit(exc) and attempt < 2:
                    self._sleep(delay)
                    delay *= 2
                    continue
                raise
        assert last is not None
        raise last

    def generate_text(self, prompt: str, system: str) -> str:
        self._require_key()
        self.last_finish_reason = None

        def call() -> str:
            response = self._client().models.generate_content(
                model=self.settings.gemini_model,
                contents=prompt,
                config=self._generation_config(
                    system_instruction=system,
                    max_output_tokens=TEXT_MAX_OUTPUT_TOKENS,
                ),
            )
            return self._response_text(response)

        return self._with_retry(call)

    def generate_json(self, prompt: str, system: str, schema: type[T]) -> T:
        self._require_key()
        self.last_finish_reason = None

        def call() -> T:
            response = self._client().models.generate_content(
                model=self.settings.gemini_model,
                contents=prompt,
                config=self._generation_config(
                    system_instruction=system,
                    max_output_tokens=JSON_MAX_OUTPUT_TOKENS,
                    response_mime_type="application/json",
                    response_schema=schema,
                ),
            )
            raw = self._response_text(response)
            try:
                return schema.model_validate_json(raw)
            except (ValidationError, ValueError) as exc:
                raise InvalidJSON(f"Gemini returned invalid JSON: {exc}") from exc

        return self._with_retry(call)

    def describe_image(self, image_bytes: bytes, mime_type: str, prompt: str) -> str:
        self._require_key()
        from google.genai import types

        def call() -> str:
            part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)
            response = self._client().models.generate_content(
                model=self.settings.gemini_model,
                contents=[part, prompt],
                config=self._generation_config(max_output_tokens=IMAGE_MAX_OUTPUT_TOKENS),
            )
            return self._response_text(response)

        return self._with_retry(call)


class FakeLLMClient:
    """Scripted or heuristic client. Never calls the network."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.json_queue: list[Any] = []
        self.text_queue: list[str] = []
        self.invalid_json_remaining = 0

    def generate_text(self, prompt: str, system: str) -> str:
        self.calls.append({"method": "generate_text", "prompt": prompt, "system": system})
        if self.text_queue:
            return self.text_queue.pop(0)
        return ""

    def generate_json(self, prompt: str, system: str, schema: type[T]) -> T:
        self.calls.append(
            {"method": "generate_json", "prompt": prompt, "system": system, "schema": schema.__name__}
        )
        if self.invalid_json_remaining > 0:
            self.invalid_json_remaining -= 1
            raise InvalidJSON("scripted invalid JSON")
        if self.json_queue:
            item = self.json_queue.pop(0)
            if isinstance(item, Exception):
                raise item
            if isinstance(item, BaseModel):
                return item  # type: ignore[return-value]
            if isinstance(item, str):
                try:
                    return schema.model_validate_json(item)
                except (ValidationError, ValueError) as exc:
                    raise InvalidJSON(str(exc)) from exc
            try:
                return schema.model_validate(item)
            except ValidationError as exc:
                raise InvalidJSON(str(exc)) from exc
        return schema.model_validate(_heuristic_json(prompt, schema.__name__))

    def describe_image(self, image_bytes: bytes, mime_type: str, prompt: str) -> str:
        self.calls.append({"method": "describe_image", "mime_type": mime_type, "prompt": prompt})
        return f"[fake image text {len(image_bytes)} bytes]"


def _field(text: str, label: str) -> str | None:
    import re

    match = re.search(rf"(?im)^{label}\s*:\s*(.+)$", text)
    if not match:
        return None
    return match.group(1).strip()


def _heuristic_json(prompt: str, schema_name: str) -> dict[str, Any]:
    import re

    if schema_name == "ClassificationResult":
        low = prompt.lower()
        if any(word in low for word in ("registration fee", "aadhaar", "aadhar", "bit.ly")):
            label = "suspicious"
        elif "newsletter" in low or "unsubscribe" in low:
            label = "newsletter"
        elif "not selected" in low or "we regret" in low:
            label = "rejection"
        elif "interview" in low and "scheduled" in low:
            label = "interview_notification"
        elif "application received" in low or "thank you for applying" in low:
            label = "application_update"
        elif "internship" in low or "intern" in low:
            label = "internship"
        elif any(word in low for word in ("placement", "hiring", "campus drive", "opening")):
            label = "placement_opportunity"
        else:
            label = "unrelated"
        return {"label": label, "reason": "fake-heuristic"}

    branches = (
        _field(prompt, "Eligible branches")
        or _field(prompt, "Branches")
        or ""
    )
    years_raw = _field(prompt, "Graduation year") or _field(prompt, "Graduation years") or ""
    cgpa_raw = _field(prompt, "Minimum CGPA") or _field(prompt, "Min CGPA") or ""
    docs_raw = _field(prompt, "Documents") or _field(prompt, "Required documents") or ""
    degree_raw = _field(prompt, "Degree") or ""
    years = [int(part) for part in re.findall(r"\d{4}", years_raw)]
    cgpa_match = re.search(r"\d+(?:\.\d+)?", cgpa_raw)
    cgpa = float(cgpa_match.group()) if cgpa_match else None
    return {
        "company": _field(prompt, "Company"),
        "role": _field(prompt, "Role"),
        "type": _field(prompt, "Type"),
        "location": _field(prompt, "Location"),
        "deadline_text": _field(prompt, "Deadline"),
        "deadline_iso": None,
        "eligibility": {
            "branches": [part.strip() for part in branches.split(",") if part.strip()],
            "min_cgpa": cgpa,
            "graduation_years": years,
            "degree": [part.strip() for part in degree_raw.split(",") if part.strip()],
        },
        "required_documents": [part.strip() for part in docs_raw.split(",") if part.strip()],
        "application_url": _field(prompt, "Apply") or _field(prompt, "Application URL"),
        "summary": _field(prompt, "Summary") or _field(prompt, "Role"),
        "missing_fields": [],
        "confidence": 0.9,
    }


_override: LLMClient | None = None


def set_llm_client(client: LLMClient | None) -> None:
    global _override
    _override = client


def get_llm() -> LLMClient:
    if _override is not None:
        return _override
    settings = get_settings()
    if settings.llm_backend.strip().lower() == "fake":
        return FakeLLMClient()
    return GeminiClient(settings)
