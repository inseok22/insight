// 가입 신청이 어디로 들어왔는지. signup_source 가 없으면 Desk 화면에서 직접 가입했거나 관리자가 만든 계정이다.
export type SignupOrigin = {
  signup_source?: string | null;
  external_user_id?: string | null;
};

// Desk 웹훅은 예약 요청의 출처를 OOD(또는 TD)로 보낸다.
const SOURCE_LABELS: Record<string, string> = { axportal: 'AX포털', ood: 'Desk', td: 'Desk', desk: 'Desk' };

export function signupSourceLabel(source?: string | null) {
  if (!source) return 'Desk';
  return SOURCE_LABELS[source.toLowerCase()] ?? source;
}

// 목록에서 신청 경로로 걸러 보기 위한 antd 열 설정.
export function signupSourceFilters<T extends SignupOrigin>(rows: T[]) {
  const sources = Array.from(new Set(rows.map((row) => row.signup_source || '')));
  return {
    filters: sources.map((source) => ({ text: signupSourceLabel(source), value: source })),
    onFilter: (value: unknown, row: T) => (row.signup_source || '') === value,
  };
}
