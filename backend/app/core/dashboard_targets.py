"""Accept legacy URLs and named target lists without changing environment keys."""
import json
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, field_validator

MULTI_TARGET_FIELDS = {"gpu_url": "GPU", "node_url": "Server", "vllm_url": "vLLM"}


class DashboardTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)

    id: str
    name: str
    url: str

    @field_validator("id", "name", "url")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("Target fields must not be blank")
        return value

    @field_validator("url")
    @classmethod
    def http_url(cls, value: str) -> str:
        # 같은 출처 경로(/grafana/d/...)는 접속 주소(IP·도메인·포트)가 바뀌어도 그대로 동작한다.
        if value.startswith("/"):
            if value.startswith("//") or "\\" in value or any(c.isspace() for c in value):
                raise ValueError("Dashboard path must be a same-origin path")
            return value
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Dashboard URL must be an absolute HTTP(S) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("Dashboard URL must not contain credentials")
        return value


def parse_dashboard_targets(value: str | None, name: str) -> list[DashboardTarget]:
    if not value or not value.strip():
        return []
    value = value.strip()
    try:
        if value.startswith("["):
            entries = json.loads(value)
            targets = [DashboardTarget.model_validate(entry) for entry in entries]
        else:
            targets = [DashboardTarget(id="default", name=name, url=value)]
        if len({target.id for target in targets}) != len(targets):
            raise ValueError("Duplicate target IDs")
        return targets
    except (ValueError, TypeError):
        # Do not include raw configuration/URLs in startup error messages.
        raise ValueError(
            "Expected an HTTP(S) URL, a same-origin path or JSON array of {id, name, url}; "
            "fields must be non-empty and IDs unique, without URL credentials"
        ) from None
