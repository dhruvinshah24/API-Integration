"""Version 1 API router aggregation."""

from fastapi import APIRouter

from app.api.v1.audit import router as audit_router
from app.api.v1.auth import router as auth_router
from app.api.v1.documentation import router as documentation_router
from app.api.v1.execution import router as execution_router
from app.api.v1.health import router as health_router
from app.api.v1.integrations import router as integrations_router
from app.api.v1.jobs import router as jobs_router
from app.api.v1.planning import router as planning_router
from app.api.v1.repository import router as repository_router
from app.api.v1.workflow import router as workflow_router
from app.api.v1.workspaces import router as workspaces_router

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health_router)
api_v1_router.include_router(auth_router)
api_v1_router.include_router(workspaces_router)
api_v1_router.include_router(integrations_router)
api_v1_router.include_router(documentation_router)
api_v1_router.include_router(repository_router)
api_v1_router.include_router(planning_router)
api_v1_router.include_router(execution_router)
api_v1_router.include_router(workflow_router)
api_v1_router.include_router(jobs_router)
api_v1_router.include_router(audit_router)
