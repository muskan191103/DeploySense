import hashlib, hmac, json
import logging
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Depends, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, func, text, delete
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload
from app.core.config import settings
from app.db.session import Base, engine, get_db
from app.models import Repository, WorkflowRun, Analysis, Evaluation
from app.services.analysis import classify, validate_evidence, preprocess
from app.services.llm import analyze_with_gemini
from app.services import github
from app.evaluation.metrics import calculate

app = FastAPI(title="DeploySense API", description="Evidence-first CI/CD failure intelligence", version="0.1.0")
logger = logging.getLogger("deploysense")
app.add_middleware(CORSMiddleware, allow_origins=[x.strip() for x in settings.cors_origins.split(",")], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


class AnalyzeRequest(BaseModel):
    mode: str = "deterministic"


class EvaluationIn(BaseModel):
    run_id: int
    expected_category: str
    predicted_category: str
    summary_score: int | None = Field(None, ge=1, le=5)
    evidence_score: int | None = Field(None, ge=1, le=5)
    clarity_score: int | None = Field(None, ge=1, le=5)
    usefulness_score: int | None = Field(None, ge=1, le=5)
    correctness_score: int | None = Field(None, ge=1, le=5)
    manual_seconds: int | None = Field(None, ge=0)
    assisted_seconds: int | None = Field(None, ge=0)


def run_out(run: WorkflowRun):
    return {"id": run.id, "github_id": run.github_id, "repository": run.repository.full_name, "workflow_name": run.workflow_name,
            "branch": run.branch, "commit_sha": run.commit_sha, "status": run.status, "conclusion": run.conclusion,
            "started_at": run.started_at, "duration_seconds": run.duration_seconds, "html_url": run.html_url,
            "is_synthetic": run.is_synthetic, "analysis": run.analysis.payload if run.analysis else None}


@app.get("/api/health")
def health():
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.exception("Database health check failed")
        return JSONResponse(status_code=503, content={
            "status": "degraded", "database_connected": False,
            "synthetic_data_mode": settings.synthetic_data_mode, "github_configured": bool(settings.github_token),
        })
    return {
        "status": "ok", "database_connected": True, "synthetic_data_mode": settings.synthetic_data_mode,
        "github_configured": bool(settings.github_token),
    }


@app.get("/api/integrations/github")
async def github_integration_status():
    return await github.integration_status()


@app.get("/api/repositories")
def list_repositories(db: Session = Depends(get_db)):
    return [{"id": r.id, "full_name": r.full_name, "is_synthetic": r.is_synthetic} for r in db.scalars(select(Repository).order_by(Repository.full_name))]


@app.post("/api/repositories/sync")
async def sync_repositories(db: Session = Depends(get_db)):
    try:
        remote = await github.repositories()
    except github.GitHubIntegrationError as exc:
        raise HTTPException(exc.http_status, detail={"code": exc.code, "message": exc.message})
    except Exception as exc:
        logger.exception("GitHub repository synchronization failed")
        raise HTTPException(status_code=502, detail="GitHub repository synchronization failed") from exc

    # Remove sample workflow data only after GitHub has returned successfully.
    synthetic_run_ids = list(db.scalars(
        select(WorkflowRun.id).where(WorkflowRun.is_synthetic.is_(True))
    ))
    if synthetic_run_ids:
        db.execute(delete(Evaluation).where(Evaluation.run_id.in_(synthetic_run_ids)))
        db.execute(delete(Analysis).where(Analysis.run_id.in_(synthetic_run_ids)))
        db.execute(delete(WorkflowRun).where(WorkflowRun.id.in_(synthetic_run_ids)))

    remote_names = {item["full_name"] for item in remote}
    synthetic_repos = db.scalars(
        select(Repository).where(Repository.is_synthetic.is_(True))
    ).all()
    for sample_repo in synthetic_repos:
        if sample_repo.full_name in remote_names:
            sample_repo.is_synthetic = False
        else:
            db.delete(sample_repo)

    created = 0
    for item in remote:
        obj = db.scalar(select(Repository).where(Repository.full_name == item["full_name"]))
        if obj is None:
            db.add(Repository(full_name=item["full_name"], is_synthetic=False))
            created += 1
        else:
            obj.is_synthetic = False
    db.commit()
    github.mark_sync_succeeded()
    return {"synced": len(remote), "created": created, "sample_data_removed": len(synthetic_run_ids)}


@app.post("/api/repositories/{repository_id}/sync")
async def sync_repository_runs(repository_id: int, db: Session = Depends(get_db)):
    repo = db.get(Repository, repository_id)
    if not repo: raise HTTPException(404, "Repository not found")
    owner, name = repo.full_name.split("/", 1)
    try:
        remote = await github.workflow_runs(owner, name)
    except github.GitHubIntegrationError as exc:
        raise HTTPException(exc.http_status, detail={"code": exc.code, "message": exc.message})
    except Exception as exc:
        logger.exception("GitHub workflow synchronization failed for %s", repo.full_name)
        raise HTTPException(status_code=502, detail="GitHub workflow synchronization failed") from exc
    imported = 0
    for item in remote.get("workflow_runs", []):
        github_id = str(item["id"])
        run = db.scalar(select(WorkflowRun).where(WorkflowRun.repository_id == repo.id, WorkflowRun.github_id == github_id))
        started_at = datetime.fromisoformat((item.get("run_started_at") or item["created_at"]).replace("Z", "+00:00"))
        completed_at = item.get("updated_at")
        duration_seconds = 0
        if completed_at and item.get("status") == "completed":
            duration_seconds = max(
                0,
                int((datetime.fromisoformat(completed_at.replace("Z", "+00:00")) - started_at).total_seconds()),
            )
        if run is None:
            run = WorkflowRun(repository_id=repo.id, github_id=github_id, workflow_name=item.get("name") or "Workflow", branch=item.get("head_branch") or "unknown", commit_sha=item.get("head_sha"), status=item.get("status") or "unknown", conclusion=item.get("conclusion"), started_at=started_at, duration_seconds=duration_seconds, html_url=item.get("html_url"), is_synthetic=False)
            db.add(run); db.flush(); imported += 1
        else:
            run.workflow_name = item.get("name") or run.workflow_name
            run.branch = item.get("head_branch") or run.branch
            run.commit_sha = item.get("head_sha") or run.commit_sha
            run.status = item.get("status") or run.status
            run.conclusion = item.get("conclusion")
            run.started_at = started_at
            run.duration_seconds = duration_seconds
            run.html_url = item.get("html_url") or run.html_url
        if run.conclusion == "failure" and not run.log_text:
            try:
                run.log_text = await github.run_log_text(owner, name, int(github_id))
            except github.GitHubIntegrationError as exc:
                if exc.code != "logs_unavailable":
                    raise HTTPException(exc.http_status, detail={"code": exc.code, "message": exc.message}) from exc
                logger.info("Logs unavailable for GitHub run %s/%s#%s", owner, name, github_id)
                run.log_text = ""
    db.commit()
    github.mark_sync_succeeded()
    return {"repository": repo.full_name, "seen": len(remote.get("workflow_runs", [])), "imported": imported}


@app.get("/api/runs")
def list_runs(q: str | None = None, repository: str | None = None, category: str | None = None,
              conclusion: str | None = None, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)):
    stmt = select(WorkflowRun).join(Repository).options(joinedload(WorkflowRun.repository), joinedload(WorkflowRun.analysis))
    if repository: stmt = stmt.where(Repository.full_name == repository)
    if conclusion: stmt = stmt.where(WorkflowRun.conclusion == conclusion)
    if q: stmt = stmt.where((WorkflowRun.workflow_name.ilike(f"%{q}%")) | (Repository.full_name.ilike(f"%{q}%")) | WorkflowRun.branch.ilike(f"%{q}%"))
    if category: stmt = stmt.join(Analysis).where(Analysis.category == category)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    runs = db.scalars(stmt.order_by(WorkflowRun.started_at.desc()).offset((page-1)*page_size).limit(page_size)).unique().all()
    return {"items": [run_out(r) for r in runs], "total": total, "page": page, "page_size": page_size}


