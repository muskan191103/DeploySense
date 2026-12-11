import hashlib
import hmac
import json
from datetime import datetime

from app.main import app, health
import app.main as api_module
from fastapi.testclient import TestClient
from app.db.session import Base, get_db
from app.models import GitHubAccount, Repository, WorkflowRun
from app.services.auth import SESSION_COOKIE, create_session, encrypt_token
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

def create_test_account(db, monkeypatch, login="octo-user"):
    monkeypatch.setattr(api_module.settings, "session_secret", "test-session-secret-that-is-long-enough")
    monkeypatch.setattr(api_module.settings, "token_encryption_key", "test-encryption-secret-that-is-long-enough")
    account = GitHubAccount(github_id=98765, login=login, encrypted_access_token=encrypt_token("fake-token"))
    db.add(account); db.flush()
    return account


def test_health_and_run_pagination():
    assert health()["status"] == "ok"
    schema = app.openapi()
    assert "/api/runs" in schema["paths"]
    params = schema["paths"]["/api/runs"]["get"]["parameters"]
    page = next(p for p in params if p["name"] == "page")
    assert page["schema"]["minimum"] == 1


def test_validation_rejects_bad_pagination():
    params = app.openapi()["paths"]["/api/runs"]["get"]["parameters"]
    size = next(p for p in params if p["name"] == "page_size")
    assert size["schema"]["minimum"] == 1 and size["schema"]["maximum"] == 100


def test_health_reports_database_status():
    response = TestClient(app).get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["database_connected"] is True


def test_cors_allows_both_local_frontend_origins():
    client = TestClient(app)
    for origin in ("http://localhost:5173", "http://127.0.0.1:5173"):
        response = client.options(
            "/api/health",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == origin


def test_run_analysis_detail_and_similar_api_flow(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with TestingSession() as db:
        account = create_test_account(db, monkeypatch)
        repository = Repository(account_id=account.id, full_name="example/api", is_synthetic=False)
        db.add(repository)
        db.flush()
        run = WorkflowRun(
            repository_id=repository.id, github_id="fixture-1", workflow_name="tests",
            branch="main", status="completed", conclusion="failure",
            log_text="pytest\nAssertionError: expected 3 but got 2", is_synthetic=True,
        )
        db.add(run)
        db.commit()
        run_id = run.id
        account_id = account.id

    def override_db():
        with TestingSession() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, create_session(account_id))
        analyzed = client.post(f"/api/runs/{run_id}/analyze", json={"mode": "deterministic"})
        assert analyzed.status_code == 200
        assert analyzed.json()["category"] == "Test failure"
        assert analyzed.json()["evidence"][0]["line"] == 2
        detail = client.get(f"/api/runs/{run_id}")
        assert detail.status_code == 200 and "AssertionError" in detail.json()["log_text"]
        similar = client.get(f"/api/runs/{run_id}/similar")
        assert similar.status_code == 200 and similar.json() == []
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def test_github_sync_is_idempotent(monkeypatch):
    test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(test_engine)
    TestingSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

    async def repositories(token=None):
        return [{"id": 12345, "full_name": "octo/project", "private": False}]

    remote_run = {
        "id": 4041, "name": "CI", "head_branch": "main", "head_sha": "abc123",
        "status": "completed", "conclusion": "success",
        "run_started_at": "2026-01-01T10:00:00Z", "created_at": "2026-01-01T10:00:00Z",
        "updated_at": "2026-01-01T10:01:30Z",
        "html_url": "https://github.com/octo/project/actions/runs/4041",
    }

    async def workflow_runs(_owner, _repo, token=None):
        return {"workflow_runs": [remote_run.copy()]}

    async def run_log_text(_owner, _repo, _run_id, token=None):
        return "Unit test failure"

    def override_db():
        with TestingSession() as db:
            yield db

    with TestingSession() as db:
        account = create_test_account(db, monkeypatch)
        account_id = account.id
        db.commit()
    monkeypatch.setattr(api_module.github, "repositories", repositories)
    monkeypatch.setattr(api_module.github, "workflow_runs", workflow_runs)
    monkeypatch.setattr(api_module.github, "run_log_text", run_log_text)
    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, create_session(account_id))
        result = client.post("/api/repositories/sync", json={"repository_ids": [12345]})
        assert result.status_code == 200 and result.json()["synced"] == 1
        repository_id = client.get("/api/repositories").json()[0]["id"]
        first = client.post(f"/api/repositories/{repository_id}/sync").json()
        second = client.post(f"/api/repositories/{repository_id}/sync").json()
        assert first["imported"] == 0 and second["imported"] == 0
        runs = client.get("/api/runs?page_size=10").json()
        assert runs["total"] == 1
        assert runs["items"][0]["duration_seconds"] == 90
        remote_run.update({"name": "CI (updated)", "conclusion": "failure"})
        client.post(f"/api/repositories/{repository_id}/sync")
        refreshed = client.get("/api/runs?page_size=10").json()["items"][0]
        assert refreshed["workflow_name"] == "CI (updated)"
        assert refreshed["conclusion"] == "failure"
    finally:
        app.dependency_overrides.pop(get_db, None)
        test_engine.dispose()


def test_signed_github_webhook_updates_existing_run(monkeypatch):
    test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(test_engine)
    TestingSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    with TestingSession() as db:
        repository = Repository(full_name="octo/project")
        db.add(repository)
        db.flush()
        db.add(WorkflowRun(
            repository_id=repository.id,
            github_id="4041",
            workflow_name="Old workflow name",
            branch="old-branch",
            status="in_progress",
            started_at=datetime.fromisoformat("2026-01-01T10:00:00+00:00"),
        ))
        db.commit()

    def override_db():
        with TestingSession() as db:
            yield db

    secret = "local-webhook-secret"
    monkeypatch.setattr(api_module.settings, "github_webhook_secret", secret)
    app.dependency_overrides[get_db] = override_db
    payload = {
        "action": "completed",
        "repository": {"full_name": "octo/project"},
        "workflow_run": {
            "id": 4041,
            "name": "CI",
            "head_branch": "main",
            "head_sha": "abc123",
            "status": "completed",
            "conclusion": "success",
            "run_started_at": "2026-01-01T10:00:00Z",
            "updated_at": "2026-01-01T10:02:00Z",
            "html_url": "https://github.com/octo/project/actions/runs/4041",
        },
    }
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    try:
        client = TestClient(app)
        response = client.post(
            "/api/webhooks/github",
            content=body,
            headers={"X-GitHub-Event": "workflow_run", "X-Hub-Signature-256": signature},
        )
        assert response.status_code == 200
        assert response.json() == {"accepted": True, "processed": True}
        assert client.get("/api/runs?page_size=10").status_code == 401
        with TestingSession() as db:
            run = db.query(WorkflowRun).filter_by(github_id="4041").one()
            assert run.workflow_name == "CI"
            assert run.branch == "main"
            assert run.status == "completed"
            assert run.conclusion == "success"
            assert run.duration_seconds == 120
    finally:
        app.dependency_overrides.pop(get_db, None)
        test_engine.dispose()
