from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from app.db.base import AdminBase, UserBase
from app.db.session import AdminSessionLocal, admin_engine, user_engine
from app.models import admin, resource_reservation, user  # noqa: F401  # 모델 import로 metadata 등록
from app.services.admin_service import ensure_initial_admin


# 표가 이미 있는 서버에 나중에 더해진 열. 이름과 형식은 여기 적힌 고정 값만 쓴다.
RESERVATION_ADDED_COLUMNS = (
    ("admin_memo", "TEXT"),
    ("cancelled_by", "VARCHAR(100)"),
    ("cancelled_at", "DATETIME"),
    ("cancellation_reason", "TEXT"),
    ("cancelled_job_count", "INTEGER"),
)

# 연락처를 받기 전에 만들어진 계정에 넣는 임시 번호. 실제 번호는 사용자 관리 화면에서 고친다.
LEGACY_USER_PHONE = "010-1234-5678"


def init_db() -> None:
    # admin/user metadata는 각각 분리된 database(schema)에 생성된다.
    AdminBase.metadata.create_all(bind=admin_engine)
    UserBase.metadata.create_all(bind=user_engine)
    ensure_resource_reservation_schema()
    ensure_user_gecos_column()
    ensure_user_phone_column()
    with AdminSessionLocal() as db:  # type: Session
        ensure_initial_admin(db)


def ensure_user_gecos_column() -> None:
    inspector = inspect(user_engine)
    if "users" not in inspector.get_table_names():
        return

    columns = {column["name"] for column in inspector.get_columns("users")}
    if "gecos" in columns:
        return

    with user_engine.begin() as connection:
        connection.execute(text("ALTER TABLE users ADD COLUMN gecos VARCHAR(50) NOT NULL DEFAULT 'USER'"))


def ensure_user_phone_column() -> None:
    """연락처 열이 없던 서버에 열을 더하고, 그때 있던 계정에는 임시 번호를 넣는다.

    열을 더하는 그 한 번만 채운다. 이후에 연락처가 빈 계정이 생겨도 다시 덮어쓰지 않는다.
    """
    inspector = inspect(user_engine)
    if "users" not in inspector.get_table_names():
        return

    columns = {column["name"] for column in inspector.get_columns("users")}
    if "phone" in columns:
        return

    with user_engine.begin() as connection:
        connection.execute(text("ALTER TABLE users ADD COLUMN phone VARCHAR(20)"))
        connection.execute(text("UPDATE users SET phone = :phone WHERE phone IS NULL"),
                           {"phone": LEGACY_USER_PHONE})


def ensure_resource_reservation_schema() -> None:
    inspector = inspect(admin_engine)
    if "resource_reservation_requests" not in inspector.get_table_names():
        return

    columns = {column["name"] for column in inspector.get_columns("resource_reservation_requests")}
    missing = [(name, kind) for name, kind in RESERVATION_ADDED_COLUMNS if name not in columns]
    if not missing:
        return

    with admin_engine.begin() as connection:
        for name, kind in missing:
            connection.execute(text(f"ALTER TABLE resource_reservation_requests ADD COLUMN {name} {kind}"))
