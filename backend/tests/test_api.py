import hashlib
import hmac
import json
from datetime import datetime

from app.main import app, health
import app.main as api_module
from fastapi.testclient import TestClient
from app.db.session import Base, get_db
from app.models import Repository, WorkflowRun
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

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
        repository = Repository(full_name="example/api", is_synthetic=True)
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

    def override_db():
        with TestingSession() as db:
            yield db

    async def deterministic_only(_context):
        return None

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr(api_module, "analyze_with_llm", deterministic_only)
    try:
        client = TestClient(app)
        analyzed = client.post(f"/api/runs/{run_id}/analyze")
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

    async def repositories():
        return [{"full_name": "octo/project"}]

    remote_run = {
        "id": 4041, "name": "CI", "head_branch": "main", "head_sha": "abc123",
        "status": "completed", "conclusion": "success",
        "run_started_at": "2026-01-01T10:00:00Z", "created_at": "2026-01-01T10:00:00Z",
        "updated_at": "2026-01-01T10:01:30Z",
        "html_url": "https://github.com/octo/project/actions/runs/4041",
    }

    async def workflow_runs(_owner, _repo):
        return {"workflow_runs": [remote_run.copy()]}

    def override_db():
        with TestingSession() as db:
            yield db

    monkeypatch.setattr(api_module.github, "repositories", repositories)
    monkeypatch.setattr(api_module.github, "workflow_runs", workflow_runs)
    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        assert client.post("/api/repositories/sync").json()["created"] == 1
        repository_id = client.get("/api/repositories").json()[0]["id"]
        first = client.post(f"/api/repositories/{repository_id}/sync").json()
        second = client.post(f"/api/repositories/{repository_id}/sync").json()
        assert first["imported"] == 1 and second["imported"] == 0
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
        run = client.get("/api/runs?page_size=10").json()["items"][0]
        assert run["workflow_name"] == "CI"
        assert run["branch"] == "main"
        assert run["status"] == "completed"
        assert run["conclusion"] == "success"
        assert run["duration_seconds"] == 120
    finally:
        app.dependency_overrides.pop(get_db, None)
        test_engine.dispose()
