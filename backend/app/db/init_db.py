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


def init_db() -> None:
    # admin/user metadata는 각각 분리된 database(schema)에 생성된다.
    AdminBase.metadata.create_all(bind=admin_engine)
    UserBase.metadata.create_all(bind=user_engine)
    ensure_resource_reservation_schema()
    ensure_user_gecos_column()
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
