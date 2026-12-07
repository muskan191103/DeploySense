
import hashlib
import hmac
import json

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.main as api_module
from app.db.session import Base, get_db
from app.main import app
from app.models import GitHubAccount, Repository, WorkflowRun
from app.services.auth import SESSION_COOKIE, create_session, encrypt_token


def setup_security_test(monkeypatch):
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
        account_one = GitHubAccount(
            github_id=101,
            login="octo-one",
            encrypted_access_token=encrypt_token("token-one"),
        )
        account_two = GitHubAccount(
            github_id=202,
            login="octo-two",
            encrypted_access_token=encrypt_token("token-two"),
        )

        db.add_all([account_one, account_two])
        db.flush()

        repo_one = Repository(
            account_id=account_one.id,
            full_name="octo-one/project",
        )
        repo_two = Repository(
            account_id=account_two.id,
            full_name="octo-two/private",
        )

        db.add_all([repo_one, repo_two])
        db.flush()

        run_one = WorkflowRun(
            repository_id=repo_one.id,
            github_id="1",
            workflow_name="CI",
            branch="main",
            status="completed",
            conclusion="failure",
            log_text="pytest\nAssertionError: expected 3 but got 2",
        )

        run_two = WorkflowRun(
            repository_id=repo_two.id,
            github_id="2",
            workflow_name="Private CI",
            branch="main",
            status="completed",
            conclusion="failure",
            log_text="Private workflow failure",
        )

        db.add_all([run_one, run_two])
        db.commit()

        account_one_id = account_one.id
        other_run_id = run_two.id
        other_repo_id = repo_two.id

    def override_db():
        with TestingSession() as db:
            yield db

    app.dependency_overrides[get_db] = override_db

    client = TestClient(app)
    client.cookies.set(
        SESSION_COOKIE,
        create_session(account_one_id),
    )

    return engine, client, other_run_id, other_repo_id


def cleanup_security_test(engine):
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


def test_account_cannot_analyze_another_accounts_run(monkeypatch):
    engine, client, other_run_id, _ = setup_security_test(monkeypatch)

    monkeypatch.setattr(
        api_module.settings,
        "gemini_api_key",
        "test-key",
    )

    async def should_not_be_called(context):
        raise AssertionError(
            "Gemini must not be called for another account's run"
        )

    monkeypatch.setattr(
        api_module,
        "analyze_with_gemini",
        should_not_be_called,
    )

    try:
        response = client.post(
            f"/api/runs/{other_run_id}/analyze",
            json={"mode": "gemini"},
        )

        assert response.status_code == 404

    finally:
        cleanup_security_test(engine)


def test_account_cannot_sync_another_accounts_repository(monkeypatch):
    engine, client, _, other_repo_id = setup_security_test(monkeypatch)

    async def should_not_be_called(*args, **kwargs):
        raise AssertionError(
            "Repository sync must not run for another account's repository"
        )

    monkeypatch.setattr(
        api_module,
        "sync_one_repository",
        should_not_be_called,
    )

    try:
        response = client.post(
            f"/api/repositories/{other_repo_id}/sync"
        )

        assert response.status_code == 404

    finally:
        cleanup_security_test(engine)


def test_invalid_github_webhook_signature_is_rejected(monkeypatch):
    engine, client, _, _ = setup_security_test(monkeypatch)

    secret = "test-webhook-secret"

    monkeypatch.setattr(
        api_module.settings,
        "github_webhook_secret",
        secret,
    )

    body = json.dumps({
        "action": "completed",
        "repository": {
            "full_name": "octo-one/project",
        },
        "workflow_run": {
            "id": 123,
            "status": "completed",
            "conclusion": "failure",
        },
    }).encode()

    wrong_signature = "sha256=" + hmac.new(
        b"wrong-secret",
        body,
        hashlib.sha256,
    ).hexdigest()

    try:
        response = client.post(
            "/api/webhooks/github",
            content=body,
            headers={
                "X-GitHub-Event": "workflow_run",
                "X-Hub-Signature-256": wrong_signature,
            },
        )

        assert response.status_code == 401

    finally:
        cleanup_security_test(engine)
