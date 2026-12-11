from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.session import Base, get_db
from app.main import app
from app.models import GitHubAccount, Repository, WorkflowRun
from app.services.auth import SESSION_COOKIE, create_session, encrypt_token
from app.core.config import settings


def make_client(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_db():
        with TestingSession() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr(settings, "session_secret", "test-session-secret-that-is-long-enough")
    monkeypatch.setattr(settings, "token_encryption_key", "test-encryption-secret-that-is-long-enough")
    db = TestingSession()
    first = GitHubAccount(github_id=101, login="octo-one", encrypted_access_token=encrypt_token("token-one"))
    second = GitHubAccount(github_id=202, login="octo-two", encrypted_access_token=encrypt_token("token-two"))
    db.add_all([first, second]); db.flush()
    repo_one = Repository(account_id=first.id, full_name="octo-one/project")
    repo_two = Repository(account_id=second.id, full_name="octo-two/private")
    db.add_all([repo_one, repo_two]); db.flush()
    run_one = WorkflowRun(repository_id=repo_one.id, github_id="1", workflow_name="CI", branch="main", status="completed", conclusion="failure")
    run_two = WorkflowRun(repository_id=repo_two.id, github_id="2", workflow_name="Private CI", branch="main", status="completed", conclusion="success")
    db.add_all([run_one, run_two]); db.commit()
    ids = (first.id, run_one.id, run_two.id)
    db.close()
    return TestClient(app), ids, TestingSession


def test_unauthenticated_user_cannot_read_workspace(monkeypatch):
    client, _, _ = make_client(monkeypatch)
    try:
        assert client.get("/api/auth/status").json()["connected"] is False
        assert client.get("/api/runs").status_code == 401
        assert client.get("/api/repositories").status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_workspace_data_is_scoped_to_signed_in_account(monkeypatch):
    client, (account_id, own_run_id, other_run_id), _ = make_client(monkeypatch)
    client.cookies.set(SESSION_COOKIE, create_session(account_id))
    try:
        assert client.get("/api/auth/status").json()["account"]["login"] == "octo-one"
        repos = client.get("/api/repositories").json()
        assert [repo["full_name"] for repo in repos] == ["octo-one/project"]
        runs = client.get("/api/runs").json()["items"]
        assert [run["id"] for run in runs] == [own_run_id]
        assert client.get(f"/api/runs/{other_run_id}").status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_disconnect_removes_local_account_workspace(monkeypatch):
    client, (account_id, own_run_id, _), TestingSession = make_client(monkeypatch)
    client.cookies.set(SESSION_COOKIE, create_session(account_id))
    try:
        response = client.post("/api/auth/disconnect")
        assert response.status_code == 200
        assert response.json() == {"disconnected": True}
        assert client.get("/api/auth/status").json()["connected"] is False
        with TestingSession() as db:
            assert db.get(GitHubAccount, account_id) is None
            assert db.get(WorkflowRun, own_run_id) is None
    finally:
        app.dependency_overrides.clear()
