"""Delivery profiles. Keep unfinished HPC overview disabled in both profiles."""
from app.core.config import Settings

COMMON = ("gpu", "server")
HPC = ("kubernetes", "network", "job", "power")
# Insight 납품: Kubernetes는 제외하고 Network는 SNMP_URL이 있을 때만 연다.
INSIGHT = ("gpu", "server", "job", "power")
LLM = (
    "vllm", "vllm_observability", "trace", "user_trace",
    # LLM 납품에서는 Kubernetes와 Network를 비활성화한다.
    # "kubernetes",
    # "network",
)
DASHBOARD_FEATURES = {
    "overview_url": "hpc_dashboard", "node_url": "server", "job_url": "job",
    "gpu_url": "gpu", "power_url": "power", "k8s_url": "kubernetes",
    "snmp_url": "network", "vllm_url": "vllm",
    "vllm_observability_url": "vllm_observability", "trace_url": "trace",
    "user_trace_url": "user_trace",
}


def product_config(settings: Settings) -> dict:
    is_llm = settings.product_profile == "llm"
    features = list(COMMON + (LLM if is_llm else HPC))
    # EICN 납품: 자원예약 비활성화 (기존 메뉴/라우트/API feature guard 공통 적용).
    # if settings.resource_reservations_enabled:
    #     features.append("resource_reservations")
    if settings.terminal_enabled:
        features.append("terminal")
    if settings.monitoring_scope == "gpu_llm":
        features = ["gpu", "vllm"]
        is_llm = True
    elif settings.monitoring_scope == "kac":
        # LLM 관측 화면과 GPU/Server를 제공하고 나머지 기능은 직접 접근도 차단한다.
        features = [*LLM, "gpu", "server"]
        is_llm = True
    elif settings.monitoring_scope == "insight":
        # 메뉴·직접 경로·API가 같은 키를 따른다. 터미널은 이 범위에서 제공하지 않는다.
        features = [*INSIGHT]
        if (settings.snmp_url or "").strip():
            features.append("network")
        if settings.signup_enabled:
            features.append("signup")
        if settings.resource_reservations_enabled:
            features.append("resource_reservations")
        is_llm = False
    if settings.demo_chat_enabled:
        features.append("demo_chat")
    return {
        "profile": "llm" if is_llm else "hpc",
        "product_name": "T-LLM Observability" if is_llm else "TSlurm Insight",
        "short_name": "T-LLM" if is_llm else "TSlurm",
        "home_path": "/ops/vllm" if is_llm else
            "/ops/server" if settings.monitoring_scope == "insight" else "/ops/k8s",
        "features": features,
    }
