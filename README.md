# DeploySense

AI-powered CI/CD failure intelligence. The prototype presents explanations as evidence-backed hypotheses and never edits source code or changes deployments.

## Implemented MVP

- FastAPI REST API with SQLAlchemy persistence, filtering, pagination, analytics, analysis, historical matches, evaluation submissions, and signed GitHub workflow completion webhook handling.
- Deterministic ANSI cleanup, normalization, adjacent duplicate removal, secret redaction, bounded log input, failure classification, and line-referenced evidence.
- Optional OpenAI analysis through a validated Pydantic response model. If no key is configured, the application uses deterministic rules and clearly labels the analysis source.
- GitHub REST helpers for accessible repositories and workflow runs/jobs, including all paginated results; sync imports run metadata and failed-run logs when GitHub still retains them.
- Responsive React dashboard: overview, runs/history, analysis with log context and historical matches, trends, and evaluation state.
- Optional synthetic sample data (3 repositories and 12 runs) with illustrative analysis and labeled fixtures. Synthetic examples are excluded from measured evaluation metrics.

## Architecture

```text
GitHub Actions ── REST/webhook ──> FastAPI routes
                                      ├─ GitHub client
                                      ├─ preprocessing / classification
                                      ├─ optional OpenAI analysis + evidence validation
                                      ├─ historical matching / evaluation metrics
                                      └─ SQLAlchemy ──> PostgreSQL (SQLite local default)
                                                          │ REST JSON
                                                          v
                                                React + TypeScript dashboard
```

Business logic lives in backend services; the browser only uses the API. SQLite is the frictionless local default. Set `DATABASE_URL` to PostgreSQL for the production-like database. The schema uses portable JSON columns (JSONB on PostgreSQL).

## Run locally

Prerequisites: Python 3.12+, Node.js 20+, and optionally Docker Desktop with Compose. Windows PowerShell, macOS, and Linux use the same commands; activate the Python virtual environment with the platform-specific command shown below.

```powershell
Copy-Item .env.example .env
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt
alembic -c backend/alembic.ini upgrade head
python backend/scripts/seed_sample_data.py
uvicorn app.main:app --reload --app-dir backend
```

macOS/Linux activation: `source .venv/bin/activate`. In a second terminal:

```sh
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. API docs are at http://localhost:8000/docs. The SQLite database is `backend/deploysense.db` when run from the repository root. To use PostgreSQL, run `docker compose up -d db`, set `DATABASE_URL=postgresql+psycopg://deploysense:deploysense@localhost:5432/deploysense`, and install `psycopg[binary]` (`pip install 'psycopg[binary]'`). The sample data command is idempotent and only adds records; it does not delete data.

## Configuration

Copy `.env.example` to `.env` and set:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | SQLAlchemy URL; SQLite default or PostgreSQL |
| `SYNTHETIC_DATA_MODE` | Enables the optional synthetic sample dataset (default true) |
| `GITHUB_TOKEN` | Optional GitHub fine-grained token for repository metadata. Grant read-only `Metadata` and `Actions` access only to selected repositories. |
| `OPENAI_API_KEY` | Optional key for live analysis. Redacted, bounded log context is sent to the provider. |
| `OPENAI_MODEL` | Required model identifier when enabling live OpenAI analysis; no model is assumed |
| `GITHUB_WEBHOOK_SECRET` | Optional HMAC-SHA256 secret to enable webhook validation |
| `CORS_ORIGINS` | Comma-separated allowed frontend origins |
| `VITE_API_URL` | Frontend API base URL (defaults to `http://127.0.0.1:8000`; no secrets belong in `VITE_` variables) |
| `MAX_LOG_CHARS` | Maximum normalized log characters processed |

The backend reads `GITHUB_TOKEN` from the process environment, the repository root `.env`, or `backend/.env` (environment variables take precedence). Copy `.env.example` to `.env`, set the token locally, and restart the backend. The token stays on the backend and is never returned by the API.

GitHub helpers use official REST endpoints and handle timeouts/status failures. Repository and run synchronization follows every API page (100 items per page), and updates existing run metadata so webhook-created runs stay current. Failed-run log downloads are best-effort because GitHub may have expired older log archives. The signed webhook stores completed run metadata; synchronize the repository afterward to retrieve retained logs. Webhook delivery is processed inline rather than through a durable queue, and rate limiting/backoff is not implemented. Never expose a token in the frontend.

### Enable GitHub webhooks

1. Put a long random value in `GITHUB_WEBHOOK_SECRET` in `.env`, then restart the backend.
2. In the GitHub repository, open **Settings → Webhooks → Add webhook**.
3. Set the payload URL to `https://YOUR_PUBLIC_HOST/api/webhooks/github`, content type to `application/json`, and secret to the same value.
4. Choose **Let me select individual events**, select **Workflow runs**, and save the webhook.

GitHub must be able to reach the backend over HTTPS; `localhost` is not reachable by GitHub. For a local demo, use a temporary HTTPS tunnel only if you understand that it exposes your development server. Do not commit the webhook secret or token. After receiving a completion event, call `POST /api/repositories/{repository_id}/sync` to import available failed-run logs.

## Database and sample data

Apply schema changes with `alembic -c backend/alembic.ini upgrade head`. Add sample records with `python backend/scripts/seed_sample_data.py`; it does not overwrite existing data. To reset only a local development database, stop the API, remove `backend/deploysense.db` manually, then run migration and seed commands again. Do not use that reset method with production data.

## Evaluation

`GET /api/evaluations` reports metrics only for evaluator-submitted records (`synthetic=false`) and separately counts synthetic fixtures. Scores remain empty until evaluators submit records. `POST /api/evaluations` accepts a run id, expected and predicted categories, optional 1–5 summary/evidence/clarity/usefulness/correctness ratings, and optional manual/AI-assisted seconds. Time reduction uses `((manual - assisted) / manual) * 100`, including negative savings when assistance takes longer. Automated citation validity checks are implemented in analysis; semantic relevance and summary quality require human ratings. The fixture labels are illustrative, not benchmark results.

Run the reproducible deterministic fixture evaluation with `python backend/scripts/evaluate_fixtures.py` after seeding. It updates labeled synthetic examples in the database and prints fixture metrics clearly labeled synthetic; it does not contribute them to measured dashboard scores.

## Tests

```sh
python -m pytest backend/tests
```

Frontend production build:

```sh
cd frontend
npm run build
```

Tests use local data and no real GitHub/OpenAI credentials. Current tests cover preprocessing/redaction, deterministic classification, evidence checking, metric edge cases, health, and pagination validation.

GitHub Actions runs the backend tests and frontend production build on pushes and pull requests using `.github/workflows/ci.yml`. No GitHub or OpenAI secrets are needed for CI.

## Security and limitations

Logs are untrusted data and are treated as such in the LLM prompt; credentials are redacted before analysis. Webhooks require signature verification. Analysis is bounded and provider calls time out. This is a local prototype: authentication/authorization, robust per-user tenant isolation, expensive-call rate limiting, complete GitHub workflow/job/log ingestion, Alembic migrations, frontend component tests, and a production secrets-management setup are not implemented. Avoid exposing it publicly without those controls.
