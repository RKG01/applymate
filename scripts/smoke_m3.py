from datetime import timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient

from applymate.config import get_settings
from applymate.llm import set_llm_client
from applymate.main import app
from applymate.services.hashes import utcnow
from applymate.services.notifiers import FakeEmailNotifier, FakeWhatsAppNotifier, set_notifier_clients
from applymate.services import reminders, scheduler


def main() -> None:
    settings = get_settings()
    if not settings.demo_mode:
        raise SystemExit("Set APPLYMATE_DEMO_MODE=true in .env to run this demo.")

    settings.notify_email_enabled = True
    settings.notify_whatsapp_enabled = True
    set_notifier_clients(FakeEmailNotifier(), FakeWhatsAppNotifier())
    set_llm_client(None)
    client = TestClient(app)
    try:
        with (
            patch.object(reminders, "schedule_reminder", lambda _: None),
            patch.object(scheduler, "schedule_reminder", lambda _: None),
        ):
            students = client.get("/students")
            students.raise_for_status()
            if not students.json():
                student = client.post(
                    "/students",
                    json={
                        "name": "ApplyMate Reminder Demo",
                        "email": "reminder.demo@example.edu",
                        "phone": "+15555550197",
                        "branch": "CSE",
                        "degree": "B.Tech",
                        "cgpa": 8.0,
                        "graduation_year": 2027,
                        "timezone": "Asia/Kolkata",
                    },
                )
                student.raise_for_status()
                student_id = student.json()["id"]
            else:
                student_id = students.json()[0]["id"]

            opportunity = client.post(
                "/opportunities",
                json={
                    "company": "SampleCo",
                    "role": "Software Engineer Intern",
                    "type": "internship",
                    "deadline": (utcnow() + timedelta(days=2)).isoformat(),
                    "application_url": "https://careers.sampleco.example/apply",
                    "eligibility": {},
                    "required_documents": ["resume"],
                    "summary": "Clearly labelled reminder smoke-test opportunity.",
                    "credibility_status": "verified",
                },
            )
            opportunity.raise_for_status()
            application = client.post(
                "/applications",
                json={
                    "student_id": student_id,
                    "opportunity_id": opportunity.json()["id"],
                    "eligibility_result": "eligible",
                },
            )
            application.raise_for_status()
            application_id = application.json()["id"]

            changed = client.post(
                f"/demo/applications/{application_id}/set-deadline-in/3"
            )
            changed.raise_for_status()
            print("deadline moved close:", changed.json())

            reminders_response = client.get(f"/applications/{application_id}/reminders")
            reminders_response.raise_for_status()
            urgent = next(
                row for row in reminders_response.json()
                if row["status"] == "pending" and row["offset_hours"] == -1
            )
            fired = client.post(f"/demo/reminders/{application_id}/fire-now")
            fired.raise_for_status()
            print("fired reminder:", {
                "id": fired.json()["id"],
                "status": fired.json()["status"],
                "channels": fired.json()["channel_results"],
            })

            future_reminder = client.post(
                "/reminders",
                json={
                    "application_id": application_id,
                    "scheduled_at": (utcnow() + timedelta(hours=1)).isoformat(),
                    "type": "notification",
                    "offset_hours": 12,
                    "status": "pending",
                },
            )
            future_reminder.raise_for_status()
            applied = client.patch(
                f"/applications/{application_id}",
                json={"status": "applied", "status_source": "manual"},
            )
            applied.raise_for_status()
            remaining = client.get(f"/applications/{application_id}/reminders")
            remaining.raise_for_status()
            print("mark applied:", applied.json()["status"])
            print(
                "reminder states:",
                [(row["id"], row["status"], row["skip_reason"]) for row in remaining.json()],
            )
            assert urgent["status"] == "pending"
            assert any(row["status"] == "cancelled" for row in remaining.json())
    finally:
        set_notifier_clients()
        client.close()


if __name__ == "__main__":
    main()
