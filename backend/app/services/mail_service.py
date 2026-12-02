"""접수 확인 메일과 승인·반려 결과 메일. 표준 라이브러리 smtplib 만 써서 폐쇄망 번들에 의존성을 더하지 않는다.

발송은 업무 처리(승인·반려)와 분리돼 있어, 실패해도 처리는 유지하고 결과만 돌려준다.
"""

import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr

from app.core.config import get_settings
from app.core.product import product_config

logger = logging.getLogger(__name__)

SMTP_TIMEOUT_SECONDS = 15


@dataclass
class MailResult:
    ok: bool
    detail: str
    # 보내지 않고 건너뛴 경우(기능 꺼짐, 받는 주소 없음). 발송 완료로 안내하지 않기 위해 구분한다.
    skipped: bool = False


def _address(value: str | None) -> str | None:
    """한 줄짜리 주소 하나만 받는다. 줄바꿈이 섞인 값은 헤더를 끼워 넣을 수 있어 버린다."""
    value = (value or "").strip()
    if not value or any(char in value for char in "\r\n,;") or len(value) > 254:
        return None
    address = parseaddr(value)[1]
    local, _, domain = address.rpartition("@")
    return address if local and "." in domain and " " not in address else None


def valid_mail_address(value: object) -> str | None:
    """메일을 보낼 수 있는 주소면 다듬어 돌려주고, 아니면 None. 접수 단계 검사에 쓴다."""
    return _address(value) if isinstance(value, str) else None


def send_mail(to: str | None, subject: str, body: str) -> MailResult:
    settings = get_settings()
    if not settings.mail_enabled:
        return MailResult(ok=True, detail="메일 발송 비활성화 상태", skipped=True)
    recipient = _address(to)
    if not recipient:
        return MailResult(ok=True, detail="받는 이메일 주소가 없거나 올바르지 않습니다.", skipped=True)
    sender = _address(settings.mail_from)
    if not settings.smtp_host or not sender:
        return MailResult(ok=False, detail="SMTP_HOST 또는 MAIL_FROM 이 설정되지 않았습니다.")

    message = EmailMessage()
    message["From"] = formataddr((product_config(settings)["product_name"], sender))
    message["To"] = recipient
    message["Subject"] = " ".join(subject.split())
    # 날짜와 Message-ID 가 없으면 스팸으로 분류하는 서버가 있어 직접 넣는다.
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2])
    # 본문을 base64 로 실어 8비트를 그대로 전달하지 못하는 SMTP 서버에서도 한글이 깨지지 않게 한다.
    message.set_content(body, charset="utf-8", cte="base64")

    try:
        if settings.smtp_security == "ssl":
            client = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=SMTP_TIMEOUT_SECONDS,
                                      context=ssl.create_default_context())
        else:
            client = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=SMTP_TIMEOUT_SECONDS)
        with client:
            if settings.smtp_security == "starttls":
                client.starttls(context=ssl.create_default_context())
            if settings.smtp_username:
                client.login(settings.smtp_username, settings.smtp_password)
            client.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        # 예외 문구에는 서버 응답만 들어 있다. 계정 비밀번호는 로그에도 응답에도 남기지 않는다.
        detail = f"{type(exc).__name__}: {exc}"[:300]
        logger.error("메일 발송 실패: to=%s subject=%s (%s)", recipient, message["Subject"], detail)
        return MailResult(ok=False, detail=detail)
    logger.info("메일 발송: to=%s subject=%s", recipient, message["Subject"])
    return MailResult(ok=True, detail=f"{recipient} 로 발송했습니다.")


def mail_result_sentence(result: MailResult) -> str:
    """처리 결과 문구 뒤에 붙일 한 문장."""
    if result.skipped:
        return f"결과 메일은 보내지 않았습니다. ({result.detail})"
    if result.ok:
        return "결과 메일을 발송했습니다."
    return f"다만 결과 메일 발송에 실패했습니다. (사유: {result.detail})"


def _subject(text: str) -> str:
    return f"[{product_config(get_settings())['product_name']}] {text}"


def _lines(*lines: str | None) -> str:
    return "\n".join(line for line in lines if line is not None) + "\n"


