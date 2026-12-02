from app.services.analysis import preprocess, classify, validate_evidence
from app.evaluation.metrics import calculate


def test_preprocess_redacts_secrets_and_ansi():
    text, lines = preprocess("\x1b[31mtoken=ghp_supersecret\x1b[0m\r\n\r\nhello")
    assert "supersecret" not in text and "\x1b" not in text
    assert "[REDACTED]" in text and lines[-1] == "hello"


def test_classification_and_evidence_line_reference():
    result = classify("step setup\nModuleNotFoundError: No module named 'requests'\nexit 1")
    assert result["category"] == "Dependency issue"
    assert result["evidence"][0]["line"] == 2


def test_unknown_when_no_recognized_evidence():
    assert classify("failed") ["category"] == "Unknown or unclassified failure"


def test_evidence_validation_drops_fabricated_excerpt():
    result = {"evidence": [{"excerpt": "actually present"}, {"excerpt": "invented"}]}
    assert len(validate_evidence(result, "actually present")["evidence"]) == 1


def test_metrics_are_empty_without_records_and_handle_longer_assisted_time():
    assert calculate([])["accuracy"] is None
    result = calculate([{"expected_category":"A","predicted_category":"A","manual_seconds":10,"assisted_seconds":15}])
    assert result["accuracy"] == 1 and result["mean_time_reduction_percent"] == -50
