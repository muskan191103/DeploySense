import re
from app.core.config import settings

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
SECRET_PATTERNS = [
    re.compile(r"(?i)(token|password|secret|api[_-]?key)(\s*[:=]\s*)([^\s,;]+)"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9._-]+"),
]
RULES = [
    ("Dependency issue", [r"ModuleNotFoundError", r"Could not resolve", r"npm ERR!.*(ERESOLVE|404)", r"No matching distribution", r"dependency.*(install|resolve)"], .88),
    ("Test failure", [r"AssertionError", r"FAILED\s+[^ ]+", r"Expected .* but got", r"tests? failed", r"pytest.*failed"], .9),
    ("Compilation or build error", [r"SyntaxError", r"error TS\d+", r"compilation failed", r"Build failed", r"cannot find symbol"], .88),
    ("Configuration problem", [r"missing required", r"environment variable.*(not set|missing)", r"Invalid configuration", r"permission denied"], .78),
    ("Infrastructure or network error", [r"ECONNRESET", r"ETIMEDOUT", r"timed out", r"502 Bad Gateway", r"connection refused", r"No space left on device"], .78),
]
CAUSES = {
    "Dependency issue": ["The requested package may be missing, unavailable at the selected version, or incompatible with another dependency."],
    "Test failure": ["The observed assertion or test condition did not match the expected result; inspect the test inputs and recent behavior changes."],
    "Compilation or build error": ["The compiler or build tool reported a source or build configuration issue near the cited diagnostic."],
    "Configuration problem": ["A required environment value or permission may be missing or invalid for this workflow context."],
    "Infrastructure or network error": ["A network, runner, or external service interruption may have prevented the job from completing."],
}


def preprocess(log: str, max_chars: int | None = None) -> tuple[str, list[str]]:
    clean = ANSI.sub("", (log or "").replace("\r\n", "\n").replace("\r", "\n"))
    for pattern in SECRET_PATTERNS:
        clean = pattern.sub(lambda m: (m.group(1) + m.group(2) + "[REDACTED]") if m.lastindex and m.lastindex >= 3 else "[REDACTED]", clean)
    lines = [re.sub(r"[\t ]+", " ", line).strip() for line in clean.splitlines()]
    limit = max_chars or settings.max_log_chars
    bounded = "\n".join(lines)[:limit]
    # Keep blank and repeated lines so evidence line numbers still map to the source log.
    return bounded, bounded.splitlines()


def classify(log: str) -> dict:
    cleaned, lines = preprocess(log)
    hits: list[tuple[int, int, str, str, float]] = []
    for category, patterns, confidence in RULES:
        for i, line in enumerate(lines):
            if not line:
                continue
            for pattern in patterns:
                if re.search(pattern, line, re.I):
                    hits.append((i, len(hits), category, line, confidence))
    if not hits:
        return {"category": "Unknown or unclassified failure", "confidence": 0.2, "indicators": [], "summary": "The run failed, but the available log does not establish a specific failure category.", "evidence": [], "suggested_checks": ["Review the complete job log and workflow configuration."], "uncertainties": ["No recognizable failure signature was found."], "cleaned_log": cleaned}
    # Prefer the earliest strong signal; later stack traces often repeat symptoms.
    first = min(hits, key=lambda h: (h[0], -h[4]))
    category, confidence = first[2], first[4]
    relevant = [h for h in hits if h[2] == category][:5]
    evidence = [{"line": h[0] + 1, "excerpt": h[3]} for h in relevant]
    summary = f"Observed {category.lower()} evidence: {first[3][:180]}"
    return {"category": category, "confidence": confidence, "indicators": [x[3] for x in relevant], "summary": summary, "possible_causes": CAUSES.get(category, []), "evidence": evidence, "suggested_checks": ["Inspect the cited log lines and the surrounding job context.", "Verify recent changes to the related workflow, configuration, or dependencies."], "uncertainties": ["These are evidence-based hypotheses; logs alone may not establish the root cause."], "cleaned_log": cleaned}


def validate_evidence(result: dict, log: str) -> dict:
    source = preprocess(log)[1]
    valid = []
    for evidence in result.get("evidence", []):
        excerpt = evidence.get("excerpt")
        line = evidence.get("line")
        if not isinstance(excerpt, str) or not excerpt:
            continue
        matches = [index for index, source_line in enumerate(source, start=1) if excerpt in source_line]
        if isinstance(line, int) and line in matches:
            valid.append(evidence)
        elif len(matches) == 1:
            valid.append({**evidence, "line": matches[0]})
    result["evidence"] = valid
    return result