def reservation_approved_mail(*, title: str, username: str, reservation_name: str | None, partition: str | None,
                              start_at: str | None, end_at: str | None) -> tuple[str, str]:
    return _subject("자원 예약 신청이 승인되었습니다"), _lines(
        f"{username} 님의 자원 예약 신청이 승인되어 예약이 생성되었습니다.",
        "",
        f"신청 제목: {title}",
        f"예약 이름: {reservation_name}" if reservation_name else None,
        f"파티션: {partition}" if partition else None,
        f"시작: {start_at}" if start_at else None,
        f"종료: {end_at}" if end_at else None,
        "",
        "작업을 제출할 때 위 예약 이름을 지정해 주세요. 예: sbatch --reservation=<예약 이름> ...",
    )


def reservation_rejected_mail(*, title: str, username: str, reason: str | None) -> tuple[str, str]:
    return _subject("자원 예약 신청이 반려되었습니다"), _lines(
        f"{username} 님의 자원 예약 신청이 반려되었습니다.",
        "",
        f"신청 제목: {title}",
        f"반려 사유: {reason}" if reason else None,
        "",
        "내용을 확인한 뒤 다시 신청해 주세요.",
    )


def reservation_cancelled_mail(*, title: str, username: str, reservation_name: str | None, start_at: str | None,
                               end_at: str | None, reason: str | None, terminated_jobs: int | None) -> tuple[str, str]:
    return _subject("자원 예약이 취소되었습니다"), _lines(
        f"{username} 님의 자원 예약이 관리자에 의해 취소되어 자원이 회수되었습니다.",
        "",
        f"신청 제목: {title}",
        f"예약 이름: {reservation_name}" if reservation_name else None,
        f"시작: {start_at}" if start_at else None,
        f"종료: {end_at}" if end_at else None,
        f"취소 사유: {reason}" if reason else None,
        f"이 예약으로 제출된 작업 {terminated_jobs}개가 함께 종료되었습니다." if terminated_jobs else None,
        "",
        "이 예약 이름으로는 더 이상 작업을 제출할 수 없습니다. 필요하면 다시 신청해 주세요.",
    )


def reservation_received_mail(*, title: str, username: str, resource: str | None, start_at: str | None,
                              end_at: str | None) -> tuple[str, str]:
    return _subject("자원 예약 신청이 접수되었습니다"), _lines(
        f"{username} 님의 자원 예약 신청이 접수되었습니다.",
        "",
        f"신청 제목: {title}",
        f"신청 자원: {resource}" if resource else None,
        f"시작: {start_at}" if start_at else None,
        f"종료: {end_at}" if end_at else None,
        "",
        "관리자 검토 후 승인 또는 반려 결과를 이 주소로 다시 안내합니다. 아직 예약이 확정된 것은 아닙니다.",
    )


def signup_received_mail(*, username: str, full_name: str | None) -> tuple[str, str]:
    return _subject("가입 신청이 접수되었습니다"), _lines(
        f"{full_name or username} 님의 가입 신청이 접수되었습니다.",
        "",
        f"신청 아이디: {username}",
        "",
        "관리자 승인 후 로그인할 수 있으며, 결과는 이 주소로 다시 안내합니다.",
    )


def signup_approved_mail(*, username: str, full_name: str | None) -> tuple[str, str]:
    login_url = get_settings().desk_login_url.strip()
    return _subject("가입 신청이 승인되었습니다"), _lines(
        f"{full_name or username} 님의 가입 신청이 승인되었습니다.",
        "",
        f"아이디: {username}",
        "비밀번호: 가입 신청 때 입력한 비밀번호",
        f"로그인: {login_url}" if login_url else None,
    )


def account_deleted_mail(*, username: str, full_name: str | None, reason: str | None) -> tuple[str, str]:
    return _subject("계정이 삭제되었습니다"), _lines(
        f"{full_name or username} 님의 계정이 관리자에 의해 삭제되었습니다.",
        "",
        f"아이디: {username}",
        f"삭제 사유: {reason}" if reason else None,
        "",
        "이 아이디로는 더 이상 로그인하거나 작업을 제출할 수 없습니다.",
    )


def signup_rejected_mail(*, username: str, full_name: str | None, reason: str | None) -> tuple[str, str]:
    return _subject("가입 신청이 반려되었습니다"), _lines(
        f"{full_name or username} 님의 가입 신청이 반려되었습니다.",
        "",
        f"신청 아이디: {username}",
        f"반려 사유: {reason}" if reason else None,
        "",
        "신청 내용은 삭제되었습니다. 필요하면 다시 신청해 주세요.",
    )
