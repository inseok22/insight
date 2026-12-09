// 연락처는 휴대폰 번호만 받는다. 백엔드도 같은 모양(010-0000-0000)만 받는다.
export const PHONE_PATTERN = /^010-\d{4}-\d{4}$/;
export const PHONE_MESSAGE = '010-0000-0000 형식으로 입력해 주세요.';

// 숫자만 쳐도, 붙여넣어도 010-1234-5678 모양으로 정리한다.
export function formatPhone(value: string | null | undefined): string {
  const digits = (value ?? '').replace(/\D/g, '').slice(0, 11);
  if (digits.length <= 3) return digits;
  if (digits.length <= 7) return `${digits.slice(0, 3)}-${digits.slice(3)}`;
  return `${digits.slice(0, 3)}-${digits.slice(3, 7)}-${digits.slice(7)}`;
}
