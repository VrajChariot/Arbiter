from fastapi import APIRouter, Request

from app.auth.deps import CurrentStaff
from app.domain.playbook import Playbook

router = APIRouter(prefix="/api", tags=["playbook"])


@router.get("/playbook", operation_id="getPlaybook")
def get_playbook(request: Request, _: CurrentStaff) -> Playbook:
    return request.app.state.playbook.get()
