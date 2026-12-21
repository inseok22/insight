from functools import lru_cache
import base64
import binascii
from pathlib import Path
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.admin_passwords import ADMIN_PASSWORD_ITERATIONS, parse_admin_password_hash
from app.core.dashboard_targets import parse_dashboard_targets

BASE_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BASE_DIR / ".env"


EXTERNAL_API_KEY_MIN_LENGTH = 24


def parse_external_api_keys(value: str) -> dict[str, str]:
    """"이름=키,이름=키" 를 {키: 이름} 으로 바꾼다. 오류 문구에는 키 값을 넣지 않는다."""
    clients: dict[str, str] = {}
    for item in filter(None, (part.strip() for part in value.split(","))):
        name, separator, key = (piece.strip() for piece in item.partition("="))
        if not separator or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,49}", name):
            raise ValueError("EXTERNAL_API_KEYS must be name=key pairs separated by commas (name: letters, digits, _ . -)")
        if len(key) < EXTERNAL_API_KEY_MIN_LENGTH or not re.fullmatch(r"[A-Za-z0-9_.~+/-]+", key):
            raise ValueError(f"EXTERNAL_API_KEYS key for {name} must be {EXTERNAL_API_KEY_MIN_LENGTH}+ characters of letters, digits, _ . ~ + / -")
        if key in clients or name in clients.values():
            raise ValueError("EXTERNAL_API_KEYS must not repeat a name or a key")
        clients[key] = name
    return clients


