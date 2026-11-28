from typing import Annotated

from fastapi import APIRouter, Depends

from app.auth.deps import DbDep, require_roles
from app.domain.auth import Role, StaffMe
from app.domain.manager import MetricsSummary
from app.use_cases.metrics import metrics_summary

router = APIRouter(prefix="/api/metrics", tags=["metrics"])

ManagerMe = Annotated[StaffMe, Depends(require_roles(Role.manager))]


@router.get("/summary", response_model=MetricsSummary, operation_id="metricsSummary")
async def summary(db: DbDep, _me: ManagerMe) -> MetricsSummary:
    return await metrics_summary(db)