@app.get("/api/runs/{run_id}")
def get_run(run_id: int, db: Session = Depends(get_db)):
    run = db.scalar(select(WorkflowRun).options(joinedload(WorkflowRun.repository), joinedload(WorkflowRun.analysis)).where(WorkflowRun.id == run_id))
    if not run: raise HTTPException(404, "Run not found")
    result = run_out(run); result["log_text"] = run.log_text
    return result


@app.post("/api/runs/{run_id}/analyze")
async def analyze_run(run_id: int, payload: AnalyzeRequest, db: Session = Depends(get_db)):
    run = db.scalar(select(WorkflowRun).options(joinedload(WorkflowRun.repository)).where(WorkflowRun.id == run_id))
    if not run:
        raise HTTPException(404, "Run not found")
    if run.conclusion != "failure":
        raise HTTPException(400, "Only failed workflow runs can be analyzed.")

    mode = payload.mode.lower()
    if mode not in {"deterministic", "gemini"}:
        raise HTTPException(422, "Analysis mode must be 'deterministic' or 'gemini'.")

    if mode == "deterministic":
        deterministic = classify(run.log_text)
        result = {k: v for k, v in deterministic.items() if k != "cleaned_log"}
        result["is_live_ai"] = False
        result["analysis_source"] = "deterministic rules"
    else:
        if not run.log_text.strip():
            raise HTTPException(400, "No workflow logs are available for Gemini analysis.")
        if not settings.gemini_api_key:
            raise HTTPException(503, "Gemini is not configured. Add GEMINI_API_KEY to the backend environment.")
        try:
            result = await analyze_with_gemini({
                "workflow": run.workflow_name,
                "repository": run.repository.full_name,
                "preprocessed_log": preprocess(run.log_text)[0],
            })
        except Exception as exc:
            logger.exception("Gemini analysis failed for run %s", run.id)
            raise HTTPException(502, "Gemini analysis failed. Check the API key, model name, and service availability.") from exc
        result["evidence"] = validate_evidence(result, run.log_text)["evidence"]
        result["is_live_ai"] = True
        result["analysis_source"] = "Gemini AI"

    row = db.scalar(select(Analysis).where(Analysis.run_id == run.id))
    if row is None:
        row = Analysis(run_id=run.id, category=result["category"], confidence=result["confidence"], summary=result["summary"], payload=result)
        db.add(row)
    else:
        row.category = result["category"]
        row.confidence = result["confidence"]
        row.summary = result["summary"]
        row.payload = result
    db.commit()
    return result


