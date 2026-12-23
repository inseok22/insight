// 쿼리파라미터로 받은 이동 대상 검증.
// http(s) URL(같은 출처 경로 포함)만 허용하고, javascript:/data: 등은 fallback으로 돌린다.
// 반환값은 파싱 결과(href)라서 검증한 값과 브라우저가 실제로 이동하는 값이 항상 같다.
export function safeRedirectUrl(raw: string | null, origin: string, fallback = '/login'): string {
  if (!raw) return fallback;
  try {
    const url = new URL(raw, origin);
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return fallback;
    return url.href;
  } catch {
    return fallback;
  }
}
