
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
import app.main as api_module
from app.db.session import Base, get_db
from app.models import Analysis, GitHubAccount, Repository, WorkflowRun
from app.services.auth import SESSION_COOKIE, create_session, encrypt_token


def setup_analysis_test(monkeypatch):
    """Create an isolated database, authenticated account, and failed workflow run."""
    monkeypatch.setattr(
        api_module.settings,
        "session_secret",
        "test-session-secret-that-is-long-enough",
    )
    monkeypatch.setattr(
        api_module.settings,
        "token_encryption_key",
        "test-encryption-secret-that-is-long-enough",
    )

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    TestingSession = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
    )

    with TestingSession() as db:
        account = GitHubAccount(
            github_id=98765,
            login="octo-user",
            encrypted_access_token=encrypt_token("fake-token"),
        )
        db.add(account)
        db.flush()

        repository = Repository(
            account_id=account.id,
            full_name="example/api",
            is_synthetic=False,
        )
        db.add(repository)
        db.flush()

        run = WorkflowRun(
            repository_id=repository.id,
            github_id="fixture-1",
            workflow_name="tests",
            branch="main",
            status="completed",
            conclusion="failure",
            log_text="pytest\nAssertionError: expected 3 but got 2",
            is_synthetic=True,
        )
        db.add(run)
        db.commit()

        account_id = account.id
        run_id = run.id

    def override_db():
        with TestingSession() as db:
            yield db

    app.dependency_overrides[get_db] = override_db

    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE, create_session(account_id))

    return engine, TestingSession, client, run_id


def cleanup_analysis_test(engine):
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


def valid_gemini_result():
    return {
        "summary": "A test assertion failed.",
        "category": "Test failure",
        "possible_causes": ["An expected value did not match the actual value."],
        "evidence": [
            {
                "line": 2,
                "excerpt": "AssertionError: expected 3 but got 2",
            }
        ],
        "suggested_checks": ["Review the assertion and expected value."],
        "uncertainties": [],
        "confidence": 0.95,
    }


def test_gemini_analysis_success_and_evidence_validation(monkeypatch):
    engine, TestingSession, client, run_id = setup_analysis_test(monkeypatch)

    monkeypatch.setattr(api_module.settings, "gemini_api_key", "test-gemini-key")

    result = valid_gemini_result()
    result["evidence"].append(
        {"line": 99, "excerpt": "This line does not exist"}
    )

    async def fake_gemini_analysis(context):
        assert "preprocessed_log" in context
        assert "AssertionError" in context["preprocessed_log"]
        return result.copy()

    monkeypatch.setattr(
        api_module,
        "analyze_with_gemini",
        fake_gemini_analysis,
    )

    try:
        response = client.post(
            f"/api/runs/{run_id}/analyze",
            json={"mode": "gemini"},
        )

        assert response.status_code == 200
        data = response.json()

        assert data["category"] == "Test failure"
        assert data["is_live_ai"] is True
        assert data["analysis_source"] == "Gemini AI"

        # Invalid evidence must be removed.
        assert len(data["evidence"]) == 1
        assert data["evidence"][0]["line"] == 2

        # Verify that the result was persisted.
        with TestingSession() as db:
            saved = db.scalar(
                select(Analysis).where(Analysis.run_id == run_id)
            )
            assert saved is not None
            assert saved.category == "Test failure"
            assert saved.payload["analysis_source"] == "Gemini AI"

    finally:
        cleanup_analysis_test(engine)


def test_gemini_missing_api_key(monkeypatch):
    engine, _, client, run_id = setup_analysis_test(monkeypatch)

    monkeypatch.setattr(api_module.settings, "gemini_api_key", "")

    try:
        response = client.post(
            f"/api/runs/{run_id}/analyze",
            json={"mode": "gemini"},
        )

        assert response.status_code == 503
        assert "not configured" in response.json()["detail"]

    finally:
        cleanup_analysis_test(engine)


def test_gemini_503_returns_api_502(monkeypatch):
    engine, _, client, run_id = setup_analysis_test(monkeypatch)

    monkeypatch.setattr(api_module.settings, "gemini_api_key", "test-gemini-key")

    async def failing_gemini_analysis(context):
        raise RuntimeError("Gemini service unavailable: 503")

    monkeypatch.setattr(
        api_module,
        "analyze_with_gemini",
        failing_gemini_analysis,
    )

    try:
        response = client.post(
            f"/api/runs/{run_id}/analyze",
            json={"mode": "gemini"},
        )

        assert response.status_code == 502
        assert "temporarily unavailable" in response.json()["detail"]

    finally:
        cleanup_analysis_test(engine)


def test_invalid_gemini_response_returns_502(monkeypatch):
    engine, _, client, run_id = setup_analysis_test(monkeypatch)

    monkeypatch.setattr(api_module.settings, "gemini_api_key", "test-gemini-key")

    async def invalid_gemini_analysis(context):
        raise ValueError("Gemini returned invalid JSON or schema")

    monkeypatch.setattr(
        api_module,
        "analyze_with_gemini",
        invalid_gemini_analysis,
    )

    try:
        response = client.post(
            f"/api/runs/{run_id}/analyze",
            json={"mode": "gemini"},
        )

        assert response.status_code == 502

    finally:
        cleanup_analysis_test(engine)


def test_repeated_gemini_analysis_updates_existing_record(monkeypatch):
    engine, TestingSession, client, run_id = setup_analysis_test(monkeypatch)

    monkeypatch.setattr(api_module.settings, "gemini_api_key", "test-gemini-key")

    call_count = 0

    async def fake_gemini_analysis(context):
        nonlocal call_count
        call_count += 1

        result = valid_gemini_result()
        result["summary"] = f"Analysis result {call_count}"
        return result

    monkeypatch.setattr(
        api_module,
        "analyze_with_gemini",
        fake_gemini_analysis,
    )

    try:
        first = client.post(
            f"/api/runs/{run_id}/analyze",
            json={"mode": "gemini"},
        )
        second = client.post(
            f"/api/runs/{run_id}/analyze",
            json={"mode": "gemini"},
        )

        assert first.status_code == 200
        assert second.status_code == 200
        assert second.json()["summary"] == "Analysis result 2"

        with TestingSession() as db:
            records = db.scalars(
                select(Analysis).where(Analysis.run_id == run_id)
            ).all()

            assert len(records) == 1
            assert records[0].summary == "Analysis result 2"

    finally:
        cleanup_analysis_test(engine)
