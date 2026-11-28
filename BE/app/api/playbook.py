from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.auth.deps import require_roles
from app.domain.auth import Role, StaffMe
from app.domain.playbook import Playbook

router = APIRouter(prefix="/api", tags=["playbook"])

OperatorDep = Annotated[StaffMe, Depends(require_roles(Role.specialist, Role.manager))]


@router.get("/playbook", operation_id="getPlaybook")
def get_playbook(request: Request, _: OperatorDep) -> Playbook:
    return request.app.state.playbook.get()
