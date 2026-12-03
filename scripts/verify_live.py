"""Run opt-in live Gemini, SMTP, pipeline, and reminder verification."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sqlite3
import sys
import tempfile
import traceback
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

os.chdir(PROJECT_ROOT)
logging.disable(logging.CRITICAL)

from sqlalchemy import create_engine, select
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session

from applymate.config import Settings, get_settings
from applymate.database import Base
from applymate.llm import GeminiClient
from applymate.models import (
    Application,
    Opportunity,
    OpportunitySource,
    Reminder,
    Student,
)
from applymate.schemas import MessageCreate
from applymate.services.application_status import mark_applied
from applymate.services.hashes import utcnow
from applymate.services.notifiers import EmailNotifier, WhatsAppNotifier, set_notifier_clients
from applymate.services.pipeline import ingest_message
from applymate.services.reminders import (
    execute_reminder,
    recompute_application_reminders,
)

EMAIL_RE = re.compile(r"\b([A-Z0-9._%+-]+)@([A-Z0-9.-]+\.[A-Z]{2,})\b", re.I)
INDIA_PHONE_RE = re.compile(r"(?<!\d)\+91[\s-]?\d{10}(?!\d)")
GENERIC_PHONE_RE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)")


class GeminiProbeResult(BaseModel):
    ok: bool


def _mask_email(value: str) -> str:
    local, separator, domain = value.partition("@")
    if not separator:
        return "***"
    return f"{local[:3]}***@{domain}"


def _mask_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    if digits.startswith("91") and len(digits) == 12:
        return f"+91******{digits[-2:]}"
    if len(digits) >= 2:
        return f"***{digits[-2:]}"
    return "***"


def _redact_text(value: str) -> str:
    value = EMAIL_RE.sub(lambda match: _mask_email(match.group(0)), value)
    value = INDIA_PHONE_RE.sub(lambda match: _mask_phone(match.group(0)), value)
    return GENERIC_PHONE_RE.sub(lambda match: _mask_phone(match.group(0)), value)


def _redact_diagnostic(value: str, settings: Settings) -> str:
    for field in (
        "secret_key",
        "gemini_api_key",
        "google_client_secret",
        "twilio_auth_token",
        "smtp_password",
    ):
        secret = getattr(settings, field, "")
        if secret:
            value = value.replace(secret, "[REDACTED_SECRET]")
    value = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED_API_KEY]", value)
    value = re.sub(
        r"(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret)"
        r"(\s*[:=]\s*['\"]?)([^'\"\s,;}]+)",
        r"\1\2[REDACTED_SECRET]",
        value,
    )
    return _redact_text(value)


def _safe_traceback(exc: Exception, settings: Settings) -> str:
    formatted = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    return _redact_diagnostic(formatted, settings)


def _record(results: list[tuple[str, str, str]], name: str, status: str, reason: str) -> None:
    safe_reason = _redact_text(reason).replace("\n", " ")
    results.append((name, status, safe_reason))
    print(f"{status} — {name}: {safe_reason}")


def _read_only_student(settings: Settings, student_id: int) -> dict[str, Any]:
    url = make_url(settings.database_url)
    if url.get_backend_name() != "sqlite":
        raise ValueError("the configured database is not SQLite")
    database = url.database
    if not database or database == ":memory:":
        raise ValueError("the configured SQLite database is not a file-backed database")
    if database.startswith("file:"):
        uri = database + ("&" if "?" in database else "?") + "mode=ro"
    else:
        path = Path(database)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        uri = f"{path.resolve().as_uri()}?mode=ro"

    fields = (
        "id, name, email, phone, branch, degree, cgpa, graduation_year, skills, "
        "timezone, call_consent, calls_enabled, call_window_start, call_window_end, "
        "reminders_enabled"
    )
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        available = {
            row["name"] for row in connection.execute("PRAGMA table_info(students)")
        }
        missing = [field.strip() for field in fields.split(",") if field.strip() not in available]
        if missing:
            raise ValueError(f"student table is missing required columns: {', '.join(missing)}")
        row = connection.execute(
            f"SELECT {fields} FROM students WHERE id = ?", (student_id,)
        ).fetchone()
        if row is None:
            raise LookupError(f"student id {student_id} was not found")
        profile = dict(row)
    try:
        profile["skills"] = json.loads(profile["skills"] or "[]")
    except (TypeError, json.JSONDecodeError):
        profile["skills"] = []
    return profile


def _student_report(profile: dict[str, Any]) -> tuple[bool, str]:
    email = str(profile.get("email") or "")
    phone = str(profile.get("phone") or "")
    branch = str(profile.get("branch") or "").strip()
    degree = str(profile.get("degree") or "").strip()
    timezone_name = str(profile.get("timezone") or "").strip()
    email_ok = parseaddr(email)[1] == email and bool(EMAIL_RE.fullmatch(email))
    phone_ok = bool(re.fullmatch(r"\+91\d{10}", phone))
    cgpa = profile.get("cgpa")
    cgpa_ok = isinstance(cgpa, (int, float)) and 0 < float(cgpa) <= 10
    year = profile.get("graduation_year")
    year_ok = isinstance(year, int) and 2000 <= year <= datetime.now().year + 10
    timezone_ok = True
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        timezone_ok = False
    flags_ok = profile.get("call_consent") in (0, 1, False, True) and profile.get(
        "reminders_enabled"
    ) in (0, 1, False, True)
    details = (
        f"email={_mask_email(email) if email else 'empty'}, "
        f"phone={_mask_phone(phone) if phone else 'empty'}, "
        f"branch={_redact_text(branch) or 'empty'}, degree={_redact_text(degree) or 'empty'}, "
        f"cgpa={cgpa}, graduation_year={year}, timezone={timezone_name or 'empty'}, "
        f"call_consent={bool(profile.get('call_consent'))}, "
        f"reminders_enabled={bool(profile.get('reminders_enabled'))}"
    )
    checks = {
        "email": email_ok,
        "phone": phone_ok,
        "branch": bool(branch),
        "degree": bool(degree),
        "cgpa": cgpa_ok,
        "graduation_year": year_ok,
        "timezone": timezone_ok,
        "call_consent": flags_ok,
        "reminders_enabled": flags_ok,
    }
    failed = [field for field, ok in checks.items() if not ok]
    return not failed, details + (f"; invalid fields: {', '.join(failed)}" if failed else "")


def _config_report(settings: Settings) -> tuple[bool, str]:
    variables = {
        "APPLYMATE_LLM": settings.llm_backend.strip().lower() == "gemini",
        "APPLYMATE_NOTIFIER": settings.notifier_backend.strip().lower() == "real",
        "GEMINI_API_KEY": bool(settings.gemini_api_key),
        "SMTP_HOST": bool(settings.smtp_host),
        "SMTP_PORT": bool(settings.smtp_port),
        "SMTP_USER": bool(settings.smtp_user),
        "SMTP_PASSWORD": bool(settings.smtp_password),
        "SMTP_FROM": bool(settings.smtp_from),
        "NOTIFY_EMAIL_ENABLED": settings.notify_email_enabled,
    }
    rendered = ", ".join(
        f"{key}={'set' if present else 'empty'}"
        for key, present in variables.items()
    )
    missing = [key for key, present in variables.items() if not present]
    fix = f"; fix: set {', '.join(missing)} in .env to the required values" if missing else ""
    return not missing, rendered + fix


def _gemini_error(exc: Exception) -> tuple[str, str]:
    name = type(exc).__name__
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    safe_text = str(exc).lower()
    if name == "LLMNotConfigured":
        return "missing key/configuration error", "set GEMINI_API_KEY in .env"
    if code in (401, 403) or any(
        token in safe_text for token in ("api key", "unauthenticated", "permission denied")
    ):
        return "authentication error", "verify GEMINI_API_KEY is active and has Gemini API access"
    if code == 429 or any(
        token in safe_text for token in ("resource_exhausted", "quota", "rate limit", "429")
    ):
        return "quota/rate-limit error", "wait for quota reset or review the Gemini API quota and billing"
    if code == 404 or any(
        token in safe_text for token in ("model not found", "unknown model", "unsupported model")
    ):
        return "model name not found", "set GEMINI_MODEL to a model available to this API key"
    if any(
        token in name.lower()
        for token in ("connect", "connection", "timeout", "network", "transport", "ssl")
    ) or isinstance(code, int) and 500 <= code < 600:
        return "network error", "check internet access, DNS, firewall, and proxy settings"
    return f"request error ({name})", "check the Gemini SDK/API configuration and retry"


def _smtp_failure(detail: str) -> tuple[str, str]:
    error = detail or "unknown SMTP error"
    lowered = error.lower()
    if "auth" in lowered:
        return (
            f"{error} (authentication failed)",
            "verify SMTP_USER and use an account-approved SMTP app password",
        )
    if "refused" in lowered or "connect" in lowered:
        return (
            error,
            "verify SMTP_HOST and SMTP_PORT and check firewall or provider SMTP access",
        )
    if "ssl" in lowered or "tls" in lowered or "not supported" in lowered:
        return error, "verify the provider's STARTTLS requirements and SMTP_PORT"
    if "recipient" in lowered or "dataerror" in lowered:
        return error, "verify the recipient and that the provider permits SMTP sending"
    if "disconnect" in lowered or "timeout" in lowered:
        return error, "verify SMTP_HOST and SMTP_PORT and check provider/network availability"
    return error, "check SMTP settings and provider restrictions; use an approved app password"


def _copy_student(db: Session, profile: dict[str, Any]) -> Student:
    from datetime import time

    def parse_time(value: str | None, default: str) -> time:
        return time.fromisoformat(value or default)

    student = Student(
        name=profile["name"],
        email=profile["email"],
        phone=profile["phone"],
        branch=profile["branch"],
        degree=profile["degree"],
        cgpa=profile["cgpa"],
        graduation_year=profile["graduation_year"],
        skills=profile["skills"],
        timezone=profile["timezone"],
        call_consent=bool(profile["call_consent"]),
        calls_enabled=bool(profile["calls_enabled"]),
        call_window_start=parse_time(profile["call_window_start"], "09:00:00"),
        call_window_end=parse_time(profile["call_window_end"], "21:00:00"),
        reminders_enabled=bool(profile["reminders_enabled"]),
    )
    db.add(student)
    db.commit()
    db.refresh(student)
    return student


@contextmanager
def _email_temporarily_disabled(settings: Settings, skip_email: bool):
    previous = settings.notify_email_enabled
    if skip_email:
        settings.notify_email_enabled = False
    try:
        yield
    finally:
        settings.notify_email_enabled = previous


def _create_pipeline_run(
    profile: dict[str, Any],
    llm: GeminiClient,
) -> tuple[tempfile.TemporaryDirectory, Any, Opportunity, Application, str]:
    tempdir = tempfile.TemporaryDirectory(prefix="applymate-live-verify-")
    engine = create_engine(
        URL.create("sqlite", database=str(Path(tempdir.name) / "verification.sqlite3")),
        connect_args={"check_same_thread": False},
    )
    try:
        Base.metadata.create_all(engine)
        with Session(engine, expire_on_commit=False) as db:
            student = _copy_student(db, profile)
            now_local = datetime.now(ZoneInfo(student.timezone))
            deadline_text = (now_local + timedelta(days=10)).isoformat(timespec="minutes")
            body = (
                "SAMPLE placement announcement for ApplyMate pipeline verification.\n"
                "Company: Northstar Analytics\n"
                "Role: Software Engineer Intern\nType: Internship\nLocation: Remote\n"
                f"Eligible branches: {student.branch}\n"
                f"Degree: {student.degree}\nMinimum CGPA: 7.0\n"
                f"Graduation years: {student.graduation_year}\n"
                f"Deadline: {deadline_text}\n"
                "Required documents: Resume\nApplication URL: https://example.com/\n"
            )
            message = ingest_message(
                db,
                MessageCreate(
                    student_id=student.id,
                    platform="manual",
                    source_label="ApplyMate live verification SAMPLE only",
                    sender="applymate-verification@example.invalid",
                    subject="[SAMPLE] Software Engineer Intern placement announcement",
                    body=body,
                    received_at=now_local,
                    external_id=f"live-verification-{datetime.now(timezone.utc).timestamp()}",
                ),
                llm=llm,
            )
            source = db.scalar(
                select(OpportunitySource).where(
                    OpportunitySource.message_id == message.id
                )
            )
            opportunity = db.get(Opportunity, source.opportunity_id) if source else None
            application = (
                db.scalar(
                    select(Application).where(
                        Application.student_id == student.id,
                        Application.opportunity_id == source.opportunity_id,
                    )
                )
                if source
                else None
            )
            if (
                message.processing_status != "processed"
                or opportunity is None
                or application is None
            ):
                raise RuntimeError(
                    "pipeline produced no opportunity/application "
                    f"(classification={message.classification or 'none'})"
                )
            if not bool(profile["reminders_enabled"]):
                student.reminders_enabled = True
                db.commit()
                print(
                    "Reminder test note: reminders_enabled was enabled only on the "
                    "temporary student copy; the real profile was not changed."
                )
            return tempdir, engine, opportunity, application, message.classification or "none"
    except Exception:
        engine.dispose()
        tempdir.cleanup()
        raise


def _run_reminder_chain(
    application_id: int,
    engine,
    settings: Settings,
    skip_email: bool,
) -> tuple[bool, str]:
    from applymate.models import ReminderStatus

    with Session(engine, expire_on_commit=False) as db:
        application = db.get(Application, application_id)
        if application is None:
            return False, "temporary application is missing"
        opportunity = db.get(Opportunity, application.opportunity_id)
        if opportunity is None:
            return False, "temporary opportunity is missing"
        opportunity.deadline = utcnow() + timedelta(minutes=90)
        db.commit()
        recompute_application_reminders(db, application.id, now=utcnow())
        pending = list(
            db.scalars(
                select(Reminder)
                .where(
                    Reminder.application_id == application.id,
                    Reminder.status == ReminderStatus.pending.value,
                )
                .order_by(Reminder.scheduled_at, Reminder.id)
            ).all()
        )
        if not pending:
            return False, "no pending reminder was created; check eligibility and reminders_enabled"

        set_notifier_clients(EmailNotifier(settings), WhatsAppNotifier(settings))
        try:
            with _email_temporarily_disabled(settings, skip_email):
                reminder = execute_reminder(db, pending[0].id, now=utcnow())
        finally:
            set_notifier_clients()
        if reminder is None:
            return False, "reminder execution returned no row"
        channels = reminder.channel_results or {}
        email_status = channels.get("email", {}).get("status", "not_reported")
        whatsapp_status = channels.get("whatsapp", {}).get("status", "not_reported")
        print(
            "Reminder channels: "
            f"email={email_status}, WhatsApp={whatsapp_status}"
        )

        mark_applied(db, application.id, "manual")
        remaining = list(
            db.scalars(
                select(Reminder).where(Reminder.application_id == application.id)
            ).all()
        )
        active = [
            row
            for row in remaining
            if row.status
            in {ReminderStatus.pending.value, ReminderStatus.pending_call.value}
        ]
        cancelled_count = sum(
            row.status == ReminderStatus.cancelled.value for row in remaining
        )
        print(
            f"Applied status={application.status}; cancelled={cancelled_count}; "
            f"still_pending={len(active)}"
        )
        if active:
            return False, "some reminders remained pending after mark_applied"
        if not cancelled_count:
            return False, "no pending reminders were cancelled; check the reminder setup"
        if skip_email:
            if settings.notify_whatsapp_enabled and whatsapp_status != "sent":
                return False, f"WhatsApp status was {whatsapp_status}; check Twilio configuration"
            return True, "reminder lifecycle and cancellation passed; email delivery skipped"
        if email_status != "sent":
            error, fix = _smtp_failure(channels.get("email", {}).get("detail", email_status))
            return False, f"reminder email {error}; fix: {fix}"
        if settings.notify_whatsapp_enabled and whatsapp_status != "sent":
            return False, f"WhatsApp status was {whatsapp_status}; check Twilio configuration"
        return True, "urgent reminder executed and remaining reminders were cancelled"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--student-id", type=int, default=2)
    parser.add_argument(
        "--skip-email",
        action="store_true",
        help="skip the SMTP test email and reminder email delivery",
    )
    args = parser.parse_args()

    if args.skip_email:
        print("WARNING: Email sending is skipped for checks 4 and 6.")
    else:
        print(
            "WARNING: This run can send a test email and a reminder email to the "
            "selected student's address. WhatsApp may also be sent if enabled."
        )

    settings = get_settings()
    results: list[tuple[str, str, str]] = []

    config_ok, config_reason = _config_report(settings)
    _record(results, "1. Config", "PASS" if config_ok else "FAIL", config_reason)

    profile: dict[str, Any] | None = None
    student_ok = False
    try:
        profile = _read_only_student(settings, args.student_id)
        student_ok, student_reason = _student_report(profile)
        _record(
            results,
            "2. Student record",
            "PASS" if student_ok else "FAIL",
            student_reason
            if student_ok
            else f"{student_reason}; fix: correct the listed fields in the student profile",
        )
    except (OSError, sqlite3.Error, ValueError, LookupError) as exc:
        _record(
            results,
            "2. Student record",
            "FAIL",
            f"{type(exc).__name__}; fix: verify APPLYMATE_DATABASE_URL and --student-id",
        )

    llm = GeminiClient(settings)
    gemini_ok = False
    try:
        answer = llm.generate_text(
            "Reply with a short greeting.",
            "You are verifying connectivity. Return a brief, non-empty text response.",
        )
        finish_reason = llm.last_finish_reason
        print(f"Gemini raw text: {answer!r}; finish_reason={finish_reason!r}")
        gemini_ok = bool(answer.strip())
        _record(
            results,
            "3. Live Gemini",
            "PASS" if gemini_ok else "FAIL",
            f"non-empty text response (finish_reason={finish_reason or 'unknown'})"
            if gemini_ok
            else (
                f"empty text response (finish_reason={finish_reason or 'unknown'}); "
                "fix: check Gemini output settings and model availability"
            ),
        )
    except Exception as exc:
        category, fix = _gemini_error(exc)
        _record(
            results,
            "3. Live Gemini",
            "FAIL",
            f"{category} ({type(exc).__name__}, "
            f"finish_reason={llm.last_finish_reason or 'unknown'}); fix: {fix}",
        )

    json_ok = False
    try:
        json_result = llm.generate_json(
            'Return {"ok": true}.',
            "Set ok to true and return the requested JSON object.",
            GeminiProbeResult,
        )
        finish_reason = llm.last_finish_reason
        print(
            "Gemini JSON probe:",
            json_result.model_dump(),
            f"finish_reason={finish_reason!r}",
        )
        json_ok = json_result.ok
        _record(
            results,
            "3b. Live Gemini JSON",
            "PASS" if json_ok else "FAIL",
            f"tiny Pydantic schema validated (finish_reason={finish_reason or 'unknown'})"
            if json_ok
            else f"schema was valid but ok={json_result.ok}; fix: check Gemini structured-output behavior",
        )
    except Exception as exc:
        _record(
            results,
            "3b. Live Gemini JSON",
            "FAIL",
            f"{type(exc).__name__} "
            f"(finish_reason={llm.last_finish_reason or 'unknown'}); "
            "fix: verify the configured model supports JSON response schemas",
        )

    if args.skip_email:
        _record(results, "4. Live SMTP", "SKIP", "skipped by --skip-email")
    elif profile is None or not EMAIL_RE.fullmatch(str(profile.get("email") or "")):
        _record(
            results,
            "4. Live SMTP",
            "FAIL",
            "no valid student recipient available; fix: correct the email on the selected student",
        )
    elif not all(
        (
            settings.smtp_host,
            settings.smtp_user,
            settings.smtp_password,
            settings.smtp_from,
        )
    ):
        missing_smtp = [
            name
            for name, value in (
                ("SMTP_HOST", settings.smtp_host),
                ("SMTP_USER", settings.smtp_user),
                ("SMTP_PASSWORD", settings.smtp_password),
                ("SMTP_FROM", settings.smtp_from),
            )
            if not value
        ]
        _record(
            results,
            "4. Live SMTP",
            "FAIL",
            f"{', '.join(missing_smtp)} empty; fix: configure those SMTP variables before sending",
        )
    else:
        try:
            recipient = Student(email=profile["email"])
            email_result = EmailNotifier(settings).send(
                recipient,
                "ApplyMate live verification test",
                "This is a one-time ApplyMate SMTP configuration test. "
                "It is not an application reminder; no action is required.",
            )
            if email_result.status == "sent":
                _record(
                    results,
                    "4. Live SMTP",
                    "PASS",
                    f"test email sent to {_mask_email(profile['email'])}",
                )
            else:
                error, fix = _smtp_failure(email_result.detail)
                _record(
                    results,
                    "4. Live SMTP",
                    "FAIL",
                    f"{error}; fix: {fix}",
                )
        except Exception as exc:
            error, fix = _smtp_failure(type(exc).__name__)
            _record(results, "4. Live SMTP", "FAIL", f"{error}; fix: {fix}")

    pipeline_result: tuple[Opportunity, Application] | None = None
    pipeline_engine = None
    pipeline_tempdir = None
    if profile is None or not student_ok:
        _record(
            results,
            "5. Live pipeline",
            "FAIL",
            "student profile is missing or invalid; fix: correct check 2 and rerun",
        )
    elif not gemini_ok or not json_ok:
        _record(
            results,
            "5. Live pipeline",
            "FAIL",
            "not run because a Gemini text or JSON probe failed; "
            "fix: resolve checks 3 and 3b and rerun",
        )
    else:
        try:
            pipeline_tempdir, pipeline_engine, opportunity, application, classification = (
                _create_pipeline_run(profile, llm)
            )
            pipeline_result = (opportunity, application)
            print(
                "Pipeline result: "
                f"company={_redact_text(opportunity.company)}, "
                f"role={_redact_text(opportunity.role)}, "
                f"deadline={opportunity.deadline.isoformat() if opportunity.deadline else None}, "
                f"credibility_status={opportunity.credibility_status}, "
                f"credibility_reasons={opportunity.credibility_reasons}, "
                f"eligibility_result={application.eligibility_result}, "
                f"priority={application.priority_label}"
            )
            deadline_hours = (
                (opportunity.deadline - utcnow()).total_seconds() / 3600
                if opportunity.deadline
                else None
            )
            deadline_ok = deadline_hours is not None and 9.5 * 24 <= deadline_hours <= 10.5 * 24
            eligibility_ok = application.eligibility_result in {
                "eligible",
                "potentially_eligible",
            }
            if deadline_ok and eligibility_ok:
                _record(
                    results,
                    "5. Live pipeline",
                    "PASS",
                    f"sample processed; classification={classification}",
                )
            else:
                issues = []
                if not deadline_ok:
                    issues.append("deadline was not resolved to about 10 days ahead")
                if not eligibility_ok:
                    issues.append(f"eligibility was {application.eligibility_result}")
                _record(
                    results,
                    "5. Live pipeline",
                    "FAIL",
                    f"{'; '.join(issues)}; fix: adjust only the sample fields to match the verified profile and deadline",
                )
        except Exception as exc:
            safe_trace = _safe_traceback(exc, settings)
            print("Live pipeline exception and sanitized traceback:")
            print(safe_trace, end="" if safe_trace.endswith("\n") else "\n")
            safe_message = _redact_diagnostic(str(exc), settings)
            _record(
                results,
                "5. Live pipeline",
                "FAIL",
                f"{type(exc).__module__}.{type(exc).__qualname__}: {safe_message}; "
                "fix: use the traceback above to resolve the underlying pipeline failure",
            )

    if pipeline_result is None:
        _record(
            results,
            "6. Reminder chain",
            "FAIL",
            "not run because the live pipeline produced no application; fix: resolve check 5 and rerun",
        )
    elif pipeline_engine is None:
        _record(
            results,
            "6. Reminder chain",
            "FAIL",
            "temporary pipeline database unavailable; fix: rerun check 5",
        )
    else:
        application = pipeline_result[1]
        try:
            ok, reason = _run_reminder_chain(
                application.id,
                pipeline_engine,
                settings,
                args.skip_email,
            )
            _record(
                results,
                "6. Reminder chain",
                "PASS" if ok else "FAIL",
                reason if ok else f"{reason}; fix: verify reminder eligibility and notifier settings",
            )
        except Exception as exc:
            _record(
                results,
                "6. Reminder chain",
                "FAIL",
                f"{type(exc).__name__}; fix: verify reminder eligibility and notifier settings",
            )
    if pipeline_engine is not None:
        pipeline_engine.dispose()
    if pipeline_tempdir is not None:
        pipeline_tempdir.cleanup()

    print("\nFinal results")
    print("| Check | Result | Reason |")
    print("| --- | --- | --- |")
    for name, status, reason in results:
        print(f"| {name} | {status} | {_redact_text(reason)} |")
    return 1 if any(status == "FAIL" for _, status, _ in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
