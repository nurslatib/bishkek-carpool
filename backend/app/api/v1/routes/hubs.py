from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.hub import HubResponse
from app.services.hubs import list_hubs

router = APIRouter(prefix="/hubs")


@router.get(
    "",
    response_model=list[HubResponse],
    summary="Хабы (вузы, бизнес-центры) и спрос на ближайшие сутки",
)
def list_all(
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(get_current_user)],
) -> list[HubResponse]:
    return list_hubs(db)
