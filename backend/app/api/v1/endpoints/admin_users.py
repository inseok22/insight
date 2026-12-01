from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.validation import fixed_validation_message_route
from app.db.session import get_admin_db
from app.dependencies.auth import ActiveAdminDep
from app.models.admin import Admin
from app.schemas.admin import AdminCreate, AdminRead
from app.services.admin_service import AdminUsernameExists, create_admin


PasswordSafeRoute = fixed_validation_message_route(
    "입력값을 확인해 주세요. 아이디는 영문·숫자로 시작하는 1~50자(._- 허용), 이름은 100자 이내, 비밀번호는 8~128자입니다.")

router = APIRouter(prefix="/admin/users", tags=["admin-users"], route_class=PasswordSafeRoute)
AdminDbDep = Annotated[Session, Depends(get_admin_db)]


@router.post("", response_model=AdminRead, status_code=201)
def add_admin(payload: AdminCreate, db: AdminDbDep, current_admin: ActiveAdminDep) -> Admin:
    try:
        return create_admin(db, payload)
    except AdminUsernameExists as exc:
        raise HTTPException(409, str(exc)) from None
