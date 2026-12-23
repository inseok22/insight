export type ReservationRequestStatus =
  | 'PENDING_APPROVAL'
  | 'VALIDATION_FAILED'
  | 'APPLYING_TO_SLURM'
  | 'SLURM_RESERVED'
  | 'SLURM_APPLY_FAILED'
  | 'REJECTED'
  | 'CANCELLED';

export type ValidationStatus = 'OK' | 'WARNING' | 'ERROR';
export type PartitionType = 'GENERAL' | 'BIGMEM' | 'GPU';
// 결과 메일 발송 상태. 아직 보낼 일이 없었으면 null.
export type NotificationStatus = 'SENT' | 'FAILED' | 'SKIPPED';

export interface ReservationAuditLog {
  action: string;
  actor: string;
  message: string;
  createdAt: string;
}

export interface SlurmPayloadPreview {
  name?: string;
  users?: string[];
  partition?: string;
  node_count?: {
    set: boolean;
    number: number;
  };
  tres?: string;
  comment?: string;
  [key: string]: unknown;
}

export interface ResourceReservationRequest {
  id: string;
  externalTicketId: string;
  status: ReservationRequestStatus;
  validationStatus: ValidationStatus;
  validationMessages: string[];
  title: string;
  detail: string;
  requesterUsername: string;
  requesterEmail: string | null;
  partitionType: PartitionType | null;
  slurmPartition: string | null;
  requestedCpuCores: number | null;
  requestedMemoryGb: number | null;
  requestedGpuNodes: number | null;
  sourceSystem?: string | null;
  requestedGpuCount?: number | null;
  requestedDiskGb?: number | null;
  startAt: string | null;
  endAt: string | null;
  durationText: string;
  durationMinutes: number | null;
  slurmReservationName: string | null;
  slurmPayloadPreview: SlurmPayloadPreview | null;
  adminMemo: string | null;
  rejectionReason: string | null;
  approvedBy: string | null;
  approvedAt: string | null;
  rejectedBy: string | null;
  rejectedAt: string | null;
  cancellationReason: string | null;
  cancelledBy: string | null;
  cancelledAt: string | null;
  cancelledJobCount: number | null;
  slurmError: string | null;
  notificationStatus: NotificationStatus | null;
  notificationError: string | null;
  createdAt: string;
  updatedAt: string;
  auditLogs: ReservationAuditLog[];
}

export interface ResourceReservationRequestListResponse {
  generatedAt: string;
  items: ResourceReservationRequest[];
}

export interface ResourceReservationActionResponse {
  success: boolean;
  status: ReservationRequestStatus;
  requestId: string;
  message: string;
  slurmReservationName?: string | null;
  slurmError?: string | null;
  // 취소를 막고 있는(확인이 필요한) 작업 수, 또는 취소하면서 종료한 작업 수.
  activeJobCount?: number | null;
}

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';

function getAuthHeader(): Record<string, string> {
  const token = localStorage.getItem('token');
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export async function fetchResourceReservationRequests(): Promise<ResourceReservationRequestListResponse> {
  const url = `${API_BASE_URL}/api/admin/resource/reservation-requests`;

  const response = await fetch(url, {
    headers: getAuthHeader(),
  });

  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new Error(data?.detail || '자원 예약 요청 정보를 조회하지 못했습니다.');
  }

  return response.json();
}

export async function approveResourceReservationRequest(
  requestId: string,
  adminMemo?: string,
): Promise<ResourceReservationActionResponse> {
  return postReservationAction(`${requestId}/approve`, { adminMemo });
}

export async function rejectResourceReservationRequest(
  requestId: string,
  rejectionReason: string,
): Promise<ResourceReservationActionResponse> {
  return postReservationAction(`${requestId}/reject`, { rejectionReason });
}

export async function retrySlurmReservationRequest(
  requestId: string,
  adminMemo?: string,
): Promise<ResourceReservationActionResponse> {
  return postReservationAction(`${requestId}/retry-slurm`, { adminMemo });
}

// terminateJobs 없이 보냈는데 끝나지 않은 작업이 있으면, 서버는 아무것도 지우지 않고 작업 수만 돌려준다.
export async function cancelResourceReservationRequest(
  requestId: string,
  cancellationReason: string,
  terminateJobs: boolean,
): Promise<ResourceReservationActionResponse> {
  return postReservationAction(`${requestId}/cancel`, { cancellationReason, terminateJobs });
}

export async function resendReservationNotification(requestId: string): Promise<ResourceReservationActionResponse> {
  return postReservationAction(`${requestId}/resend-notification`, {});
}

async function postReservationAction(path: string, body: object): Promise<ResourceReservationActionResponse> {
  const response = await fetch(`${API_BASE_URL}/api/admin/resource/reservation-requests/${path}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...getAuthHeader(),
    },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => null);

  if (!response.ok) {
    throw new Error(data?.detail || '예약 요청 처리 중 오류가 발생했습니다.');
  }

  return data as ResourceReservationActionResponse;
}
