"""LSC(OpenLDAP 동기화) 원격 실행 서비스.

승인 처리 직후 SSH로 원격 서버의 동기화 스크립트를 실행한다.
DB 승인과는 분리되어 있어, 실패해도 승인 자체는 유지되고 경고만 반환된다.
"""

import logging
import subprocess
from dataclasses import dataclass

from app.core.config import get_settings

logger = logging.getLogger(__name__)


@dataclass
class LscSyncResult:
    ok: bool
    detail: str
    # 동기화를 실행하지 않고 건너뛴 경우. 완료로 안내하지 않기 위해 구분한다.
    skipped: bool = False


def _ssh_command(settings, remote_command: str) -> list[str]:
    cmd = [
        "ssh",
        "-p",
        str(settings.lsc_ssh_port),
        "-o",
        "BatchMode=yes",  # 비밀번호 프롬프트 금지 (키 인증만)
        "-o",
        "StrictHostKeyChecking=no",  # 컨테이너 known_hosts가 읽기전용/비어있어도 접속
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        f"ConnectTimeout={min(settings.lsc_ssh_timeout, 30)}",
    ]
    if settings.lsc_ssh_key_path:
        cmd += ["-i", settings.lsc_ssh_key_path]
    return cmd + [f"{settings.lsc_ssh_user}@{settings.lsc_ssh_host}", remote_command]


def check_lsc_connection() -> LscSyncResult:
    """동기화 스크립트는 실행하지 않고 SSH 접속(주소·포트·계정·키)만 확인한다. 설치 점검용."""
    settings = get_settings()
    if not settings.lsc_sync_enabled:
        return LscSyncResult(ok=True, detail="LSC 동기화 비활성화 상태", skipped=True)
    target = f"{settings.lsc_ssh_user}@{settings.lsc_ssh_host}:{settings.lsc_ssh_port}"
    try:
        proc = subprocess.run(_ssh_command(settings, "true"), capture_output=True, text=True,
                              timeout=min(settings.lsc_ssh_timeout, 30) + 5, check=False)
    except FileNotFoundError:
        return LscSyncResult(ok=False, detail="서버에 ssh 클라이언트가 설치되어 있지 않습니다.")
    except subprocess.TimeoutExpired:
        return LscSyncResult(ok=False, detail=f"{target} 에 제한 시간 안에 접속하지 못했습니다.")
    if proc.returncode == 0:
        return LscSyncResult(ok=True, detail=f"{target} SSH 접속 확인")
    lines = [line for line in (proc.stderr or "").strip().splitlines() if not line.startswith("Warning:")]
    return LscSyncResult(ok=False, detail=f"{target}: " + (lines[-1][-300:] if lines else f"종료 코드 {proc.returncode}"))


def run_lsc_sync() -> LscSyncResult:
    """원격 서버에 SSH로 접속해 LSC 동기화 스크립트를 순차 실행한다.

    설정된 명령(lsc_sync_command)을 원격 셸에서 그대로 실행하므로,
    기본값은 `lsc-sync-now.sh && make_home.sh` 순차 실행이다.
    """
    settings = get_settings()

    if not settings.lsc_sync_enabled:
        logger.info("LSC 동기화 비활성화 상태(LSC_SYNC_ENABLED=false), 건너뜀")
        return LscSyncResult(ok=True, detail="동기화 비활성화 상태로 건너뜀", skipped=True)

    cmd = _ssh_command(settings, settings.lsc_sync_command)

    target = f"{settings.lsc_ssh_user}@{settings.lsc_ssh_host}:{settings.lsc_ssh_port}"
    logger.info("LSC 동기화 실행: %s -> %s", target, settings.lsc_sync_command)

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=settings.lsc_ssh_timeout,
            check=False,
        )
    except FileNotFoundError:
        logger.exception("ssh 실행 파일을 찾을 수 없음")
        return LscSyncResult(ok=False, detail="서버에 ssh 클라이언트가 설치되어 있지 않습니다.")
    except subprocess.TimeoutExpired:
        logger.error("LSC 동기화 타임아웃(%ss): %s", settings.lsc_ssh_timeout, target)
        return LscSyncResult(
            ok=False,
            detail=f"동기화가 {settings.lsc_ssh_timeout}초 내에 완료되지 않았습니다.",
        )

    if proc.returncode == 0:
        logger.info("LSC 동기화 성공: %s", target)
        return LscSyncResult(ok=True, detail="LSC 동기화가 완료되었습니다.")

    # ssh 가 매번 찍는 "Warning: Permanently added ..." 는 원인이 아니므로 걸러 낸다. 원격 스크립트가
    # 아무 말 없이 0 이 아닌 값으로 끝난 경우에도 무엇이 실패했는지 알 수 있게 종료 코드를 함께 남긴다.
    lines = [line for line in (proc.stderr or "").strip().splitlines() if not line.startswith("Warning:")]
    err = "\n".join(lines).strip() or (proc.stdout or "").strip()
    snippet = f"종료 코드 {proc.returncode}" + (f": {err[-300:]}" if err else " (원격 명령이 오류 문구 없이 실패)")
    logger.error("LSC 동기화 실패(rc=%s): %s", proc.returncode, err)
    return LscSyncResult(ok=False, detail=snippet)
