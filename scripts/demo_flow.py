"""Exercise the core ApplyMate demo flow with isolated local fakes."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.engine import URL, make_url

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
os.chdir(PROJECT_ROOT)


class FlowAbort(RuntimeError):
    pass


def _safe_error(exc: Exception) -> str:
    value = str(exc)
    for key in (
        "GEMINI_API_KEY",
        "SMTP_PASSWORD",
        "TWILIO_AUTH_TOKEN",
        "GOOGLE_CLIENT_SECRET",
        "APPLYMATE_SECRET_KEY",
    ):
        secret = os.environ.get(key, "")
        if secret:
            value = value.replace(secret, "[REDACTED_SECRET]")
    value = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED_API_KEY]", value)
    value = re.sub(
        r"(?i)(api[_-]?key|token|password|secret)(\s*[:=]\s*['\"]?)([^'\"\s,;}]+)",
        r"\1\2[REDACTED_SECRET]",
        value,
    )
    return value.replace("\n", " ")


def _record(
    results: list[tuple[str, bool, str]],
    name: str,
    passed: bool,
    detail: str,
) -> None:
    results.append((name, passed, detail))
    print(f"{'PASS' if passed else 'FAIL'} - {name}: {detail}")


def _require(
    results: list[tuple[str, bool, str]],
    name: str,
    passed: bool,
    detail: str,
) -> None:
    _record(results, name, passed, detail)
    if not passed:
        raise FlowAbort(f"{name} did not pass")


def _queue_opportunity(
    fake_llm,
    *,
    company: str,
    role: str,
    deadline: datetime,
    application_url: str,
) -> None:
    from applymate.schemas import ClassificationResult, EligibilitySpec, ExtractionResult

    fake_llm.json_queue.extend(
        [
            ClassificationResult(label="internship", reason="sample internship"),
            ExtractionResult(
                company=company,
                role=role,
                type="Internship",
                location="Remote",
                deadline_text=deadline.isoformat(),
                deadline_iso=deadline.isoformat(),
                eligibility=EligibilitySpec(
                    branches=["CSE"],
                    min_cgpa=7.0,
                    graduation_years=[2027],
                    degree=["B.Tech CSE"],
                ),
                required_documents=["Resume"],
                application_url=application_url,
                summary="Sample software engineering internship.",
                missing_fields=[],
                confidence=0.99,
            ),
        ]
    )


def _post_sample_message(
    client,
    fake_llm,
    *,
    student_id: int,
    company: str,
    suffix: str,
) -> dict[str, Any]:
    deadline = (datetime.now(timezone.utc) + timedelta(days=5)).replace(
        microsecond=0
    )
    app_url = f"https://careers.{company.lower().replace(' ', '')}.example/apply"
    _queue_opportunity(
        fake_llm,
        company=company,
        role="Software Engineer Intern",
        deadline=deadline,
        application_url=app_url,
    )
    response = client.post(
        "/messages",
        json={
            "student_id": student_id,
            "platform": "manual",
            "source_label": "Placement Cell",
            "sender": "placement@college.edu",
            "subject": f"[SAMPLE] {company} Software Engineer Intern",
            "body": (
                f"SAMPLE placement announcement from {company}.\n"
                "Role: Software Engineer Intern\n"
                "Type: Internship\nEligible branches: CSE\nDegree: B.Tech CSE\n"
                "Minimum CGPA: 7.0\nGraduation years: 2027\n"
                f"Deadline: {deadline.isoformat()}\nRequired documents: Resume"
            ),
            "received_at": datetime.now(timezone.utc).isoformat(),
            "external_id": f"demo-flow-{suffix}",
        },
    )
    if response.status_code != 200:
        raise FlowAbort(f"POST /messages returned HTTP {response.status_code}")

    opportunity_response = client.get("/opportunities")
    if opportunity_response.status_code != 200:
        raise FlowAbort(f"GET /opportunities returned HTTP {opportunity_response.status_code}")
    opportunity = next(
        row for row in opportunity_response.json() if row["company"] == company
    )
    applications_response = client.get(
        "/applications", params={"student_id": student_id}
    )
    if applications_response.status_code != 200:
        raise FlowAbort(
            f"GET /applications returned HTTP {applications_response.status_code}"
        )
    application = next(
        row
        for row in applications_response.json()
        if row["opportunity_id"] == opportunity["id"]
    )
    return {
        "message": response.json(),
        "opportunity": opportunity,
        "application": application,
    }


def _twilio_signature(settings, path: str, call_id: int, params: dict[str, str]) -> str:
    from twilio.request_validator import RequestValidator

    url = f"{settings.public_base_url.rstrip('/')}{path}?call_id={call_id}"
    return RequestValidator(settings.twilio_auth_token).compute_signature(url, params)


def run_flow(results: list[tuple[str, bool, str]]) -> None:
    environment_keys = (
        "APPLYMATE_DATABASE_URL",
        "APPLYMATE_DEMO_MODE",
        "APPLYMATE_LLM",
        "APPLYMATE_NOTIFIER",
        "APPLYMATE_PUBLIC_BASE_URL",
        "APPLYMATE_SECRET_KEY",
        "NOTIFY_EMAIL_ENABLED",
        "NOTIFY_WHATSAPP_ENABLED",
        "GEMINI_API_KEY",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USER",
        "SMTP_PASSWORD",
        "SMTP_FROM",
        "TWILIO_ACCOUNT_SID",
        "TWILIO_AUTH_TOKEN",
        "TWILIO_VOICE_FROM",
        "TWILIO_WEBHOOK_BASE_URL",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
    )
    original_environment = {key: os.environ.get(key) for key in environment_keys}
    old_llm = None
    old_start = None
    old_telephony_factory = None
    try:
        with tempfile.TemporaryDirectory(prefix="applymate-demo-flow-") as directory:
            database_path = Path(directory) / "applymate.sqlite3"
            database_url = URL.create(
                "sqlite", database=database_path.as_posix()
            ).render_as_string(hide_password=False)
            os.environ.update(
                {
                    "APPLYMATE_DATABASE_URL": database_url,
                    "APPLYMATE_DEMO_MODE": "true",
                    "APPLYMATE_LLM": "fake",
                    "APPLYMATE_NOTIFIER": "fake",
                    "APPLYMATE_PUBLIC_BASE_URL": "http://testserver",
                    "APPLYMATE_SECRET_KEY": "demo-flow-only-secret",
                    "NOTIFY_EMAIL_ENABLED": "true",
                    "NOTIFY_WHATSAPP_ENABLED": "true",
                    "GEMINI_API_KEY": "",
                    "SMTP_HOST": "",
                    "SMTP_PORT": "587",
                    "SMTP_USER": "",
                    "SMTP_PASSWORD": "",
                    "SMTP_FROM": "",
                    "TWILIO_ACCOUNT_SID": "",
                    "TWILIO_AUTH_TOKEN": "demo-flow-signature-token",
                    "TWILIO_VOICE_FROM": "",
                    "TWILIO_WEBHOOK_BASE_URL": "",
                    "GOOGLE_CLIENT_ID": "",
                    "GOOGLE_CLIENT_SECRET": "",
                }
            )

            from applymate.config import get_settings

            get_settings.cache_clear()
            from applymate import main as app_module
            from applymate.database import engine as app_engine
            from applymate.llm import FakeLLMClient, set_llm_client
            from applymate.services import scheduler as scheduler_service
            from applymate.services import voice_calls
            from applymate.services.notifiers import (
                FakeEmailNotifier,
                FakeWhatsAppNotifier,
                set_notifier_clients,
            )
            from applymate.services.telephony import FakeTelephonyClient

            settings = get_settings()
            jobstore_url = scheduler_service._jobstore_url(settings.database_url)
            jobstore_path = Path(make_url(jobstore_url).database)
            if jobstore_path.resolve() == database_path.resolve():
                raise FlowAbort("scheduler jobstore is not isolated from the app database")

            fake_llm = FakeLLMClient()
            fake_email = FakeEmailNotifier()
            fake_whatsapp = FakeWhatsAppNotifier()
            fake_telephony = FakeTelephonyClient()
            old_start = app_module.start_scheduler
            old_telephony_factory = voice_calls.get_telephony_client
            app_module.start_scheduler = lambda: scheduler_service.scheduler.start(paused=True)
            voice_calls.get_telephony_client = lambda _settings=None: fake_telephony
            set_llm_client(fake_llm)
            set_notifier_clients(fake_email, fake_whatsapp)

            try:
                from fastapi.testclient import TestClient

                with TestClient(app_module.app) as client:
                    student_response = client.post(
                        "/students",
                        json={
                            "name": "ApplyMate Demo Flow Student",
                            "email": "demo.flow@example.edu",
                            "phone": "+15555550201",
                            "branch": "CSE",
                            "degree": "B.Tech CSE",
                            "cgpa": 7.2,
                            "graduation_year": 2027,
                            "skills": ["python"],
                            "timezone": "Asia/Kolkata",
                            "call_consent": True,
                            "calls_enabled": True,
                            "reminders_enabled": True,
                        },
                    )
                    _require(
                        results,
                        "a. Create student",
                        student_response.status_code == 200,
                        f"HTTP {student_response.status_code}",
                    )
                    student_id = student_response.json()["id"]

                    watched_response = client.post(
                        f"/students/{student_id}/watched-senders",
                        json={
                            "kind": "email_address",
                            "value": "placement@college.edu",
                            "label": "Placement Cell",
                            "trusted_tag": True,
                        },
                    )
                    _require(
                        results,
                        "Trusted sample sender",
                        watched_response.status_code == 200,
                        f"HTTP {watched_response.status_code}",
                    )

                    first = _post_sample_message(
                        client,
                        fake_llm,
                        student_id=student_id,
                        company="Beta Corp",
                        suffix="beta",
                    )
                    first_app_id = first["application"]["id"]
                    first_opp = first["opportunity"]
                    print(
                        "b. Opportunity: "
                        f"{first_opp['company']} | {first_opp['role']} | "
                        f"{first_opp['deadline']} | {first_opp['credibility_status']} | "
                        f"{first['application']['eligibility_result']}"
                    )
                    _require(
                        results,
                        "b. Process sample message",
                        first_opp["company"] == "Beta Corp"
                        and first["application"]["eligibility_result"] == "eligible"
                        and first_opp["credibility_status"] == "verified",
                        "Beta Corp opportunity created, verified, and eligible",
                    )

                    first_reminders_response = client.get(
                        f"/applications/{first_app_id}/reminders"
                    )
                    first_reminders = first_reminders_response.json()
                    pending_types = {
                        (row["type"], row["offset_hours"], row["status"])
                        for row in first_reminders
                    }
                    expected = {
                        ("notification", 24, "pending"),
                        ("notification", 6, "pending"),
                        ("call", 2, "pending"),
                    }
                    print(
                        "c. Pending reminders: "
                        + ", ".join(
                            f"{kind}@{offset}h={status}"
                            for kind, offset, status in sorted(pending_types)
                        )
                    )
                    _require(
                        results,
                        "c. Initial reminder schedule",
                        first_reminders_response.status_code == 200
                        and expected.issubset(pending_types),
                        "24h and 6h notifications plus 2h call are pending",
                    )

                    fire_response = client.post(
                        f"/demo/reminders/{first_app_id}/fire-now"
                    )
                    fired = fire_response.json() if fire_response.status_code == 200 else {}
                    channels = fired.get("channel_results", {})
                    print(
                        "d. Fired reminder channels: "
                        f"email={channels.get('email', {}).get('status')}, "
                        f"whatsapp={channels.get('whatsapp', {}).get('status')}"
                    )
                    _require(
                        results,
                        "d. Fire next reminder",
                        fire_response.status_code == 200
                        and channels.get("email", {}).get("status") == "sent"
                        and channels.get("whatsapp", {}).get("status") == "sent",
                        f"HTTP {fire_response.status_code}; both fake channels sent",
                    )

                    second = _post_sample_message(
                        client,
                        fake_llm,
                        student_id=student_id,
                        company="Gamma Labs",
                        suffix="gamma",
                    )
                    second_app_id = second["application"]["id"]
                    second_initial = client.get(
                        f"/applications/{second_app_id}/reminders"
                    ).json()
                    deadline_response = client.post(
                        f"/demo/applications/{second_app_id}/set-deadline-in/90"
                    )
                    updated_reminders = client.get(
                        f"/applications/{second_app_id}/reminders"
                    ).json()
                    urgent_pending = [
                        row
                        for row in updated_reminders
                        if row["status"] == "pending"
                    ]
                    print(
                        "e. 90-minute deadline: "
                        f"HTTP {deadline_response.status_code}; pending="
                        + ", ".join(
                            f"{row['type']}@{row['offset_hours']}h"
                            for row in urgent_pending
                        )
                        + f"; call reminders pending={sum(row['type'] == 'call' for row in urgent_pending)}"
                    )
                    _require(
                        results,
                        "e. Urgent notification and call handling",
                        deadline_response.status_code == 200
                        and len(second_initial) == 3
                        and len(urgent_pending) == 1
                        and urgent_pending[0]["type"] == "notification"
                        and urgent_pending[0]["offset_hours"] == -1,
                        "urgent notification is scheduled; call reminder is omitted under 2h",
                    )

                    urgent_fire = client.post(
                        f"/demo/reminders/{second_app_id}/fire-now"
                    )
                    urgent_data = urgent_fire.json() if urgent_fire.status_code == 200 else {}
                    urgent_channels = urgent_data.get("channel_results", {})
                    repeat_fire = client.post(
                        f"/demo/reminders/{second_app_id}/fire-now"
                    )
                    print(
                        "e. Urgent fire: "
                        f"HTTP {urgent_fire.status_code}, "
                        f"email={urgent_channels.get('email', {}).get('status')}, "
                        f"whatsapp={urgent_channels.get('whatsapp', {}).get('status')}; "
                        f"repeat fire HTTP {repeat_fire.status_code}: "
                        f"{repeat_fire.json().get('detail', '')}"
                    )
                    _require(
                        results,
                        "e. Fire urgent and explain repeat",
                        urgent_fire.status_code == 200
                        and urgent_channels.get("email", {}).get("status") == "sent"
                        and urgent_channels.get("whatsapp", {}).get("status") == "sent"
                        and repeat_fire.status_code == 409
                        and "No pending reminder" in repeat_fire.json().get("detail", ""),
                        "urgent notification fired; subsequent request gets a clear 409",
                    )

                    patch_response = client.patch(
                        f"/applications/{first_app_id}",
                        json={"status": "applied", "status_source": "manual"},
                    )
                    first_after_patch = client.get(
                        f"/applications/{first_app_id}/reminders"
                    ).json()
                    stale_jobs = [
                        scheduler_service.reminder_job_id(row["id"])
                        for row in first_after_patch
                        if scheduler_service.scheduler.get_job(
                            scheduler_service.reminder_job_id(row["id"])
                        )
                        is not None
                    ]
                    remaining_active = [
                        row
                        for row in first_after_patch
                        if row["status"] in {"pending", "pending_call"}
                    ]
                    print(
                        "f. Applied via PATCH: "
                        f"status={patch_response.json().get('status')}; "
                        f"cancelled={sum(row['status'] == 'cancelled' for row in first_after_patch)}; "
                        f"active={len(remaining_active)}; scheduled jobs left={len(stale_jobs)}"
                    )
                    _require(
                        results,
                        "f. Stop reminders on applied",
                        patch_response.status_code == 200
                        and patch_response.json().get("status") == "applied"
                        and not remaining_active
                        and not stale_jobs,
                        "remaining reminders cancelled and scheduler jobs removed",
                    )

                    call_response = client.post(
                        f"/demo/calls/{second_app_id}/call-now"
                    )
                    call_data = call_response.json() if call_response.status_code == 200 else {}
                    call_id = call_data.get("id")
                    _require(
                        results,
                        "g. Start fake call",
                        call_response.status_code == 200
                        and call_data.get("status") == "initiated"
                        and bool(call_id)
                        and len(fake_telephony.calls) == 1,
                        f"HTTP {call_response.status_code}; FakeTelephonyClient initiated the call",
                    )

                    answer_path = "/voice/answer"
                    answer_signature = _twilio_signature(
                        settings, answer_path, call_id, {}
                    )
                    answer_response = client.post(
                        f"{answer_path}?call_id={call_id}",
                        data={},
                        headers={"X-Twilio-Signature": answer_signature},
                    )
                    answer_ok = (
                        answer_response.status_code == 200
                        and "ApplyMate, an AI assistant" in answer_response.text
                    )
                    _require(
                        results,
                        "g. Voice answer",
                        answer_ok,
                        "signed answer callback returned the ApplyMate AI disclosure",
                    )

                    respond_path = "/voice/respond"
                    keypad_params = {"Digits": "1"}
                    keypad_signature = _twilio_signature(
                        settings, respond_path, call_id, keypad_params
                    )
                    keypad_response = client.post(
                        f"{respond_path}?call_id={call_id}",
                        data=keypad_params,
                        headers={"X-Twilio-Signature": keypad_signature},
                    )
                    status_path = "/voice/status"
                    status_params = {
                        "CallSid": call_data["twilio_call_sid"],
                        "CallStatus": "completed",
                        "AnsweredBy": "human",
                    }
                    status_signature = _twilio_signature(
                        settings, status_path, call_id, status_params
                    )
                    status_response = client.post(
                        f"{status_path}?call_id={call_id}",
                        data=status_params,
                        headers={"X-Twilio-Signature": status_signature},
                    )
                    final_application = client.get(
                        f"/applications/{second_app_id}"
                    ).json()
                    final_call = client.get(f"/calls/{call_id}").json()
                    print(
                        "g. Voice result: "
                        f"keypad HTTP {keypad_response.status_code}, "
                        f"status callback HTTP {status_response.status_code}, "
                        f"application={final_application.get('status')}/"
                        f"{final_application.get('status_source')}, "
                        f"call={final_call.get('status')}"
                    )
                    _require(
                        results,
                        "g. Keypad and completed callback",
                        keypad_response.status_code == 200
                        and status_response.status_code == 204
                        and final_application.get("status") == "applied"
                        and final_application.get("status_source") == "student_reported"
                        and final_call.get("status") == "completed",
                        "keypad 1 marked applied; completed status recorded",
                    )
            finally:
                set_llm_client(None)
                set_notifier_clients(None, None)
                app_module.start_scheduler = old_start
                voice_calls.get_telephony_client = old_telephony_factory
                app_engine.dispose()
                scheduler_service.scheduler._jobstores["default"].engine.dispose()
    finally:
        for key, value in original_environment.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        try:
            from applymate.config import get_settings

            get_settings.cache_clear()
        except ImportError:
            pass


def main() -> int:
    results: list[tuple[str, bool, str]] = []
    try:
        run_flow(results)
    except Exception as exc:
        if not results or results[-1][1]:
            _record(
                results,
                "Unexpected flow error",
                False,
                f"{type(exc).__name__}: {_safe_error(exc)}",
            )
        trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        safe_trace = "\n".join(_safe_error(line) for line in trace.splitlines())
        print(f"Flow stopped ({type(exc).__name__}). Sanitized traceback:\n{safe_trace}")

    print("\nFinal results")
    print("| Step | Result | Details |")
    print("| --- | --- | --- |")
    for name, passed, detail in results:
        safe_detail = detail.replace("|", "\\|").replace("\n", " ")
        print(f"| {name} | {'PASS' if passed else 'FAIL'} | {safe_detail} |")
    return 0 if results and all(passed for _, passed, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
