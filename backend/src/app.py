from contextlib import asynccontextmanager
import logging

from typing import Annotated

from fastapi import Depends, FastAPI, Query

from src.cache import client
from src.config import settings
from src.database import migrate, pool
from src.domain import contract, decision
from src.enums import Role
from src.errors import configure_errors
from src.middleware import limit_body, request_context
from src.models import audit
from src.routes import auth, datasets, reviews, runs, verification
from src.security import require


@asynccontextmanager
async def lifespan(_app):
    settings.validate()
    pool.open(wait=True)
    try:
        migrate()
        if settings.seed_demo:
            from scripts.seed_demo import seed
            try:
                seed()
            except Exception:
                logging.getLogger(__name__).exception("Demo seed failed")
        yield
    finally:
        client.close()
        pool.close()


app = FastAPI(title=contract.TITLE, description=contract.WORKFLOW, version="1.0.0", lifespan=lifespan, docs_url=None, redoc_url=None)
configure_errors(app)
app.middleware("http")(limit_body)
app.middleware("http")(request_context)
for router in (auth.router, datasets.router, runs.router, reviews.router, verification.router):
    app.include_router(router, prefix="/api")


@app.get("/healthz", tags=["Operations"])
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1").fetchone()
    client.ping()
    return {"status": "healthy", "project": contract.SLUG, "postgres": "ready", "redis": "ready"}


@app.get("/api/workflow", tags=["Operations"])
def workflow():
    return {
        "project": contract.SLUG, "title": contract.TITLE, "method": contract.METHOD,
        "team": contract.TEAM, "workflow": contract.WORKFLOW, "downstream": contract.DOWNSTREAM,
        "resource": f"/api/{contract.RESOURCE}", "sample_file": contract.SAMPLE_FILE,
        "observation": contract.Observation.model_json_schema(),
        "parameters": contract.Parameters.model_json_schema(),
        "handoff_rule": decision.RULE, "handoff_route": "/api/runs/{run_id}/release/sign-removal-rework",
        "board_governance": {
            "principle": "导视牌换号后按换签记录认原板；同一版拟合与盲验按实物板分开；出分板退出盲验；"
                         "两版并发同板先出分者得、另一版换板；晚到换签揭出串样或盲验重用时责任版暂停领单、"
                         "原评分与签字留档；沿用原质心和尺度，换未参与拟合且未出分的板复验，达标并重签后恢复领单。",
            "routes": {
                "label_changes": ["POST /api/label-changes", "POST /api/label-changes/batch", "GET /api/label-changes"],
                "editions": ["POST /api/verification-editions", "GET /api/verification-editions",
                             "GET /api/verification-editions/{id}",
                             "GET /api/verification-editions/{id}/eligible-boards",
                             "GET /api/verification-editions/{id}/work-orders?capacity="],
                "blind_scores": ["POST /api/verification-editions/{id}/board-scores",
                                 "GET /api/board-scores", "GET /api/board-scores/{score_id}"],
                "incidents": ["GET /api/incidents", "GET /api/incidents/{id}"],
                "reverification": ["POST /api/verification-editions/{id}/reverifications",
                                   "PUT /api/reverifications/{id}/sign"],
                "audit_readback": "GET /api/audit (reviewer) 与 GET /api/board-scores 可回读每次评分所用板",
            },
            "gate_rule": decision.RULE,
        },
    }


@app.get("/api/audit", tags=["Operations"])
def recent_audit(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    _user=Depends(require(Role.REVIEWER)),
):
    with pool.connection() as conn:
        return audit.recent(conn, limit)
