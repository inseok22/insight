from dataclasses import dataclass
import json
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from app.core.config import get_settings


@dataclass(frozen=True)
class SlurmReservationResult:
    success: bool
    response_json: object | None = None
    error: str | None = None


@dataclass(frozen=True)
class SlurmReservationQueryResult:
    success: bool
    reservations: list[object]
    response_json: object | None = None
    error: str | None = None


def create_or_update_slurm_reservation(payload: dict[str, object]) -> SlurmReservationResult:
    settings = get_settings()
    if not settings.slurm_rest_user_name or not settings.slurm_rest_user_token:
        return SlurmReservationResult(success=False, error="Slurm REST user name/token is not configured.")

    base_url = settings.slurm_rest_base_url.rstrip("/")
    api_version = settings.slurm_rest_api_version.strip("/")
    url = f"{base_url}/slurm/{api_version}/reservation"
    body = json.dumps(payload).encode("utf-8")
    request = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-SLURM-USER-NAME": settings.slurm_rest_user_name,
            "X-SLURM-USER-TOKEN": settings.slurm_rest_user_token,
        },
    )

    try:
        with urlopen(request, timeout=15) as response:
            response_body = response.read().decode("utf-8")
            return SlurmReservationResult(success=True, response_json=_decode_json_or_text(response_body))
    except HTTPError as exc:
        response_body = exc.read().decode("utf-8", errors="replace")
        return SlurmReservationResult(
            success=False,
            response_json=_decode_json_or_text(response_body),
            error=f"Slurm API returned HTTP {exc.code}: {response_body}",
        )
    except URLError as exc:
        return SlurmReservationResult(success=False, error=f"Slurm API request failed: {exc.reason}")
    except OSError as exc:
        return SlurmReservationResult(success=False, error=f"Slurm API request failed: {exc}")


def list_slurm_reservations() -> SlurmReservationQueryResult:
    settings = get_settings()
    if not settings.slurm_rest_user_name or not settings.slurm_rest_user_token:
        return SlurmReservationQueryResult(
            success=False, reservations=[], error="Slurm REST user name/token is not configured."
        )

    base_url = settings.slurm_rest_base_url.rstrip("/")
    api_version = settings.slurm_rest_api_version.strip("/")
    url = f"{base_url}/slurm/{api_version}/reservations/"
    request = Request(
        url,
        method="GET",
        headers={
            "X-SLURM-USER-NAME": settings.slurm_rest_user_name,
            "X-SLURM-USER-TOKEN": settings.slurm_rest_user_token,
        },
    )

    try:
        with urlopen(request, timeout=15) as response:
            response_body = response.read().decode("utf-8")
    except HTTPError as exc:
        response_body = exc.read().decode("utf-8", errors="replace")
        return SlurmReservationQueryResult(
            success=False,
            reservations=[],
            response_json=_decode_json_or_text(response_body),
            error=f"Slurm API returned HTTP {exc.code}: {response_body}",
        )
    except URLError as exc:
        return SlurmReservationQueryResult(success=False, reservations=[], error=f"Slurm API request failed: {exc.reason}")
    except OSError as exc:
        return SlurmReservationQueryResult(success=False, reservations=[], error=f"Slurm API request failed: {exc}")

    data = _decode_json_or_text(response_body)
    reservations = data.get("reservations", []) if isinstance(data, dict) else []
    if not isinstance(reservations, list):
        reservations = []
    return SlurmReservationQueryResult(success=True, reservations=reservations, response_json=data)


def _decode_json_or_text(value: str) -> object:
    if not value:
        return {}
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return {"raw": value}


@dataclass(frozen=True)
class SlurmCallResult:
    success: bool
    data: object | None = None
    error: str | None = None


@dataclass(frozen=True)
class SlurmJobListResult:
    success: bool
    job_ids: list[int]
    error: str | None = None


