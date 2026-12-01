import asyncio

import httpx
import pytest

from app.core.config import settings
from app.services import github


def test_missing_token_reports_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "github_token", None)
    status = asyncio.run(github.integration_status())
    assert status["status"] == "not_configured"
    assert status["token_configured"] is False
    assert "GITHUB_TOKEN" in status["message"]


def test_valid_token_status_never_returns_token(monkeypatch):
    monkeypatch.setattr(settings, "github_token", object())

    async def successful_request(path, params=None):
        assert path == "/user"
        assert params is None
        return {"login": "deploysense-user"}

    monkeypatch.setattr(github, "request", successful_request)
    status = asyncio.run(github.integration_status())
    assert status["status"] == "connected"
    assert status["token_configured"] is True
    assert status["account_login"] == "deploysense-user"
    assert "token" not in status


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(401), "authentication_failed"),
        (httpx.Response(403, headers={"X-RateLimit-Remaining": "0"}), "rate_limited"),
        (httpx.Response(429), "rate_limited"),
        (httpx.Response(503), "temporarily_unavailable"),
    ],
)
def test_github_response_status_classification(response, expected):
    with pytest.raises(github.GitHubIntegrationError) as error:
        github._check_response(response)
    assert error.value.code == expected


def test_configured_but_rejected_token_status(monkeypatch):
    monkeypatch.setattr(settings, "github_token", object())

    async def rejected_request(_path, _params=None):
        raise github.GitHubIntegrationError("authentication_failed", "Token rejected", 401)

    monkeypatch.setattr(github, "request", rejected_request)
    status = asyncio.run(github.integration_status())
    assert status["status"] == "authentication_failed"
    assert status["token_configured"] is True
