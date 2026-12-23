from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.api.validation import fixed_validation_message_route
from app.db.session import get_admin_db, get_user_db
from app.dependencies.auth import ActiveAdminDep
from app.dependencies.features import require_feature
from app.schemas.auth import AuthenticatedUserResponse, LoginRequest, RegisterRequest, TokenResponse
from app.schemas.user import UserCreate, UserRead
from app.services.auth_service import build_token_response
from app.services.mail_service import send_mail, signup_received_mail
from app.services.admin_service import authenticate_admin
from app.services.user_service import create_user

router = APIRouter(prefix="/auth", tags=["auth"])
AdminDbDep = Annotated[Session, Depends(get_admin_db)]
# 가입신청 본문에는 비밀번호가 있어 검증 오류에 입력값이 되돌아가지 않도록 고정 문구로 응답한다.
register_router = APIRouter(route_class=fixed_validation_message_route(
    "입력값을 확인해 주세요. 아이디는 영문 소문자로 시작하는 3~20자의 영문 소문자와 숫자, 비밀번호는 8~128자, "
    "이메일과 연락처(010-0000-0000)는 필수입니다."))
UserDbDep = Annotated[Session, Depends(get_user_db)]


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: AdminDbDep) -> TokenResponse:
    admin = authenticate_admin(db, payload.username, payload.password)
    if not admin:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="아이디 또는 비밀번호가 올바르지 않습니다.")
    if not admin.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="비활성 사용자입니다.")
    return build_token_response(admin)


@router.post("/token", response_model=TokenResponse)
def issue_token(form_data: Annotated[OAuth2PasswordRequestForm, Depends()], db: AdminDbDep) -> TokenResponse:
    admin = authenticate_admin(db, form_data.username, form_data.password)
    if not admin:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="아이디 또는 비밀번호가 올바르지 않습니다.", headers={"WWW-Authenticate": "Bearer"})
    if not admin.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="비활성 사용자입니다.")
    return build_token_response(admin)


# 공개 가입신청 API: signup 기능이 꺼진 납품 구성에서는 404로 응답한다.
@register_router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(require_feature("signup", hidden=True))])
def register(payload: RegisterRequest, db: UserDbDep, background: BackgroundTasks) -> UserRead:
    user_data = UserCreate(
        username=payload.username,
        password=payload.password,
        surname=payload.surname,
        given_name=payload.given_name,
        group_name=payload.group_name,
        email=payload.email,
        phone=payload.phone,
        affiliation=payload.affiliation,
    )
    try:
        user = create_user(db, user_data)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    # 접수 확인 메일은 응답을 보낸 뒤에 보낸다. 실패해도 신청은 그대로 접수된다.
    background.add_task(send_mail, user.email, *signup_received_mail(username=user.username, full_name=user.full_name))
    return user


@router.get("/me", response_model=AuthenticatedUserResponse)
def read_me(current_admin: ActiveAdminDep) -> AuthenticatedUserResponse:
    return AuthenticatedUserResponse(user=current_admin)


router.include_router(register_router)
