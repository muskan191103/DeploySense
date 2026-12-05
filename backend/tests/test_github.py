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


def test_repository_listing_fetches_all_pages(monkeypatch):
    requested_pages = []

    async def paged_request(path, params=None):
        requested_pages.append((path, params["page"], params["per_page"]))
        start = (params["page"] - 1) * params["per_page"]
        end = start + (100 if params["page"] == 1 else 1)
        return [{"full_name": f"owner/repo-{index}"} for index in range(start, end)]

    monkeypatch.setattr(github, "request", paged_request)
    repos = asyncio.run(github.repositories())

    assert len(repos) == 101
    assert [page for _, page, _ in requested_pages] == [1, 2]
    assert all(per_page == 100 for _, _, per_page in requested_pages)


@pytest.mark.parametrize(
    ("function", "path", "collection_key"),
    [
        (lambda: github.workflow_runs("owner", "repo"), "/repos/owner/repo/actions/runs", "workflow_runs"),
        (lambda: github.run_jobs("owner", "repo", 7), "/repos/owner/repo/actions/runs/7/jobs", "jobs"),
    ],
)
def test_workflow_resource_listing_fetches_all_pages(monkeypatch, function, path, collection_key):
    requested_pages = []

    async def paged_request(request_path, params=None):
        requested_pages.append((request_path, params["page"]))
        count = 100 if params["page"] == 1 else 1
        return {collection_key: [{"id": index} for index in range(count)]}

    monkeypatch.setattr(github, "request", paged_request)
    result = asyncio.run(function())

    assert len(result[collection_key]) == 101
    assert requested_pages == [(path, 1), (path, 2)]


def test_paginated_listing_rejects_unexpected_github_response(monkeypatch):
    async def invalid_request(_path, _params=None):
        return {"unexpected": []}

    monkeypatch.setattr(github, "request", invalid_request)
    with pytest.raises(github.GitHubIntegrationError) as error:
        asyncio.run(github.workflow_runs("owner", "repo"))

    assert error.value.code == "invalid_response"