# 끝난 작업은 slurmctld 가 잠시 더 보여 주지만 종료 대상이 아니다.
FINISHED_JOB_STATES = frozenset({
    "COMPLETED", "CANCELLED", "FAILED", "TIMEOUT", "NODE_FAIL", "PREEMPTED", "BOOT_FAIL", "DEADLINE",
    "OUT_OF_MEMORY", "REVOKED", "SPECIAL_EXIT",
})


def _call_slurm(method: str, path: str) -> SlurmCallResult:
    """본문 없는 slurmrestd 호출. HTTP 200 이어도 응답의 errors 가 차 있으면 실패로 본다."""
    settings = get_settings()
    if not settings.slurm_rest_user_name or not settings.slurm_rest_user_token:
        return SlurmCallResult(success=False, error="Slurm REST user name/token is not configured.")
    base_url = settings.slurm_rest_base_url.rstrip("/")
    api_version = settings.slurm_rest_api_version.strip("/")
    request = Request(
        f"{base_url}/slurm/{api_version}/{path}",
        method=method,
        headers={
            "X-SLURM-USER-NAME": settings.slurm_rest_user_name,
            "X-SLURM-USER-TOKEN": settings.slurm_rest_user_token,
        },
    )
    try:
        with urlopen(request, timeout=15) as response:
            data = _decode_json_or_text(response.read().decode("utf-8"))
    except HTTPError as exc:
        response_body = exc.read().decode("utf-8", errors="replace")
        return SlurmCallResult(success=False, data=_decode_json_or_text(response_body),
                               error=f"Slurm API returned HTTP {exc.code}: {response_body}")
    except URLError as exc:
        return SlurmCallResult(success=False, error=f"Slurm API request failed: {exc.reason}")
    except OSError as exc:
        return SlurmCallResult(success=False, error=f"Slurm API request failed: {exc}")
    errors = data.get("errors") if isinstance(data, dict) else None
    if errors:
        return SlurmCallResult(success=False, data=data, error=f"Slurm API returned errors: {json.dumps(errors, ensure_ascii=False)}")
    return SlurmCallResult(success=True, data=data)


def slurm_rest_configured() -> bool:
    """slurmrestd 접속 계정이 설정돼 있는지. 없으면 작업을 조회할 수단이 없다."""
    settings = get_settings()
    return bool(settings.slurm_rest_user_name and settings.slurm_rest_user_token)


def _list_active_slurm_jobs(field: str, value: str) -> SlurmJobListResult:
    result = _call_slurm("GET", "jobs/")
    if not result.success:
        return SlurmJobListResult(success=False, job_ids=[], error=result.error)
    jobs = result.data.get("jobs", []) if isinstance(result.data, dict) else []
    job_ids: list[int] = []
    for job in jobs if isinstance(jobs, list) else []:
        if not isinstance(job, dict) or job.get(field) != value:
            continue
        state = job.get("job_state")
        states = {str(item) for item in state} if isinstance(state, list) else {str(state)}
        job_id = job.get("job_id")
        if isinstance(job_id, int) and not states & FINISHED_JOB_STATES:
            job_ids.append(job_id)
    return SlurmJobListResult(success=True, job_ids=job_ids)


def list_active_slurm_jobs_in_reservation(reservation_name: str) -> SlurmJobListResult:
    """그 예약 이름으로 제출돼 아직 끝나지 않은 작업(실행·대기)의 번호를 돌려준다."""
    return _list_active_slurm_jobs("resv_name", reservation_name)


def list_active_slurm_jobs_of_user(username: str) -> SlurmJobListResult:
    """그 사용자가 제출해 아직 끝나지 않은 작업(실행·대기)의 번호를 돌려준다."""
    return _list_active_slurm_jobs("user_name", username)


def cancel_slurm_job(job_id: int) -> SlurmCallResult:
    return _call_slurm("DELETE", f"job/{int(job_id)}")


def delete_slurm_reservation(reservation_name: str) -> SlurmCallResult:
    return _call_slurm("DELETE", f"reservation/{quote(reservation_name, safe='')}")
