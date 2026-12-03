from applymate.config import Settings
from applymate.models import Opportunity
from applymate.schemas import EligibilitySpec
from applymate.services.dedupe import find_duplicate, normalize_url
from applymate.services.eligibility import assess_eligibility


def test_eligibility_returns_all_four_outcomes():
    settings = Settings(_env_file=None)
    spec = EligibilitySpec(
        branches=["Computer Science and Engineering"],
        min_cgpa=7.5,
        graduation_years=[2027],
        degree=["B.Tech"],
    )
    common = {
        "cgpa": 8.2,
        "graduation_year": 2027,
        "degree": "B.Tech",
        "spec": spec,
        "settings": settings,
    }

    assert assess_eligibility(branch="CSE", **common) == "eligible"
    assert assess_eligibility(branch="Computer Science Engineering", **common) == "eligible"
    assert assess_eligibility(branch="Mechanical Engineering", **common) == "not_eligible"
    assert assess_eligibility(branch=None, **common) == "potentially_eligible"
    assert (
        assess_eligibility(
            branch="CSE",
            cgpa=8.2,
            graduation_year=2027,
            degree="B.Tech",
            spec=EligibilitySpec(),
            settings=settings,
        )
        == "insufficient_info"
    )


def test_dedupe_matches_normalized_company_role_and_url(db):
    existing = Opportunity(
        company="Acme Inc.",
        role="Software Engineer",
        application_url="https://careers.acme.com/jobs/123?source=email",
        eligibility={},
        required_documents=[],
        credibility_status="needs_review",
        credibility_reasons=[],
        missing_fields=[],
        conflicting_fields={},
    )
    db.add(existing)
    db.commit()

    found = find_duplicate(
        db,
        company="ACME, Inc",
        role="Software Engineer",
        application_url="https://www.careers.acme.com/jobs/123",
        threshold=88,
    )
    assert found.id == existing.id
    assert normalize_url("https://www.acme.com/apply/?utm_source=email") == "acme.com/apply"


def test_dedupe_does_not_match_unrelated_company(db):
    db.add(
        Opportunity(
            company="Acme Inc.",
            role="Software Engineer",
            application_url="https://careers.acme.com/jobs/123",
            eligibility={},
            required_documents=[],
            credibility_status="needs_review",
            credibility_reasons=[],
            missing_fields=[],
            conflicting_fields={},
        )
    )
    db.commit()

    assert (
        find_duplicate(
            db,
            company="Globex",
            role="Software Engineer",
            application_url="https://careers.globex.com/jobs/456",
            threshold=88,
        )
        is None
    )


def test_dedupe_does_not_merge_different_roles_just_because_url_matches(db):
    db.add(
        Opportunity(
            company="Acme Inc.",
            role="Software Engineer",
            application_url="https://careers.acme.com/jobs",
            summary="Build internal developer tools.",
            eligibility={},
            required_documents=[],
            credibility_status="needs_review",
            credibility_reasons=[],
            missing_fields=[],
            conflicting_fields={},
        )
    )
    db.commit()

    assert (
        find_duplicate(
            db,
            company="Acme Inc.",
            role="Product Designer",
            application_url="https://careers.acme.com/jobs",
            summary="Design customer-facing product experiences.",
            threshold=88,
        )
        is None
    )
