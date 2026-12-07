import hashlib, hmac, json, logging, secrets
from datetime import datetime, timezone
import httpx
from fastapi import FastAPI, Depends, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, func, text, delete
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload
from app.core.config import settings
from app.db.session import engine, get_db
from app.models import GitHubAccount, Repository, WorkflowRun, Analysis, Evaluation
from app.services.analysis import classify, validate_evidence, preprocess
from app.services.llm import analyze_with_gemini
from app.services import github
from app.services.auth import (SESSION_COOKIE, STATE_COOKIE, create_state, validate_state,
    create_session, session_account_id, encrypt_token, decrypt_token)
from app.evaluation.metrics import calculate

app = FastAPI(title="DeploySense API", description="Evidence-first CI/CD failure intelligence", version="0.2.0")
logger = logging.getLogger("deploysense")
app.add_middleware(CORSMiddleware, allow_origins=[x.strip() for x in settings.cors_origins.split(",")], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

class AnalyzeRequest(BaseModel): mode: str = "deterministic"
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
class RepositorySelection(BaseModel): repository_ids: list[int] = Field(default_factory=list)

def current_account(request: Request, db: Session) -> GitHubAccount:
    account_id = session_account_id(request)
    if not account_id: raise HTTPException(401, "Connect GitHub to access your DeploySense workspace.")
    account = db.get(GitHubAccount, account_id)
    if not account: raise HTTPException(401, "Your GitHub session has expired. Connect GitHub again.")
    return account

def account_token(account: GitHubAccount) -> str:
    try: return decrypt_token(account.encrypted_access_token)
    except RuntimeError as exc: raise HTTPException(500, str(exc)) from exc

def owned_run(db: Session, account: GitHubAccount, run_id: int):
    run = db.scalar(select(WorkflowRun).join(Repository).options(joinedload(WorkflowRun.repository), joinedload(WorkflowRun.analysis)).where(WorkflowRun.id == run_id, Repository.account_id == account.id))
    if not run: raise HTTPException(404, "Workflow run not found")
    return run

def run_out(run: WorkflowRun):
    return {"id": run.id, "github_id": run.github_id, "repository": run.repository.full_name, "workflow_name": run.workflow_name,
        "branch": run.branch, "commit_sha": run.commit_sha, "status": run.status, "conclusion": run.conclusion,
        "started_at": run.started_at, "duration_seconds": run.duration_seconds, "html_url": run.html_url,
        "is_synthetic": run.is_synthetic, "analysis": run.analysis.payload if run.analysis else None}

@app.get("/api/health")
def health():
    try:
        with engine.connect() as connection: connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.exception("Database health check failed")
        return JSONResponse(status_code=503, content={"status":"degraded","database_connected":False,"synthetic_data_mode":False,"github_configured":bool(settings.github_client_id)})
    return {"status":"ok","database_connected":True,"synthetic_data_mode":False,"github_configured":bool(settings.github_client_id)}

@app.get("/api/auth/status")
def auth_status(request: Request, db: Session = Depends(get_db)):
    account_id = session_account_id(request)
    account = db.get(GitHubAccount, account_id) if account_id else None
    if not account: return {"connected":False,"account":None,"synced":False,"repository_count":0}
    count = db.scalar(select(func.count()).select_from(Repository).where(Repository.account_id == account.id)) or 0
    return {"connected":True,"account":{"login":account.login,"avatar_url":account.avatar_url},"synced":account.last_synced_at is not None,"last_synced_at":account.last_synced_at,"repository_count":count}

@app.get("/api/auth/github")
def github_authorize():
    if not settings.github_client_id or not settings.session_secret or not settings.token_encryption_key:
        raise HTTPException(503,"GitHub OAuth is not configured. Set GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET, SESSION_SECRET and TOKEN_ENCRYPTION_KEY.")
    state = create_state()
    params = httpx.QueryParams({
    "client_id": settings.github_client_id,
    "redirect_uri": settings.backend_url.rstrip("/") + "/api/auth/github/callback",
    "scope": "repo read:user",
    "state": state
    })

    url = f"https://github.com/login/oauth/authorize?{params}"
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(STATE_COOKIE,state,max_age=600,httponly=True,secure=settings.backend_url.startswith("https://"),samesite="lax",path="/")
    return response

@app.get("/api/auth/github/callback")
async def github_callback(code: str | None = None, state: str | None = None, request: Request = None, db: Session = Depends(get_db)):
    cookie_state = request.cookies.get(STATE_COOKIE) if request else None
    if not code or not state or not cookie_state or not hmac.compare_digest(state,cookie_state) or not validate_state(state):
        return RedirectResponse(settings.frontend_url.rstrip("/")+"/?auth_error=invalid_state",status_code=303)
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            token_response = await client.post("https://github.com/login/oauth/access_token",data={"client_id":settings.github_client_id,"client_secret":settings.github_client_secret,"code":code,"redirect_uri":settings.backend_url.rstrip("/")+"/api/auth/github/callback"},headers={"Accept":"application/json"})
            token_response.raise_for_status(); token_data=token_response.json()
            access_token=token_data.get("access_token")
            if not access_token: raise ValueError("GitHub did not return an access token")
            profile_response=await client.get("https://api.github.com/user",headers={"Authorization":f"Bearer {access_token}","Accept":"application/vnd.github+json","X-GitHub-Api-Version":"2022-11-28"})
            profile_response.raise_for_status(); profile=profile_response.json()
        account=db.scalar(select(GitHubAccount).where(GitHubAccount.github_id==profile["id"]))
        if account is None:
            account=GitHubAccount(github_id=profile["id"],login=profile["login"],avatar_url=profile.get("avatar_url"),encrypted_access_token=encrypt_token(access_token))
            db.add(account)
        else:
            account.login=profile["login"]; account.avatar_url=profile.get("avatar_url"); account.encrypted_access_token=encrypt_token(access_token)
        db.commit(); db.refresh(account)
        response=RedirectResponse(settings.frontend_url.rstrip("/")+"/",status_code=303)
        response.set_cookie(SESSION_COOKIE,create_session(account.id),max_age=60*60*24*14,httponly=True,secure=settings.frontend_url.startswith("https://"),samesite="lax",path="/")
        response.delete_cookie(STATE_COOKIE,path="/")
        return response
    except Exception:
        logger.exception("GitHub OAuth callback failed")
        return RedirectResponse(settings.frontend_url.rstrip("/")+"/?auth_error=github",status_code=303)

@app.post("/api/auth/disconnect")
async def disconnect(request: Request, response: Response, db: Session = Depends(get_db)):
    account_id=session_account_id(request)
    if account_id:
        account=db.get(GitHubAccount,account_id)
        if account:
            if settings.github_client_id and settings.github_client_secret:
                try:
                    async with httpx.AsyncClient(timeout=8) as client:
                        await client.request("DELETE",f"https://api.github.com/applications/{settings.github_client_id}/grant",auth=(settings.github_client_id,settings.github_client_secret),json={"access_token":decrypt_token(account.encrypted_access_token)},headers={"Accept":"application/vnd.github+json"})
                except Exception:
                    logger.warning("Could not revoke GitHub OAuth grant remotely; removing local credentials anyway.")
            db.delete(account); db.commit()
    response.delete_cookie(SESSION_COOKIE,path="/")
    return {"disconnected":True}

@app.get("/api/integrations/github")
def github_integration_status(request: Request, db: Session = Depends(get_db)):
    account_id=session_account_id(request); account=db.get(GitHubAccount,account_id) if account_id else None
    if not account: return {"status":"not_connected","token_configured":False,"account_login":None,"last_successful_sync_at":None,"message":None}
    return {"status":"connected","token_configured":True,"account_login":account.login,"last_successful_sync_at":account.last_synced_at,"message":None}

@app.get("/api/repositories")
def list_repositories(request: Request, db: Session = Depends(get_db)):
    account=current_account(request,db)
    return [{"id":r.id,"full_name":r.full_name,"is_synthetic":False} for r in db.scalars(select(Repository).where(Repository.account_id==account.id).order_by(Repository.full_name))]

@app.get("/api/repositories/available")
async def available_repositories(request: Request, db: Session = Depends(get_db)):
    account=current_account(request,db)
    try:
        remote=await github.repositories(account_token(account))
    except github.GitHubIntegrationError as exc: raise HTTPException(exc.http_status,detail={"code":exc.code,"message":exc.message})
    existing={r.full_name:r.id for r in db.scalars(select(Repository).where(Repository.account_id==account.id))}
    return [{"id":existing.get(item["full_name"]),"github_id":item["id"],"full_name":item["full_name"],"private":item.get("private",False),"description":item.get("description"),"selected":item["full_name"] in existing} for item in remote]

async def sync_one_repository(repo: Repository, token: str, db: Session):
    owner,name=repo.full_name.split("/",1)
    remote=await github.workflow_runs(owner,name,token)
    imported=0
    for item in remote.get("workflow_runs",[]):
        github_id=str(item["id"]); run=db.scalar(select(WorkflowRun).where(WorkflowRun.repository_id==repo.id,WorkflowRun.github_id==github_id))
        started=datetime.fromisoformat((item.get("run_started_at") or item["created_at"]).replace("Z","+00:00")); completed=item.get("updated_at")
        duration=max(0,int((datetime.fromisoformat(completed.replace("Z","+00:00"))-started).total_seconds())) if completed and item.get("status")=="completed" else 0
        if run is None:
            run=WorkflowRun(repository_id=repo.id,github_id=github_id,workflow_name=item.get("name") or "Workflow",branch=item.get("head_branch") or "unknown",commit_sha=item.get("head_sha"),status=item.get("status") or "unknown",conclusion=item.get("conclusion"),started_at=started,duration_seconds=duration,html_url=item.get("html_url"),is_synthetic=False); db.add(run); db.flush(); imported+=1
        else:
            run.workflow_name=item.get("name") or run.workflow_name; run.branch=item.get("head_branch") or run.branch; run.commit_sha=item.get("head_sha") or run.commit_sha; run.status=item.get("status") or run.status; run.conclusion=item.get("conclusion"); run.started_at=started; run.duration_seconds=duration; run.html_url=item.get("html_url") or run.html_url
        if run.conclusion=="failure" and not run.log_text:
            try: run.log_text=await github.run_log_text(owner,name,int(github_id),token)
            except github.GitHubIntegrationError as exc:
                if exc.code!="logs_unavailable": raise
                run.log_text=""
    return {"repository":repo.full_name,"seen":len(remote.get("workflow_runs",[])),"imported":imported}

@app.post("/api/repositories/sync")
async def sync_repositories(selection: RepositorySelection, request: Request, db: Session = Depends(get_db)):
    account=current_account(request,db); token=account_token(account)
    try:
        available=await github.repositories(token)
    except github.GitHubIntegrationError as exc:
        raise HTTPException(exc.http_status,detail={"code":exc.code,"message":exc.message}) from exc
    allowed={int(item["id"]):item for item in available}
    if any(repo_id not in allowed for repo_id in selection.repository_ids): raise HTTPException(400,"One or more selected repositories are not accessible to this GitHub account.")
    selected_names={allowed[rid]["full_name"] for rid in selection.repository_ids}
    # Only this account's records are changed. Unselected repositories are detached from this workspace.
    for old in db.scalars(select(Repository).where(Repository.account_id==account.id)).all():
        if old.full_name not in selected_names: db.delete(old)
    db.flush(); synced=[]
    for rid in selection.repository_ids:
        item=allowed[rid]; repo=db.scalar(select(Repository).where(Repository.account_id==account.id,Repository.full_name==item["full_name"]))
        if repo is None: repo=Repository(account_id=account.id,full_name=item["full_name"],is_synthetic=False); db.add(repo); db.flush()
        try:
            synced.append(await sync_one_repository(repo,token,db))
        except github.GitHubIntegrationError as exc:
            raise HTTPException(exc.http_status,detail={"code":exc.code,"message":exc.message}) from exc
    account.last_synced_at=datetime.now(timezone.utc); db.commit()
    return {"synced":len(synced),"repositories":synced,"last_synced_at":account.last_synced_at}

@app.post("/api/repositories/{repository_id}/sync")
async def sync_repository_runs(repository_id: int, request: Request, db: Session = Depends(get_db)):
    account=current_account(request,db); repo=db.scalar(select(Repository).where(Repository.id==repository_id,Repository.account_id==account.id))
    if not repo: raise HTTPException(404,"Repository not found")
    try: result=await sync_one_repository(repo,account_token(account),db); account.last_synced_at=datetime.now(timezone.utc); db.commit(); return result
    except github.GitHubIntegrationError as exc: raise HTTPException(exc.http_status,detail={"code":exc.code,"message":exc.message})

@app.get("/api/runs")
def list_runs(request: Request,q: str|None=None,repository: str|None=None,category: str|None=None,conclusion: str|None=None,page: int=Query(1,ge=1),page_size: int=Query(20,ge=1,le=100),db: Session=Depends(get_db)):
    account=current_account(request,db); stmt=select(WorkflowRun).join(Repository).options(joinedload(WorkflowRun.repository),joinedload(WorkflowRun.analysis)).where(Repository.account_id==account.id)
    if repository: stmt=stmt.where(Repository.full_name==repository)
    if conclusion: stmt=stmt.where(WorkflowRun.conclusion==conclusion)
    if q: stmt=stmt.where((WorkflowRun.workflow_name.ilike(f"%{q}%"))|(Repository.full_name.ilike(f"%{q}%"))|WorkflowRun.branch.ilike(f"%{q}%"))
    if category: stmt=stmt.join(Analysis).where(Analysis.category==category)
    total=db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    runs=db.scalars(stmt.order_by(WorkflowRun.started_at.desc()).offset((page-1)*page_size).limit(page_size)).unique().all()
    return {"items":[run_out(r) for r in runs],"total":total,"page":page,"page_size":page_size}

@app.get("/api/runs/{run_id}")
def get_run(run_id:int,request:Request,db:Session=Depends(get_db)):
    run=owned_run(db,current_account(request,db),run_id); result=run_out(run); result["log_text"]=run.log_text; return result

@app.post("/api/runs/{run_id}/analyze")

async def analyze_run(
    run_id: int,
    payload: AnalyzeRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    run = owned_run(
        db,
        current_account(request, db),
        run_id,
    )

    if run.conclusion != "failure":
        raise HTTPException(
            400,
            "Only failed workflow runs can be analyzed.",
        )

    mode = payload.mode.lower()

    if mode not in {"deterministic", "gemini"}:
        raise HTTPException(
            422,
            "Analysis mode must be 'deterministic' or 'gemini'.",
        )

    if mode == "deterministic":
        result = {
            k: v
            for k, v in classify(run.log_text).items()
            if k != "cleaned_log"
        }

        result["is_live_ai"] = False
        result["analysis_source"] = "deterministic rules"

    else:
        if not run.log_text.strip():
            raise HTTPException(
                400,
                "No workflow logs are available for Gemini analysis.",
            )

        if not settings.gemini_api_key:
            raise HTTPException(
                503,
                "Gemini is temporarily unavailable or not configured. "
                "Deterministic analysis is still available.",
            )

        context = {
            "workflow": run.workflow_name,
            "repository": run.repository.full_name,
            "preprocessed_log": preprocess(run.log_text)[0],
        }

        try:
            result = await analyze_with_gemini(context)

        except Exception as exc:
            logger.exception(
                "Gemini analysis failed for run %s",
                run.id,
            )

            raise HTTPException(
                502,
                "Gemini analysis is temporarily unavailable. "
                "Retry later or use deterministic analysis.",
            ) from exc

        result["evidence"] = validate_evidence(
            result,
            run.log_text,
        )["evidence"]

        result["is_live_ai"] = True
        result["analysis_source"] = "Gemini AI"

    row = db.scalar(
        select(Analysis).where(
            Analysis.run_id == run.id
        )
    )

    if row is None:
        db.add(
            Analysis(
                run_id=run.id,
                category=result["category"],
                confidence=result["confidence"],
                summary=result["summary"],
                payload=result,
            )
        )
    else:
        row.category = result["category"]
        row.confidence = result["confidence"]
        row.summary = result["summary"]
        row.payload = result

    db.commit()

    return result


@app.get("/api/runs/{run_id}/analysis")
def get_analysis(run_id:int,request:Request,db:Session=Depends(get_db)):
    run=owned_run(db,current_account(request,db),run_id); row=db.scalar(select(Analysis).where(Analysis.run_id==run.id))
    if not row: raise HTTPException(404,"Analysis not available")
    return row.payload

@app.get("/api/runs/{run_id}/similar")
def similar(run_id:int,request:Request,db:Session=Depends(get_db)):
    account=current_account(request,db); current=owned_run(db,account,run_id); category=current.analysis.category if current.analysis else classify(current.log_text)["category"]
    rows=db.scalars(select(WorkflowRun).join(Repository).outerjoin(Analysis).options(joinedload(WorkflowRun.repository),joinedload(WorkflowRun.analysis)).where(Repository.account_id==account.id,WorkflowRun.id!=run_id,Analysis.category==category).order_by(WorkflowRun.started_at.desc()).limit(10)).unique().all()
    return [run_out(r) for r in rows]

@app.get("/api/analytics/overview")
def overview(request:Request,repository:str|None=None,db:Session=Depends(get_db)):
    account=current_account(request,db); stmt=select(WorkflowRun).join(Repository).options(joinedload(WorkflowRun.repository),joinedload(WorkflowRun.analysis)).where(Repository.account_id==account.id)
    if repository: stmt=stmt.where(Repository.full_name==repository)
    runs=db.scalars(stmt.order_by(WorkflowRun.started_at.desc())).unique().all(); total=len(runs); failed=sum(r.conclusion=="failure" for r in runs); categories={}
    for r in runs:
        if r.conclusion=="failure":
            key=r.analysis.category if r.analysis else "Unknown or unclassified failure"; categories[key]=categories.get(key,0)+1
    return {"total_runs":total,"successful_runs":sum(r.conclusion=="success" for r in runs),"failed_runs":failed,"failure_rate":failed/total if total else 0,"categories":categories,"recurring_patterns":[{"category":k,"count":v} for k,v in sorted(categories.items(),key=lambda x:-x[1])],"recent_runs":[run_out(r) for r in runs[:8]],"sample_size":total,"range":"all stored runs"}

@app.get("/api/analytics/failures")
def failures(request:Request,db:Session=Depends(get_db)):
    account=current_account(request,db); rows=db.scalars(select(WorkflowRun).join(Repository).outerjoin(Analysis).options(joinedload(WorkflowRun.repository),joinedload(WorkflowRun.analysis)).where(Repository.account_id==account.id,WorkflowRun.conclusion=="failure").order_by(WorkflowRun.started_at)).unique().all(); counts={}
    for r in rows:
        date=r.started_at.date().isoformat(); key=r.analysis.category if r.analysis else "Unknown"; counts.setdefault(date,{})[key]=counts.setdefault(date,{}).get(key,0)+1
    return {"sample_size":len(rows),"by_day":[{"date":d,**c} for d,c in counts.items()],"by_category":{k:sum(c.get(k,0) for c in counts.values()) for k in {k for c in counts.values() for k in c}}}

@app.get("/api/evaluations")
def evaluations(request:Request,db:Session=Depends(get_db)):
    account=current_account(request,db); rows=db.scalars(select(Evaluation).join(WorkflowRun).join(Repository).where(Repository.account_id==account.id).order_by(Evaluation.created_at)).all()
    values=[{"expected_category":r.expected_category,"predicted_category":r.predicted_category,"manual_seconds":r.manual_seconds,"assisted_seconds":r.assisted_seconds} for r in rows if not r.synthetic]; result=calculate(values)
    for field in ("summary_score","evidence_score","clarity_score","usefulness_score","correctness_score"):
        observed=[getattr(r,field) for r in rows if not r.synthetic and getattr(r,field) is not None]; result[field.replace("_score","_mean") if field.endswith("_score") else field+"_mean"]=sum(observed)/len(observed) if observed else None
    result["evaluation_samples"]=len(rows); result["synthetic_fixture_count"]=0; return result

@app.post("/api/evaluations",status_code=201)
def create_evaluation(payload:EvaluationIn,request:Request,db:Session=Depends(get_db)):
    run=owned_run(db,current_account(request,db),payload.run_id); row=Evaluation(**payload.model_dump(),synthetic=False); db.add(row); db.commit(); db.refresh(row); return {"id":row.id,"created":True}

@app.post("/api/webhooks/github")
async def github_webhook(request:Request,db:Session=Depends(get_db)):
    body=await request.body(); signature=request.headers.get("X-Hub-Signature-256","")
    if not settings.github_webhook_secret: raise HTTPException(503,"Webhooks are not configured")
    expected="sha256="+hmac.new(settings.github_webhook_secret.encode(),body,hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature,expected): raise HTTPException(401,"Invalid signature")
    event=request.headers.get("X-GitHub-Event"); data=json.loads(body or b"{}")
    if event!="workflow_run" or data.get("action")!="completed": return {"accepted":True,"processed":False}
    wr=data.get("workflow_run",{}); repo_name=data.get("repository",{}).get("full_name")
    if not repo_name or wr.get("id") is None: return {"accepted":True,"processed":False}
    # Webhook-created rows remain unassigned and therefore are never exposed in a user's private workspace.
    repo=db.scalar(select(Repository).where(Repository.full_name==repo_name,Repository.account_id.is_(None)))
    if not repo: repo=Repository(full_name=repo_name,is_synthetic=False); db.add(repo); db.flush()
    existing=db.scalar(select(WorkflowRun).where(WorkflowRun.repository_id==repo.id,WorkflowRun.github_id==str(wr["id"])))
    started=datetime.fromisoformat((wr.get("run_started_at") or wr.get("created_at") or datetime.now(timezone.utc).isoformat()).replace("Z","+00:00"))
    updated=wr.get("updated_at"); duration=max(0,int((datetime.fromisoformat(updated.replace("Z","+00:00"))-started).total_seconds())) if updated else 0
    if existing is None:
        db.add(WorkflowRun(repository_id=repo.id,github_id=str(wr["id"]),workflow_name=wr.get("name","Workflow"),branch=wr.get("head_branch","main"),commit_sha=wr.get("head_sha"),status=wr.get("status","completed"),conclusion=wr.get("conclusion"),html_url=wr.get("html_url"),started_at=started,duration_seconds=duration,is_synthetic=False))
    else:
        existing.workflow_name=wr.get("name") or existing.workflow_name; existing.branch=wr.get("head_branch") or existing.branch; existing.commit_sha=wr.get("head_sha") or existing.commit_sha; existing.status=wr.get("status") or existing.status; existing.conclusion=wr.get("conclusion"); existing.html_url=wr.get("html_url") or existing.html_url; existing.started_at=started; existing.duration_seconds=duration
    db.commit(); return {"accepted":True,"processed":True}
