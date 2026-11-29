import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.adapters.db import knowledge_repo
from app.auth.deps import DbDep, StaffRead, require_roles
from app.domain.agent_context import LearnIn, UnitKnowledgeView
from app.domain.auth import Role, StaffMe

router = APIRouter(prefix="/api", tags=["knowledge"])

ManagerMe = Annotated[StaffMe, Depends(require_roles(Role.manager))]


@router.get(
    "/units/{unit_id}/knowledge",
    response_model=list[UnitKnowledgeView],
    operation_id="listUnitKnowledge",
)
async def list_unit_knowledge(unit_id: str, _me: StaffRead, db: DbDep) -> list[UnitKnowledgeView]:
    return await knowledge_repo.unit_knowledge_views(db, unit_id)


@router.patch(
    "/unit-knowledge/{knowledge_id}",
    response_model=UnitKnowledgeView,
    operation_id="updateUnitKnowledge",
)
async def update_unit_knowledge(
    knowledge_id: uuid.UUID,
    body: LearnIn,
    request: Request,
    me: ManagerMe,
    db: DbDep,
) -> UnitKnowledgeView:
    row = await knowledge_repo.get_learned(db, knowledge_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Knowledge entry not found")
    knowledge_repo.update_learned(
        row,
        question=body.question,
        answer=body.answer,
        user_id=me.id,
        now=request.app.state.clock.now(),
    )
    await db.commit()
    view = await knowledge_repo.knowledge_view(db, knowledge_id)
    if view is None:
        raise HTTPException(status_code=404, detail="Knowledge entry not found")
    return view


@router.delete(
    "/unit-knowledge/{knowledge_id}",
    status_code=204,
    operation_id="deleteUnitKnowledge",
)
async def delete_unit_knowledge(knowledge_id: uuid.UUID, _me: ManagerMe, db: DbDep) -> Response:
    row = await knowledge_repo.get_learned(db, knowledge_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Knowledge entry not found")
    await knowledge_repo.delete_learned(db, row)
    await db.commit()
    return Response(status_code=204)
