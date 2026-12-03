from fastapi.testclient import TestClient

from applymate.database import Base
from applymate.main import app


def main() -> None:
    client = TestClient(app)
    # tables are created on import via bootstrap()
    health = client.get("/health")
    print("health", health.status_code, health.json())
    students = client.get("/students").json()
    print("students", students)
    assert students, "demo seed missing"
    sid = students[0]["id"]
    senders = client.get(f"/students/{sid}/watched-senders")
    print("senders", senders.status_code, senders.json())
    payload = {
        "student_id": sid,
        "platform": "manual",
        "sender": "placement@college.edu",
        "subject": "Milestone 1 smoke check",
        "body": "Manual CRUD smoke-check message.",
    }
    msg = client.post("/messages", json=payload)
    print("message", msg.status_code, msg.json()["id"], msg.json()["content_hash"][:8])
    again = client.post("/messages", json=payload)
    print("idempotent", again.json()["id"] == msg.json()["id"])
    opp = client.post(
        "/opportunities",
        json={"company": "Acme", "role": "SDE Intern", "type": "internship"},
    )
    print("opp", opp.status_code, opp.json()["id"])
    application = client.post(
        "/applications",
        json={
            "student_id": sid,
            "opportunity_id": opp.json()["id"],
            "eligibility_result": "eligible",
        },
    )
    print("application", application.status_code, application.json())
    app_id = application.json()["id"]
    reminder = client.post(
        "/reminders",
        json={
            "application_id": app_id,
            "scheduled_at": "2026-12-04T10:00:00+05:30",
            "type": "notification",
        },
    )
    print("reminder", reminder.status_code, reminder.json()["status"])
    updated = client.patch(
        f"/applications/{app_id}",
        json={"status": "applied", "status_source": "manual"},
    )
    print("applied", updated.json()["status"], updated.json()["applied_at"])
    reminders = client.get(f"/applications/{app_id}/reminders").json()
    print("reminders after apply", reminders)
    activity = client.get(f"/students/{sid}/activity")
    print("activity events", [row["event_type"] for row in activity.json()])
    print("tables", sorted(Base.metadata.tables))


if __name__ == "__main__":
    main()
