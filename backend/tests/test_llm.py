
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.services import llm


VALID_RESULT = {
    "summary": "A test assertion failed.",
    "category": "Test failure",
    "possible_causes": [
        "The expected value differs from the actual value."
    ],
    "evidence": [
        {
            "line": 2,
            "excerpt": "AssertionError: expected 3 but got 2"
        }
    ],
    "suggested_checks": ["Inspect the failing assertion."],
    "uncertainties": ["The root cause is not established."],
    "confidence": 0.9,
}


class FakeModels:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.generate_content = AsyncMock(side_effect=self._generate)

    async def _generate(self, **kwargs):
        if self.error:
            raise self.error
        return self.response


class FakeClient:
    def __init__(self, models):
        self.models = models
        self.aio = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


def install_fake_client(monkeypatch, fake_client):
    monkeypatch.setattr(
        "google.genai.Client",
        lambda **kwargs: fake_client
    )


@pytest.mark.asyncio
async def test_valid_gemini_response(monkeypatch):
    models = FakeModels(
        response=SimpleNamespace(text=json.dumps(VALID_RESULT))
    )
    install_fake_client(monkeypatch, FakeClient(models))
    monkeypatch.setattr(llm.settings, "gemini_api_key", "test-key")

    result = await llm.analyze_with_gemini({
        "workflow": "CI",
        "repository": "octo/project",
        "preprocessed_log": "pytest\nAssertionError: expected 3 but got 2",
    })

    assert result == VALID_RESULT
    assert result["category"] == "Test failure"


@pytest.mark.asyncio
async def test_empty_gemini_response(monkeypatch):
    models = FakeModels(response=SimpleNamespace(text=None))
    install_fake_client(monkeypatch, FakeClient(models))
    monkeypatch.setattr(llm.settings, "gemini_api_key", "test-key")

    with pytest.raises(ValueError, match="empty response"):
        await llm.analyze_with_gemini({
            "preprocessed_log": "failure"
        })


@pytest.mark.asyncio
async def test_invalid_json_response(monkeypatch):
    models = FakeModels(
        response=SimpleNamespace(text="{invalid-json")
    )
    install_fake_client(monkeypatch, FakeClient(models))
    monkeypatch.setattr(llm.settings, "gemini_api_key", "test-key")

    with pytest.raises(ValidationError):
        await llm.analyze_with_gemini({
            "preprocessed_log": "failure"
        })


@pytest.mark.asyncio
async def test_invalid_schema_response(monkeypatch):
    invalid_result = {
        **VALID_RESULT,
        "category": "Invalid category"
    }

    models = FakeModels(
        response=SimpleNamespace(text=json.dumps(invalid_result))
    )
    install_fake_client(monkeypatch, FakeClient(models))
    monkeypatch.setattr(llm.settings, "gemini_api_key", "test-key")

    with pytest.raises(ValidationError):
        await llm.analyze_with_gemini({
            "preprocessed_log": "failure"
        })


@pytest.mark.asyncio
async def test_gemini_503_error_is_propagated(monkeypatch):
    models = FakeModels(
        error=RuntimeError("503 UNAVAILABLE")
    )
    install_fake_client(monkeypatch, FakeClient(models))
    monkeypatch.setattr(llm.settings, "gemini_api_key", "test-key")

    with pytest.raises(RuntimeError, match="503 UNAVAILABLE"):
        await llm.analyze_with_gemini({
            "preprocessed_log": "failure"
        })


@pytest.mark.asyncio
async def test_gemini_request_construction(monkeypatch):
    models = FakeModels(
        response=SimpleNamespace(text=json.dumps(VALID_RESULT))
    )
    install_fake_client(monkeypatch, FakeClient(models))

    monkeypatch.setattr(llm.settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(
        llm.settings,
        "gemini_model",
        "test-gemini-model"
    )

    context = {
        "workflow": "CI",
        "repository": "octo/project",
        "preprocessed_log": "AssertionError",
    }

    await llm.analyze_with_gemini(context)

    call = models.generate_content.await_args.kwargs

    assert call["model"] == "test-gemini-model"
    assert json.dumps(context) in call["contents"]

    config = call["config"]

    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == (
        llm.FailureAnalysis.model_json_schema()
    )
    assert config.thinking_config.thinking_level == "LOW"
