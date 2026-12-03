from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from applymate.database import SessionLocal
from applymate.llm import FakeLLMClient, set_llm_client
from applymate.main import app
from applymate.models import Application, Opportunity, OpportunitySource, WatchedSender

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
SAMPLES = [
    ("placement_cell_email.txt", "placement@northstar.edu", "Placement Cell (sample)"),
    ("whatsapp_forward.txt", None, "placement-group"),
    ("duplicate_placement_cell_email.txt", "placement@northstar.edu", "Placement Cell (sample)"),
    ("suspicious_shortener_payment.txt", "unknown@sender.example", None),
    ("unrelated_newsletter.txt", "newsletter@campus.example", None),
]


def _student_id(client: TestClient) -> int:
    students = client.get("/students").json()
    if students:
        return students[0]["id"]
    response = client.post(
        "/students",
        json={
            "name": "ApplyMate Demo Student",
            "email": "applymate.demo@example.edu",
            "phone": "+15555550199",
            "branch": "CSE",
            "degree": "B.Tech",
            "cgpa": 8.2,
            "graduation_year": 2027,
            "timezone": "Asia/Kolkata",
        },
    )
    response.raise_for_status()
    return response.json()["id"]


def _ensure_watcher(client: TestClient, student_id: int, label: str) -> None:
    existing = client.get(f"/students/{student_id}/watched-senders").json()
    if any(row["label"].lower() == label.lower() and row["trusted_tag"] for row in existing):
        return
    response = client.post(
        f"/students/{student_id}/watched-senders",
        json={
            "kind": "email_domain",
            "value": "sample.invalid",
            "label": label,
            "trusted_tag": True,
        },
    )
    if response.status_code not in {200, 201, 409}:
        response.raise_for_status()


def main() -> None:
    client = TestClient(app)
    student_id = _student_id(client)
    _ensure_watcher(client, student_id, "Placement Cell (sample)")
    _ensure_watcher(client, student_id, "placement-group")
    fake = FakeLLMClient()
    set_llm_client(fake)
    try:
        with patch("applymate.services.pipeline.fetch_message_links", return_value=[]):
            for filename, sender, source_label in SAMPLES:
                body = (FIXTURES / filename).read_text(encoding="utf-8")
                response = client.post(
                    "/messages",
                    json={
                        "student_id": student_id,
                        "platform": "whatsapp" if "whatsapp" in filename else "manual",
                        "sender": sender,
                        "source_label": source_label,
                        "subject": filename.removesuffix(".txt"),
                        "body": body,
                    },
                )
                response.raise_for_status()
                message = response.json()

                with SessionLocal() as db:
                    source = (
                        db.query(OpportunitySource)
                        .filter(OpportunitySource.message_id == message["id"])
                        .first()
                    )
                    opportunity = db.get(Opportunity, source.opportunity_id) if source else None
                    application = (
                        db.query(Application)
                        .filter(
                            Application.student_id == student_id,
                            Application.opportunity_id == opportunity.id,
                        )
                        .first()
                        if opportunity
                        else None
                    )
                    outcome = {
                        "message_id": message["id"],
                        "classification": message["classification"],
                        "opportunity_id": opportunity.id if opportunity else None,
                        "opportunity_source_count": len(opportunity.sources) if opportunity else 0,
                        "company": opportunity.company if opportunity else None,
                        "role": opportunity.role if opportunity else None,
                        "credibility": opportunity.credibility_status if opportunity else None,
                        "eligibility": application.eligibility_result if application else None,
                    }
                print(filename, outcome)
    finally:
        set_llm_client(None)
        client.close()


if __name__ == "__main__":
    main()
