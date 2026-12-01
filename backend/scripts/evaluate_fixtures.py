"""Run the deterministic classifier against labeled synthetic sample records."""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select
from app.db.session import SessionLocal
from app.models import Evaluation, WorkflowRun
from app.services.analysis import classify
from app.evaluation.metrics import calculate

EXPECTED = {
    "sample-2": "Dependency issue",
    "sample-3": "Test failure",
    "sample-4": "Compilation or build error",
    "sample-6": "Infrastructure or network error",
    "sample-7": "Test failure",
    "sample-8": "Dependency issue",
    "sample-10": "Compilation or build error",
    "sample-11": "Configuration problem",
}

db = SessionLocal()
try:
    report = []
    for github_id, expected in EXPECTED.items():
        run = db.scalar(select(WorkflowRun).where(WorkflowRun.github_id == github_id, WorkflowRun.is_synthetic.is_(True)))
        if run is None:
            continue
        predicted = classify(run.log_text)["category"]
        row = db.scalar(select(Evaluation).where(Evaluation.run_id == run.id, Evaluation.synthetic.is_(True)))
        if row is None:
            row = Evaluation(run_id=run.id, synthetic=True)
            db.add(row)
        row.expected_category = expected
        row.predicted_category = predicted
        row.manual_seconds = None
        row.assisted_seconds = None
        report.append({"expected_category": expected, "predicted_category": predicted})
    # Remove a synthetic score tied to a successful run if an earlier evaluator invocation added one.
    successful_sample = db.scalar(select(WorkflowRun).where(WorkflowRun.github_id == "sample-12", WorkflowRun.is_synthetic.is_(True), WorkflowRun.conclusion == "success"))
    if successful_sample:
        stale = db.scalar(select(Evaluation).where(Evaluation.run_id == successful_sample.id, Evaluation.synthetic.is_(True)))
        if stale:
            db.delete(stale)
    db.commit()
    print(json.dumps({"dataset": "synthetic sample records", "stored": len(report), **calculate(report)}, indent=2))
finally:
    db.close()