class Settings(BaseSettings):
    app_name: str = "TSlurmOps API"
    api_v1_prefix: str = "/api/v1"
    debug: bool = False
    backend_port: int = Field(default=18000, ge=1, le=65535)
    product_profile: Literal["hpc", "llm"] = "llm"
    monitoring_scope: Literal["profile", "gpu_llm", "kac", "insight"] = "profile"
    resource_reservations_enabled: bool = True
    # 가입신청·승인 관리. insight 범위에서만 적용되며 기본값은 기존 납품과 같은 비활성이다.
    signup_enabled: bool = False
    # 가입 비밀번호(LDAP userPassword) 저장 방식. 기본값은 기존과 같은 {SSHA}(소금 넣은 SHA-1)이다.
    # argon2 는 {ARGON2}$argon2id$... 로 저장하며 OpenLDAP 2.5+ 의 argon2 모듈이 로드돼 있어야 로그인된다.
    desk_password_scheme: Literal["ssha", "argon2"] = "ssha"
    terminal_enabled: bool = True

    # Shared demo chat; deployment-specific connections stay in backend environment settings.
    demo_chat_enabled: bool = False
    vllm_api_base_url: str = ""
    vllm_model: str = ""
    vllm_api_key: str = Field(default="", repr=False)
    vllm_timeout_seconds: float = Field(default=120, gt=0, le=3600)
    langfuse_base_url: str = ""
    langfuse_public_key: str = Field(default="", repr=False)
    langfuse_secret_key: str = Field(default="", repr=False)
    langfuse_tracing_enabled: bool = False

    secret_key: str = "change-me-in-production"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 60 * 8

    admin_database_url: str = Field(
        default="mysql+pymysql://insight_admin_user:change-me@127.0.0.1:3306/insight_admin?charset=utf8mb4",
        validation_alias="ADMIN_DATABASE_URL",
    )
    user_database_url: str = Field(
        default="mysql+pymysql://desk_user_user:change-me@127.0.0.1:3306/desk_users?charset=utf8mb4",
        validation_alias="USER_DATABASE_URL",
    )

    # str로만 받고 property에서 파싱
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    terminal_targets: str = "master,node-a,node-b"
    td_api_key: str | None = Field(default=None, validation_alias="TD_API_KEY")
    # /api/external/v1 연동처별 API 키. "이름=키,이름=키" 형식이며 이름이 그 연동처의 sourceSystem 이 된다.
    external_api_keys: str = Field(default="", repr=False, validation_alias="EXTERNAL_API_KEYS")
    # 자기가 접수한 가입·예약 신청을 API 로 승인·거절할 수 있는 연동처 이름(쉼표로 구분). 비워 두면 승인은
    # 관리자 화면에서만 한다. 키만 있으면 계정과 예약이 사람 확인 없이 만들어지므로 현장에서 따로 켠다.
    external_api_approvers: str = Field(default="", validation_alias="EXTERNAL_API_APPROVERS")
    slurm_rest_base_url: str = Field(default="http://slurmrestd:6820", validation_alias="SLURM_REST_BASE_URL")
    slurm_rest_api_version: str = Field(default="v0.0.44", validation_alias="SLURM_REST_API_VERSION")
    slurm_rest_user_name: str | None = Field(default=None, validation_alias="SLURM_REST_USER_NAME")
    slurm_rest_user_token: str | None = Field(default=None, validation_alias="SLURM_REST_USER_TOKEN")
    # 승인한 예약을 만들 Slurm 파티션. 현장마다 이름이 다르다 (sinfo 의 PARTITION, 끝의 * 는 빼고).
    slurm_reservation_partition: str = Field(default="bridge_1", validation_alias="SLURM_RESERVATION_PARTITION")

    initial_admin_username: str = "admin"
    initial_admin_password: str = "admin"
    initial_admin_password_hash: str | None = None
    initial_admin_name: str = "Administrator"
    # Legacy setting accepted for older env files; startup no longer seeds demo users.
    seed_demo_accounts: bool = False

    # LSC(OpenLDAP 동기화) 원격 실행 설정 — 승인 시 SSH로 스크립트 실행
    lsc_sync_enabled: bool = Field(default=True, validation_alias="LSC_SYNC_ENABLED")
    lsc_ssh_host: str = Field(default="192.168.0.125", validation_alias="LSC_SSH_HOST")
    lsc_ssh_port: int = Field(default=10022, validation_alias="LSC_SSH_PORT")
    lsc_ssh_user: str = Field(default="root", validation_alias="LSC_SSH_USER")
    lsc_ssh_key_path: str | None = Field(default=None, validation_alias="LSC_SSH_KEY_PATH")
    lsc_ssh_timeout: int = Field(default=120, validation_alias="LSC_SSH_TIMEOUT")
    lsc_sync_command: str = Field(
        default="/usr/local/bin/lsc-sync-now.sh && /usr/local/bin/make_home.sh",
        validation_alias="LSC_SYNC_COMMAND",
    )

    # 승인·반려 결과 메일. 기본은 꺼져 있고, 고객사 SMTP 서버가 있을 때만 켠다.
    mail_enabled: bool = Field(default=False, validation_alias="MAIL_ENABLED")
    smtp_host: str = Field(default="", validation_alias="SMTP_HOST")
    smtp_port: int = Field(default=587, ge=1, le=65535, validation_alias="SMTP_PORT")
    # starttls: 평문 접속 뒤 암호화(보통 587), ssl: 처음부터 암호화(보통 465), none: 암호화 없음(보통 25)
    smtp_security: Literal["starttls", "ssl", "none"] = Field(default="starttls", validation_alias="SMTP_SECURITY")
    smtp_username: str = Field(default="", validation_alias="SMTP_USERNAME")
    smtp_password: str = Field(default="", repr=False, validation_alias="SMTP_PASSWORD")
    mail_from: str = Field(default="", validation_alias="MAIL_FROM")
    # 가입 승인 메일에 적을 Desk 로그인 주소 (비우면 적지 않는다).
    desk_login_url: str = Field(default="", validation_alias="DESK_LOGIN_URL")

    overview_url: str | None = None
    node_url: str | None = None
    job_url: str | None = None
    gpu_url: str | None = None
    power_url: str | None = None
    k8s_url: str | None = None
    snmp_url: str | None = None
    vllm_url: str | None = None
    vllm_observability_url: str | None = None
    trace_url: str | None = None
    user_trace_url: str | None = None

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    @field_validator("gpu_url", "node_url", "vllm_url")
    @classmethod
    def validate_dashboard_targets(cls, value: str | None, info: ValidationInfo) -> str | None:
        single_url = info.data.get("monitoring_scope") in {"kac", "insight"}
        if single_url and value and value.strip().startswith("["):
            raise ValueError("KAC/Insight GPU_URL/NODE_URL/VLLM_URL must each be one HTTP(S) URL or empty; replace the old service list")
        parse_dashboard_targets(value, "Dashboard")
        return value

    @field_validator("vllm_api_base_url", "langfuse_base_url")
    @classmethod
    def validate_chat_endpoint(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value:
            parsed = urlsplit(value)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username or parsed.password or parsed.query or parsed.fragment):
                raise ValueError("Use an HTTP(S) base URL without credentials, query or fragment")
        return value

    @field_validator("external_api_keys")
    @classmethod
    def validate_external_api_keys(cls, value: str) -> str:
        parse_external_api_keys(value)
        return value

    @field_validator("external_api_approvers")
    @classmethod
    def validate_external_api_approvers(cls, value: str) -> str:
        for name in filter(None, (part.strip() for part in value.split(","))):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,49}", name):
                raise ValueError("EXTERNAL_API_APPROVERS must be integration names separated by commas (letters, digits, _ . -)")
        return value

    @field_validator("slurm_reservation_partition")
    @classmethod
    def validate_reservation_partition(cls, value: str) -> str:
        # sinfo marks the default partition with a trailing "*"; that mark is not part of the name.
        value = value.strip().rstrip("*")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
            raise ValueError("Use the Slurm partition name as sinfo prints it (letters, digits, _ . -)")
        return value

    @field_validator("initial_admin_password_hash")
    @classmethod
    def validate_initial_hash(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = parse_admin_password_hash(value)
        if parsed is not None and parsed[0] >= ADMIN_PASSWORD_ITERATIONS:
            return value
        try:
            if value.startswith("{SSHA}") and len(base64.b64decode(value[6:], validate=True)) >= 28:
                return value
        except (ValueError, binascii.Error):
            pass
        raise ValueError("Expected a PBKDF2-HMAC-SHA256 hash (600000+ iterations) or a legacy salted SSHA hash")

    @field_validator("debug", mode="before")
    @classmethod
    def parse_debug_flag(cls, value: bool | str) -> bool | str:
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"debug", "development", "dev"}:
                return True
            if normalized in {"release", "production", "prod"}:
                return False
        return value

    @property
    def external_api_clients(self) -> dict[str, str]:
        """API 키 -> 연동처 이름."""
        return parse_external_api_keys(self.external_api_keys)

    @property
    def external_api_approver_names(self) -> frozenset[str]:
        """승인·거절 API 를 쓸 수 있는 연동처 이름. EXTERNAL_API_KEYS 에 없는 이름은 적어도 쓸 데가 없다."""
        return frozenset(filter(None, (part.strip() for part in self.external_api_approvers.split(","))))

    @property
    def cors_origins_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def terminal_targets_list(self) -> list[str]:
        return [item.strip() for item in self.terminal_targets.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
