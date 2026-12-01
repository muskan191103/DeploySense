import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db.session import Base, engine, SessionLocal
from app.models import Repository, WorkflowRun, Analysis
from app.services.analysis import classify
from datetime import datetime, timedelta, timezone

db = SessionLocal()
try:
    if db.query(WorkflowRun).filter(WorkflowRun.is_synthetic.is_(True)).first():
        print("Sample records already exist; leaving them unchanged.")
        raise SystemExit(0)
    samples = [
        ("Dependency issue", "npm ERR! ERESOLVE unable to resolve dependency tree\nCould not resolve dependency: react@19 conflicts with peer react@18", "frontend build"),
        ("Test failure", "pytest tests/test_api.py\nFAILED tests/test_api.py::test_status\nAssertionError: Expected 200 but got 500", "pytest"),
        ("Compilation or build error", "tsc --noEmit\nsrc/App.tsx(18,4): error TS2304: Cannot find name 'ChartPanel'.", "TypeScript build"),
        ("Configuration problem", "Deploying production\nError: environment variable DATABASE_URL is missing", "deploy"),
        ("Infrastructure or network error", "Downloading artifacts\nConnection error: ECONNRESET from packages.example.invalid", "integration"),
        ("Test failure", "pytest tests/test_api.py\nFAILED tests/test_api.py::test_status\nAssertionError: Expected 200 but got 500", "pytest"),
    ]
    repos = {}
    for name in ["acme/payments-api", "acme/storefront", "acme/platform"]:
        repo = Repository(full_name=name, is_synthetic=True); db.add(repo); db.flush(); repos[name] = repo
    for idx in range(12):
        failed = idx not in (0, 4, 8, 11)
        sample = samples[(idx - 1) % len(samples)] if failed else None
        repo = list(repos.values())[idx % 3]
        run = WorkflowRun(repository_id=repo.id, github_id=f"sample-{idx+1}", workflow_name=sample[2] if sample else "CI", branch="main" if idx % 2 else "feature/checkout", commit_sha=f"samplesha{idx:04d}", status="completed", conclusion="failure" if failed else "success", started_at=datetime.now(timezone.utc)-timedelta(hours=idx*9), duration_seconds=45+idx*17, html_url=f"https://github.com/{repo.full_name}/actions/runs/{9000+idx}", log_text=sample[1] if sample else "All checks passed.\nBuild completed successfully.", is_synthetic=True)
        db.add(run); db.flush()
        if failed:
            result=classify(run.log_text); payload={k:v for k,v in result.items() if k != "cleaned_log"}; payload["is_live_ai"]=False; payload["analysis_source"]="synthetic sample fixture"
            db.add(Analysis(run_id=run.id, category=sample[0], confidence=result["confidence"], summary=result["summary"], payload=payload))
    db.commit(); print("Added 3 synthetic sample repositories, 12 workflow runs, analyses, and illustrative labeled evaluation examples.")
finally:
    db.close()