@app.get("/api/runs/{run_id}/analysis")
def get_analysis(run_id: int, db: Session = Depends(get_db)):
    row = db.scalar(select(Analysis).where(Analysis.run_id == run_id))
    if not row: raise HTTPException(404, "Analysis not available")
    return row.payload


@app.get("/api/runs/{run_id}/similar")
def similar(run_id: int, db: Session = Depends(get_db)):
    current = db.scalar(select(WorkflowRun).options(joinedload(WorkflowRun.analysis), joinedload(WorkflowRun.repository)).where(WorkflowRun.id == run_id))
    if not current: raise HTTPException(404, "Run not found")
    category = current.analysis.category if current.analysis else classify(current.log_text)["category"]
    rows = db.scalars(select(WorkflowRun).join(Repository).outerjoin(Analysis).options(joinedload(WorkflowRun.repository), joinedload(WorkflowRun.analysis)).where(WorkflowRun.id != run_id, Analysis.category == category).order_by(WorkflowRun.started_at.desc()).limit(10)).unique().all()
    return [run_out(r) for r in rows]


@app.get("/api/analytics/overview")
def overview(repository: str | None = None, db: Session = Depends(get_db)):
    stmt = select(WorkflowRun).join(Repository).options(joinedload(WorkflowRun.repository), joinedload(WorkflowRun.analysis))
    if repository: stmt = stmt.where(Repository.full_name == repository)
    runs = db.scalars(stmt.order_by(WorkflowRun.started_at.desc())).unique().all()
    total = len(runs); failed = sum(r.conclusion == "failure" for r in runs)
    categories = {}
    for r in runs:
        if r.conclusion == "failure":
            key = r.analysis.category if r.analysis else "Unknown or unclassified failure"
            categories[key] = categories.get(key, 0) + 1
    recent = [run_out(r) for r in runs[:8]]
    patterns = [{"category": k, "count": v} for k, v in sorted(categories.items(), key=lambda x: -x[1])]
    return {"total_runs": total, "successful_runs": sum(r.conclusion == "success" for r in runs), "failed_runs": failed,
            "failure_rate": failed / total if total else 0, "categories": categories, "recurring_patterns": patterns, "recent_runs": recent,
            "sample_size": total, "range": "all stored runs"}


