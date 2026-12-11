from datetime import datetime, timezone
from io import BytesIO
from zipfile import BadZipFile, ZipFile

import httpx

from app.core.config import settings

API = "https://api.github.com"


class GitHubIntegrationError(RuntimeError):
    def __init__(self, code: str, message: str, http_status: int):
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.message = message


_last_successful_sync_at: datetime | None = None


def mark_sync_succeeded() -> None:
    global _last_successful_sync_at
    _last_successful_sync_at = datetime.now(timezone.utc)


def last_successful_sync_at() -> str | None:
    return _last_successful_sync_at.isoformat() if _last_successful_sync_at else None


def _check_response(response: httpx.Response) -> None:
    status = response.status_code
    if status == 401:
        raise GitHubIntegrationError(
            "authentication_failed",
            "GitHub rejected the configured token. Check that it is valid and has access to the selected repositories.",
            401,
        )
    if status == 429 or (status == 403 and response.headers.get("X-RateLimit-Remaining") == "0"):
        raise GitHubIntegrationError(
            "rate_limited", "GitHub API rate limit reached. Retry after the reset window.", 429
        )
    if status == 403:
        raise GitHubIntegrationError(
            "authentication_failed",
            "GitHub denied access. Check the token's repository and Actions permissions.",
            403,
        )
    if status == 404:
        raise GitHubIntegrationError("not_found", "GitHub could not find this repository resource.", 404)
    if status >= 500:
        raise GitHubIntegrationError(
            "temporarily_unavailable", "GitHub is temporarily unavailable. Try again shortly.", 503
        )
    if status >= 400:
        raise GitHubIntegrationError(
            "temporarily_unavailable", f"GitHub request failed with status {status}.", 502
        )


async def request(path: str, params: dict | None = None, token: str | None = None):
    token = token or settings.github_token
    if not token:
        raise GitHubIntegrationError(
            "not_configured",
            "GitHub is not connected. Configure GITHUB_TOKEN in the backend environment.",
            503,
        )
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            response = await client.get(f"{API}{path}", params=params, headers=headers)
    except httpx.TimeoutException as exc:
        raise GitHubIntegrationError(
            "temporarily_unavailable", "GitHub request timed out. Try again shortly.", 503
        ) from exc
    except httpx.RequestError as exc:
        raise GitHubIntegrationError(
            "temporarily_unavailable", "GitHub could not be reached. Try again shortly.", 503
        ) from exc
    _check_response(response)
    return response.json()


async def repositories(token: str | None = None):
    return await _all_pages("/user/repos", {"sort": "updated", "per_page": 100, "visibility": "all", "affiliation": "owner,collaborator,organization_member"}, token=token)


async def workflow_runs(owner: str, repo: str, token: str | None = None):
    try:
        runs = await _all_pages(f"/repos/{owner}/{repo}/actions/runs", collection_key="workflow_runs", token=token)
    except GitHubIntegrationError as exc:
        # GitHub can return 404 when Actions is disabled for an otherwise accessible repository.
        if exc.http_status == 404:
            return {"workflow_runs": []}
        raise
    return {"workflow_runs": runs}


async def run_jobs(owner: str, repo: str, run_id: int, token: str | None = None):
    jobs = await _all_pages(
        f"/repos/{owner}/{repo}/actions/runs/{run_id}/jobs",
        collection_key="jobs", token=token,
    )
    return {"jobs": jobs}


async def _all_pages(path: str, params: dict | None = None, collection_key: str | None = None, token: str | None = None) -> list:
    page_size = 100
    page = 1
    items = []
    while True:
        page_params = {**(params or {}), "per_page": page_size, "page": page}
        response = await request(path, page_params, token=token) if token else await request(path, page_params)
        page_items = response if collection_key is None else response.get(collection_key)
        if not isinstance(page_items, list):
            raise GitHubIntegrationError(
                "invalid_response",
                "GitHub returned an unexpected response while listing resources.",
                502,
            )
        items.extend(page_items)
        if len(page_items) < page_size:
            return items
        page += 1


async def integration_status() -> dict:
    base = {
        "token_configured": bool(settings.github_token),
        "last_successful_sync_at": last_successful_sync_at(),
    }
    if not settings.github_token:
        return {
            **base,
            "status": "not_configured",
            "account_login": None,
            "message": "GitHub is not connected. Configure GITHUB_TOKEN in the backend environment to synchronize repositories and workflow runs.",
        }
    try:
        profile = await request("/user")
    except GitHubIntegrationError as exc:
        return {**base, "status": exc.code, "account_login": None, "message": exc.message}
    login = profile.get("login") if isinstance(profile, dict) else None
    return {**base, "status": "connected", "account_login": login, "message": None}


async def run_log_text(owner: str, repo: str, run_id: int, token: str | None = None) -> str:
    token = token or settings.github_token
    if not token:
        raise GitHubIntegrationError(
            "not_configured",
            "GitHub is not connected. Configure GITHUB_TOKEN in the backend environment.",
            503,
        )
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            response = await client.get(f"{API}/repos/{owner}/{repo}/actions/runs/{run_id}/logs", headers=headers)
    except httpx.TimeoutException as exc:
        raise GitHubIntegrationError(
            "temporarily_unavailable", "GitHub log download timed out. Try again shortly.", 503
        ) from exc
    except httpx.RequestError as exc:
        raise GitHubIntegrationError(
            "temporarily_unavailable", "GitHub could not be reached to download logs.", 503
        ) from exc
    if response.status_code == 404:
        raise GitHubIntegrationError(
            "logs_unavailable",
            "Workflow logs are missing or the temporary log archive has expired.",
            404,
        )
    _check_response(response)
    try:
        with ZipFile(BytesIO(response.content)) as archive:
            chunks = [
                archive.read(name).decode("utf-8", errors="replace")
                for name in archive.namelist()
                if name.lower().endswith((".txt", ".log"))
            ]
            if not chunks:
                raise RuntimeError("The workflow log archive contained no readable text logs.")
            return "\n".join(chunks)[:settings.max_log_chars]
    except BadZipFile as exc:
        raise RuntimeError("GitHub returned an invalid workflow log archive.") from exc
