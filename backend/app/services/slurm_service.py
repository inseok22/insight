from dataclasses import dataclass
import json
import time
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
    """예약 하나를 만든다(같은 이름이면 고친다). payload 는 예약 한 건이고 {"reservations": [...]} 로 감싸 보낸다."""
    result = _call_slurm("POST", "reservations", {"reservations": [payload]})
    return SlurmReservationResult(success=result.success, response_json=result.data, error=result.error)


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


def slurm_error_messages(data: object) -> list[str]:
    """slurmrestd 응답의 errors[].error 문구. "Requested nodes are busy" 처럼 사람이 읽을 수 있는 부분만 모은다."""
    errors = data.get("errors") if isinstance(data, dict) else None
    messages: list[str] = []
    for item in errors if isinstance(errors, list) else []:
        text = item.get("error") if isinstance(item, dict) else None
        if isinstance(text, str) and text.strip() and text.strip() not in messages:
            messages.append(text.strip())
    return messages


def _call_slurm(method: str, path: str, body: object | None = None) -> SlurmCallResult:
    """slurmrestd 호출. HTTP 200 이어도 응답의 errors 가 차 있으면 실패로 본다.

    오류 문구는 errors[].error 를 그대로 쓴다. 그 값이 없을 때만 HTTP 코드와 응답 원문을 남긴다.
    """
    settings = get_settings()
    if not settings.slurm_rest_user_name or not settings.slurm_rest_user_token:
        return SlurmCallResult(success=False, error="Slurm REST user name/token is not configured.")
    base_url = settings.slurm_rest_base_url.rstrip("/")
    api_version = settings.slurm_rest_api_version.strip("/")
    headers = {
        "X-SLURM-USER-NAME": settings.slurm_rest_user_name,
        "X-SLURM-USER-TOKEN": settings.slurm_rest_user_token,
    }
    data_bytes = None
    if body is not None:
        data_bytes = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(f"{base_url}/slurm/{api_version}/{path}", data=data_bytes, method=method, headers=headers)
    try:
        with urlopen(request, timeout=15) as response:
            data = _decode_json_or_text(response.read().decode("utf-8"))
    except HTTPError as exc:
        response_body = exc.read().decode("utf-8", errors="replace")
        data = _decode_json_or_text(response_body)
        messages = slurm_error_messages(data)
        error = "; ".join(messages) if messages else f"Slurm API returned HTTP {exc.code}: {response_body[:1000]}"
        return SlurmCallResult(success=False, data=data, error=error)
    except URLError as exc:
        return SlurmCallResult(success=False, error=f"Slurm API request failed: {exc.reason}")
    except OSError as exc:
        return SlurmCallResult(success=False, error=f"Slurm API request failed: {exc}")
    errors = data.get("errors") if isinstance(data, dict) else None
    if errors:
        messages = slurm_error_messages(data)
        error = "; ".join(messages) if messages else f"Slurm API returned errors: {json.dumps(errors, ensure_ascii=False)}"
        return SlurmCallResult(success=False, data=data, error=error)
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


def end_slurm_reservation_now(reservation_name: str) -> SlurmCallResult:
    """예약의 종료 시각을 지금으로 바꾼다. 진행 중인 예약은 바로 끝나고 그 안의 작업도 Slurm 이 끝낸다.

    시작 전 예약은 종료 시각이 시작보다 앞서게 돼 오류가 난다. 그때는 delete_slurm_reservation 으로 지운다.
    """
    body = {"reservations": [{"name": reservation_name, "end_time": {"set": True, "number": int(time.time())}}]}
    return _call_slurm("POST", "reservations", body)


def delete_slurm_reservation(reservation_name: str) -> SlurmCallResult:
    return _call_slurm("DELETE", f"reservation/{quote(reservation_name, safe='')}")


def list_slurm_nodes() -> SlurmCallResult:
    """노드별 CPU·메모리·GRES 현황 (GET /nodes/)."""
    return _call_slurm("GET", "nodes/")


def list_slurm_partitions() -> SlurmCallResult:
    """파티션 목록과 상태 (GET /partitions/)."""
    return _call_slurm("GET", "partitions/")