@app.get("/api/analytics/failures")
def failures(db: Session = Depends(get_db)):
    rows = db.scalars(select(WorkflowRun).join(Repository).outerjoin(Analysis).options(joinedload(WorkflowRun.repository), joinedload(WorkflowRun.analysis)).where(WorkflowRun.conclusion == "failure").order_by(WorkflowRun.started_at)).unique().all()
    counts = {}
    for r in rows:
        date = r.started_at.date().isoformat()
        key = r.analysis.category if r.analysis else "Unknown"
        counts.setdefault(date, {})[key] = counts.setdefault(date, {}).get(key, 0) + 1
    return {"sample_size": len(rows), "by_day": [{"date": d, **c} for d, c in counts.items()], "by_category": {k: sum(c.get(k, 0) for c in counts.values()) for k in {k for c in counts.values() for k in c}}}


@app.get("/api/evaluations")
def evaluations(db: Session = Depends(get_db)):
    rows = db.scalars(select(Evaluation).order_by(Evaluation.created_at)).all()
    values = [{"expected_category": r.expected_category, "predicted_category": r.predicted_category, "manual_seconds": r.manual_seconds, "assisted_seconds": r.assisted_seconds} for r in rows if not r.synthetic]
    result = calculate(values)
    for field in ("summary_score", "evidence_score"):
        observed = [getattr(r, field) for r in rows if not r.synthetic and getattr(r, field) is not None]
        result[field + "_mean"] = sum(observed) / len(observed) if observed else None
    for field in ("clarity_score", "usefulness_score", "correctness_score"):
        observed = [getattr(r, field) for r in rows if not r.synthetic and getattr(r, field) is not None]
        result[field.replace("_score", "_mean")] = sum(observed) / len(observed) if observed else None
    result["evaluation_samples"] = len(rows)
    result["synthetic_fixture_count"] = sum(r.synthetic for r in rows)
    return result


@app.post("/api/evaluations", status_code=201)
def create_evaluation(payload: EvaluationIn, db: Session = Depends(get_db)):
    if not db.get(WorkflowRun, payload.run_id): raise HTTPException(404, "Run not found")
    row = Evaluation(**payload.model_dump(), synthetic=False); db.add(row); db.commit(); db.refresh(row)
    return {"id": row.id, "created": True}


@app.post("/api/webhooks/github")
async def github_webhook(request: Request, db: Session = Depends(get_db)):
    body = await request.body(); signature = request.headers.get("X-Hub-Signature-256", "")
    if not settings.github_webhook_secret: raise HTTPException(503, "Webhooks are not configured")
    expected = "sha256=" + hmac.new(settings.github_webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected): raise HTTPException(401, "Invalid signature")
    event = request.headers.get("X-GitHub-Event")
    data = json.loads(body or b"{}")
    if event != "workflow_run" or data.get("action") != "completed": return {"accepted": True, "processed": False}
    wr = data.get("workflow_run", {}); repo_name = data.get("repository", {}).get("full_name")
    if not repo_name or wr.get("id") is None: return {"accepted": True, "processed": False}
    repo = db.scalar(select(Repository).where(Repository.full_name == repo_name))
    if not repo: repo = Repository(full_name=repo_name, is_synthetic=False); db.add(repo); db.flush()
    existing = db.scalar(select(WorkflowRun).where(WorkflowRun.repository_id == repo.id, WorkflowRun.github_id == str(wr.get("id"))))
    started_at = datetime.fromisoformat((wr.get("run_started_at") or wr.get("created_at") or datetime.now(timezone.utc).isoformat()).replace("Z", "+00:00"))
    completed_at = wr.get("updated_at")
    duration_seconds = 0
    if completed_at:
        duration_seconds = max(
            0,
            int((datetime.fromisoformat(completed_at.replace("Z", "+00:00")) - started_at).total_seconds()),
        )
    if not existing:
        db.add(WorkflowRun(repository_id=repo.id, github_id=str(wr["id"]), workflow_name=wr.get("name", "Workflow"), branch=wr.get("head_branch", "main"), commit_sha=wr.get("head_sha"), status=wr.get("status", "completed"), conclusion=wr.get("conclusion"), html_url=wr.get("html_url"), started_at=started_at, duration_seconds=duration_seconds, is_synthetic=False))
    else:
        existing.workflow_name = wr.get("name") or existing.workflow_name
        existing.branch = wr.get("head_branch") or existing.branch
        existing.commit_sha = wr.get("head_sha") or existing.commit_sha
        existing.status = wr.get("status") or existing.status
        existing.conclusion = wr.get("conclusion")
        existing.html_url = wr.get("html_url") or existing.html_url
        existing.started_at = started_at
        existing.duration_seconds = duration_seconds
    db.commit()
    return {"accepted": True, "processed": True}
