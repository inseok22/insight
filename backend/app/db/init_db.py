from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from app.db.base import AdminBase, UserBase
from app.db.session import AdminSessionLocal, admin_engine, user_engine
from app.models import admin, resource_reservation, signup_request, user  # noqa: F401  # 모델 import로 metadata 등록
from app.services.admin_service import ensure_initial_admin


# 표가 이미 있는 서버에 나중에 더해진 열. 이름과 형식은 여기 적힌 고정 값만 쓴다.
RESERVATION_ADDED_COLUMNS = (
    ("admin_memo", "TEXT"),
    ("cancelled_by", "VARCHAR(100)"),
    ("cancelled_at", "DATETIME"),
    ("cancellation_reason", "TEXT"),
    ("cancelled_job_count", "INTEGER"),
    ("raw_gpu_count", "VARCHAR(100)"),
    ("raw_disk_gb", "VARCHAR(100)"),
    ("requested_gpu_count", "INTEGER"),
    ("requested_disk_gb", "INTEGER"),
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
    ensure_user_deletion_schema()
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


USER_DELETION_COLUMNS = (("deleted_at", "DATETIME"), ("deleted_by", "VARCHAR(50)"), ("deletion_reason", "VARCHAR(500)"))


def ensure_user_deletion_schema() -> None:
    """계정 삭제 기록용 열을 더하고, MariaDB 의 승인 상태 ENUM 에 'deleted' 를 넣는다."""
    inspector = inspect(user_engine)
    if "users" not in inspector.get_table_names():
        return

    columns = {column["name"]: column for column in inspector.get_columns("users")}
    missing = [(name, kind) for name, kind in USER_DELETION_COLUMNS if name not in columns]
    # SQLite 등은 상태를 글자 열로 두어 고칠 것이 없다. ENUM 인 DB 에서만 허용 값을 늘린다.
    allowed = getattr(columns["approval_status"]["type"], "enums", None) if "approval_status" in columns else None
    widen = user_engine.dialect.name in {"mysql", "mariadb"} and allowed is not None and "deleted" not in allowed
    if not missing and not widen:
        return

    with user_engine.begin() as connection:
        for name, kind in missing:
            connection.execute(text(f"ALTER TABLE users ADD COLUMN {name} {kind}"))
        if widen:
            connection.execute(text("ALTER TABLE users MODIFY COLUMN approval_status "
                                    "ENUM('pending','approved','rejected','deleted') NOT NULL"))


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
