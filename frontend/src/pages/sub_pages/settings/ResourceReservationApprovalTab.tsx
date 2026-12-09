import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Empty,
  Input,
  Row,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import {
  approveResourceReservationRequest,
  fetchResourceReservationRequests,
  rejectResourceReservationRequest,
  resendReservationNotification,
  retrySlurmReservationRequest,
  type NotificationStatus,
  type PartitionType,
  type ReservationRequestStatus,
  type ResourceReservationRequest,
  type ValidationStatus,
} from '../../../api/resourceReservationRequestApi';
import { formatKstDateTime } from '../../../utils/time';
import ReservationCancelModal, { type ReservationCancelTarget } from './ReservationCancelModal';
import { signupSourceLabel } from '../../../utils/signupSource';
import './ResourceReservationPage.css';

type RequestStatusFilter = ReservationRequestStatus | 'OPEN' | 'ALL';
type PartitionFilter = PartitionType | 'ALL';
type ValidationFilter = ValidationStatus | 'ALL';
type ActionType = 'approve' | 'reject' | 'retry' | 'notify';

const notificationTags: Record<NotificationStatus, { color: string; label: string }> = {
  SENT: { color: 'green', label: '발송 완료' },
  FAILED: { color: 'red', label: '발송 실패' },
  SKIPPED: { color: 'default', label: '보내지 않음' },
};

const statusLabels: Record<ReservationRequestStatus, string> = {
  PENDING_APPROVAL: '승인 대기',
  VALIDATION_FAILED: '검증 실패',
  APPLYING_TO_SLURM: 'Slurm 반영 중',
  SLURM_RESERVED: '예약 완료',
  SLURM_APPLY_FAILED: 'Slurm 반영 실패',
  REJECTED: '거절',
  CANCELLED: '예약 취소',
};

const statusColors: Record<ReservationRequestStatus, string> = {
  PENDING_APPROVAL: 'gold',
  VALIDATION_FAILED: 'red',
  APPLYING_TO_SLURM: 'blue',
  SLURM_RESERVED: 'green',
  SLURM_APPLY_FAILED: 'red',
  REJECTED: 'default',
  CANCELLED: 'volcano',
};

const validationLabels: Record<ValidationStatus, string> = {
  OK: '정상',
  WARNING: '경고',
  ERROR: '오류',
};

const validationColors: Record<ValidationStatus, string> = {
  OK: 'green',
  WARNING: 'gold',
  ERROR: 'red',
};

const partitionLabels: Record<PartitionType, string> = {
  GENERAL: 'General',
  BIGMEM: 'BigMem',
  GPU: 'GPU',
};

function valueOrDash(value?: string | number | null) {
  if (value === null || value === undefined || value === '') return '-';
  return value;
}

function renderStatusTag(status: ReservationRequestStatus) {
  return <Tag color={statusColors[status]}>{statusLabels[status]}</Tag>;
}

function renderValidationTag(status: ValidationStatus) {
  return <Tag color={validationColors[status]}>{validationLabels[status]}</Tag>;
}

// 예약이 만들어졌고 아직 종료 시각이 지나지 않은 요청만 삭제(자원 회수)할 수 있다.
function canCancel(record: ResourceReservationRequest) {
  if (record.status !== 'SLURM_RESERVED' || !record.slurmReservationName) return false;
  return !record.endAt || new Date(record.endAt).getTime() > Date.now();
}

function formatRequestedResource(record: ResourceReservationRequest) {
  const parts = [
    record.requestedCpuCores ? `${record.requestedCpuCores}C` : null,
    record.requestedGpuCount ? `GPU ${record.requestedGpuCount}` : null,
    record.requestedMemoryGb ? `${record.requestedMemoryGb}GB` : null,
    record.requestedDiskGb ? `Disk ${record.requestedDiskGb}GB` : null,
  ].filter(Boolean);
  // 예전 형식(GPU 노드 수만 있는 요청)도 목록에서 알아볼 수 있게 남긴다.
  if (!parts.length && record.requestedGpuNodes !== null) return `GPU Node ${record.requestedGpuNodes}`;
  return parts.length ? parts.join(' / ') : '-';
}

export default function ResourceReservationApprovalTab() {
  const { modal, message: messageApi } = App.useApp();
  const [rows, setRows] = useState<ResourceReservationRequest[]>([]);
  const [loading, setLoading] = useState(false);
  const [actionLoadingKey, setActionLoadingKey] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<RequestStatusFilter>('OPEN');
  const [partitionFilter, setPartitionFilter] = useState<PartitionFilter>('ALL');
  const [validationFilter, setValidationFilter] = useState<ValidationFilter>('ALL');
  const [searchText, setSearchText] = useState('');
  const [lastFetchedAt, setLastFetchedAt] = useState<Date | null>(null);
  const [selectedRequestId, setSelectedRequestId] = useState<string | null>(null);
  const [cancelTarget, setCancelTarget] = useState<ReservationCancelTarget | null>(null);

  const selectedRequest = useMemo(
    () => rows.find((row) => row.id === selectedRequestId) ?? null,
    [rows, selectedRequestId],
  );

  const loadRequests = useCallback(async () => {
    try {
      setLoading(true);
      setErrorMessage(null);
      const response = await fetchResourceReservationRequests();
      setRows(response.items);
      setLastFetchedAt(new Date());
    } catch (error) {
      console.error(error);
      setErrorMessage(error instanceof Error ? error.message : '자원 예약 요청 정보를 조회하지 못했습니다.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadRequests();
  }, [loadRequests]);

  const summary = useMemo(() => ({
    total: rows.length,
    pending: rows.filter((item) => item.status === 'PENDING_APPROVAL').length,
    validationFailed: rows.filter((item) => item.status === 'VALIDATION_FAILED').length,
    slurmFailed: rows.filter((item) => item.status === 'SLURM_APPLY_FAILED').length,
    reserved: rows.filter((item) => item.status === 'SLURM_RESERVED').length,
    rejected: rows.filter((item) => item.status === 'REJECTED').length,
    cancelled: rows.filter((item) => item.status === 'CANCELLED').length,
  }), [rows]);

  const filteredRows = useMemo(() => {
    const keyword = searchText.trim().toLowerCase();

    return rows.filter((item) => {
      if (statusFilter === 'OPEN' && !['PENDING_APPROVAL', 'VALIDATION_FAILED', 'SLURM_APPLY_FAILED'].includes(item.status)) return false;
      if (statusFilter !== 'OPEN' && statusFilter !== 'ALL' && item.status !== statusFilter) return false;
      if (partitionFilter !== 'ALL' && item.partitionType !== partitionFilter) return false;
      if (validationFilter !== 'ALL' && item.validationStatus !== validationFilter) return false;
      if (!keyword) return true;

      return [
        item.externalTicketId,
        item.title,
        item.requesterUsername,
        item.requesterEmail,
        item.slurmReservationName,
      ].some((value) => value?.toLowerCase().includes(keyword));
    });
  }, [partitionFilter, rows, searchText, statusFilter, validationFilter]);

  const resetFilters = () => {
    setStatusFilter('OPEN');
    setPartitionFilter('ALL');
    setValidationFilter('ALL');
    setSearchText('');
  };

  const runAction = async (requestId: string, actionType: ActionType, action: () => Promise<void>) => {
    const key = `${actionType}:${requestId}`;
    try {
      setActionLoadingKey(key);
      setErrorMessage(null);
      await action();
    } catch (error) {
      console.error(error);
      const fallback = '예약 요청 처리 중 오류가 발생했습니다.';
      const messageText = error instanceof Error ? error.message : fallback;
      setErrorMessage(messageText);
      messageApi.error(messageText);
    } finally {
      setActionLoadingKey(null);
    }
  };

  // 처리 결과 문구에는 메일 발송 결과가 함께 온다. 처리는 됐지만 메일이 실패한 경우는 경고로 보여 준다.
  const showDone = (text: string) => {
    if (text.includes('실패')) void messageApi.warning(text, 8);
    else void messageApi.success(text);
  };

  const resendNotification = (record: ResourceReservationRequest) => {
    void runAction(record.id, 'notify', async () => {
      const result = await resendReservationNotification(record.id);
      if (result.success) messageApi.success(result.message);
      else void messageApi.warning(result.message, 8);
      await loadRequests();
    });
  };

  const approveRequest = (record: ResourceReservationRequest) => {
    modal.confirm({
      title: '예약 요청 승인',
      content: (
        <Typography.Text style={{ whiteSpace: 'pre-line' }}>
          {`이 예약 요청을 승인하고 Slurm 예약 생성을 진행하시겠습니까?\n티켓 ID: ${record.externalTicketId}\n제목: ${record.title}`}
        </Typography.Text>
      ),
      okText: '승인',
      cancelText: '취소',
      onOk: () => runAction(record.id, 'approve', async () => {
        const result = await approveResourceReservationRequest(record.id);
        if (result.success) {
          showDone(result.message);
        } else {
          messageApi.error(result.slurmError || result.message);
        }
        await loadRequests();
      }),
    });
  };

  const rejectRequest = (record: ResourceReservationRequest) => {
    const reason = window.prompt('거절 사유를 입력하세요.');
    if (!reason?.trim()) return;
    void runAction(record.id, 'reject', async () => {
      const result = await rejectResourceReservationRequest(record.id, reason.trim());
      showDone(result.message);
      await loadRequests();
    });
  };

  const retrySlurm = (record: ResourceReservationRequest) => {
    modal.confirm({
      title: 'Slurm 반영 재시도',
      content: (
        <Typography.Text style={{ whiteSpace: 'pre-line' }}>
          {`Slurm 예약 생성을 다시 시도하시겠습니까?\n티켓 ID: ${record.externalTicketId}\n제목: ${record.title}`}
        </Typography.Text>
      ),
      okText: '재시도',
      cancelText: '취소',
      onOk: () => runAction(record.id, 'retry', async () => {
        const result = await retrySlurmReservationRequest(record.id);
        if (result.success) {
          showDone(result.message);
        } else {
          messageApi.error(result.slurmError || result.message);
        }
        await loadRequests();
      }),
    });
  };

  const columns: ColumnsType<ResourceReservationRequest> = [
    {
      title: '상태',
      dataIndex: 'status',
      key: 'status',
      width: 140,
      render: (value: ReservationRequestStatus) => renderStatusTag(value),
    },
    {
      title: '검증',
      dataIndex: 'validationStatus',
      key: 'validationStatus',
      width: 100,
      render: (value: ValidationStatus) => renderValidationTag(value),
    },
    {
      title: '티켓',
      dataIndex: 'externalTicketId',
      key: 'externalTicketId',
      width: 100,
    },
    {
      title: '신청 경로',
      dataIndex: 'sourceSystem',
      key: 'sourceSystem',
      width: 100,
      render: (value?: string | null) => <Tag color={signupSourceLabel(value) === 'Desk' ? 'default' : 'blue'}>{signupSourceLabel(value)}</Tag>,
    },
    {
      title: '신청 제목',
      dataIndex: 'title',
      key: 'title',
      width: 190,
    },
    {
      title: '신청자',
      dataIndex: 'requesterUsername',
      key: 'requesterUsername',
      width: 110,
    },
    {
      title: '파티션',
      dataIndex: 'partitionType',
      key: 'partitionType',
      width: 110,
      render: (value: PartitionType | null) => (value ? partitionLabels[value] : '-'),
    },
    {
      title: '시작 시간',
      dataIndex: 'startAt',
      key: 'startAt',
      width: 180,
      render: (value: string | null) => formatKstDateTime(value),
    },
    {
      title: '종료 시간',
      dataIndex: 'endAt',
      key: 'endAt',
      width: 180,
      render: (value: string | null) => formatKstDateTime(value),
    },
    {
      title: '사용 시간',
      dataIndex: 'durationText',
      key: 'durationText',
      width: 100,
    },
    {
      title: '요청 자원',
      key: 'resource',
      width: 140,
      render: (_, record) => formatRequestedResource(record),
    },
    {
      title: '접수 시간',
      dataIndex: 'createdAt',
      key: 'createdAt',
      width: 180,
      render: (value: string) => formatKstDateTime(value),
    },
    {
      title: '관리',
      key: 'actions',
      width: 230,
      fixed: 'right',
      render: (_, record) => (
        <Space size={6}>
          <Button
            size="small"
            onClick={(event) => {
              event.stopPropagation();
              setSelectedRequestId(record.id);
            }}
          >
            상세
          </Button>
          {record.status === 'PENDING_APPROVAL' && record.validationStatus !== 'ERROR' ? (
            <Button
              size="small"
              type="primary"
              disabled={actionLoadingKey !== null}
              loading={actionLoadingKey === `approve:${record.id}`}
              onClick={(event) => {
                event.stopPropagation();
                approveRequest(record);
              }}
            >
              승인
            </Button>
          ) : null}
          {['PENDING_APPROVAL', 'VALIDATION_FAILED', 'SLURM_APPLY_FAILED'].includes(record.status) ? (
            <Button
              danger
              size="small"
              disabled={actionLoadingKey !== null}
              loading={actionLoadingKey === `reject:${record.id}`}
              onClick={(event) => {
                event.stopPropagation();
                rejectRequest(record);
              }}
            >
              거절
            </Button>
          ) : null}
          {record.status === 'SLURM_APPLY_FAILED' ? (
            <Button
              size="small"
              disabled={actionLoadingKey !== null}
              loading={actionLoadingKey === `retry:${record.id}`}
              onClick={(event) => {
                event.stopPropagation();
                retrySlurm(record);
              }}
            >
              재시도
            </Button>
          ) : null}
          {canCancel(record) ? (
            <Button
              danger
              size="small"
              disabled={actionLoadingKey !== null}
              onClick={(event) => {
                event.stopPropagation();
                setCancelTarget({
                  requestId: record.id,
                  reservationName: record.slurmReservationName ?? '',
                  title: record.title,
                  requesterUsername: record.requesterUsername,
                });
              }}
            >
              예약 삭제
            </Button>
          ) : null}
        </Space>
      ),
    },
  ];

  return (
    <div className="resource-reservation-page">
      <div className="resource-reservation-toolbar">
        <Typography.Text type="secondary">
          외부 TSlurmDesk에서 접수된 예약 요청을 확인합니다.
        </Typography.Text>
        <Space wrap>
          <Typography.Text type="secondary">
            마지막 조회: {formatKstDateTime(lastFetchedAt, { seconds: true })}
          </Typography.Text>
          <Button
            loading={loading}
            onClick={() => { void loadRequests(); }}
          >
            {loading ? '조회 중...' : '다시조회'}
          </Button>
        </Space>
      </div>

      {errorMessage ? (
        <Alert type="error" showIcon message={errorMessage} />
      ) : null}

      <Row gutter={[12, 12]} className="resource-reservation-summary">
        <Col xs={12} sm={8} lg={4}>
          <Card className="resource-reservation-summary-card">
            <Typography.Text type="secondary">전체 요청</Typography.Text>
            <span className="resource-reservation-summary-value">{summary.total}</span>
          </Card>
        </Col>
        <Col xs={12} sm={8} lg={4}>
          <Card className="resource-reservation-summary-card">
            <Typography.Text type="secondary">승인 대기</Typography.Text>
            <span className="resource-reservation-summary-value">{summary.pending}</span>
          </Card>
        </Col>
        <Col xs={12} sm={8} lg={4}>
          <Card className="resource-reservation-summary-card">
            <Typography.Text type="secondary">검증 실패</Typography.Text>
            <span className="resource-reservation-summary-value">{summary.validationFailed}</span>
          </Card>
        </Col>
        <Col xs={12} sm={8} lg={4}>
          <Card className="resource-reservation-summary-card">
            <Typography.Text type="secondary">Slurm 실패</Typography.Text>
            <span className="resource-reservation-summary-value">{summary.slurmFailed}</span>
          </Card>
        </Col>
        <Col xs={12} sm={8} lg={4}>
          <Card className="resource-reservation-summary-card">
            <Typography.Text type="secondary">예약 완료</Typography.Text>
            <span className="resource-reservation-summary-value">{summary.reserved}</span>
          </Card>
        </Col>
        <Col xs={12} sm={8} lg={4}>
          <Card className="resource-reservation-summary-card">
            <Typography.Text type="secondary">거절 / 취소</Typography.Text>
            <span className="resource-reservation-summary-value">{summary.rejected} / {summary.cancelled}</span>
          </Card>
        </Col>
      </Row>

      <Card>
        <div className="resource-reservation-filters">
          <Select<RequestStatusFilter>
            className="resource-reservation-filter-select"
            value={statusFilter}
            onChange={setStatusFilter}
            options={[
              { value: 'OPEN', label: '처리 대기' },
              { value: 'ALL', label: '상태 전체' },
              { value: 'PENDING_APPROVAL', label: '승인 대기' },
              { value: 'VALIDATION_FAILED', label: '검증 실패' },
              { value: 'APPLYING_TO_SLURM', label: 'Slurm 반영 중' },
              { value: 'SLURM_RESERVED', label: '예약 완료' },
              { value: 'SLURM_APPLY_FAILED', label: 'Slurm 반영 실패' },
              { value: 'REJECTED', label: '거절' },
              { value: 'CANCELLED', label: '예약 취소' },
            ]}
          />
          <Select<PartitionFilter>
            className="resource-reservation-filter-select"
            value={partitionFilter}
            onChange={setPartitionFilter}
            options={[
              { value: 'ALL', label: '파티션 전체' },
              { value: 'GENERAL', label: 'General' },
              { value: 'BIGMEM', label: 'BigMem' },
              { value: 'GPU', label: 'GPU' },
            ]}
          />
          <Select<ValidationFilter>
            className="resource-reservation-filter-select"
            value={validationFilter}
            onChange={setValidationFilter}
            options={[
              { value: 'ALL', label: '검증 전체' },
              { value: 'OK', label: '정상' },
              { value: 'WARNING', label: '경고' },
              { value: 'ERROR', label: '오류' },
            ]}
          />
          <Input
            className="resource-reservation-search"
            allowClear
            placeholder="티켓 ID, 제목, 신청자, 이메일, Slurm 예약명 검색"
            value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
          />
          <Button onClick={resetFilters}>초기화</Button>
        </div>
      </Card>

      <div className="resource-reservation-table-wrap">
        <Table<ResourceReservationRequest>
          rowKey="id"
          loading={loading}
          columns={columns}
          dataSource={filteredRows}
          pagination={{ pageSize: 10, showSizeChanger: false }}
          scroll={{ x: 1800 }}
          locale={{ emptyText: <Empty description="조건에 맞는 예약 요청이 없습니다." /> }}
          onRow={(record) => ({
            onClick: () => setSelectedRequestId(record.id),
            style: { cursor: 'pointer' },
          })}
        />
      </div>

      <Drawer
        title="자원 예약 요청 상세"
        open={selectedRequest !== null}
        onClose={() => setSelectedRequestId(null)}
        width={780}
      >
        {selectedRequest ? (
          <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <Descriptions title="기본 정보" bordered size="small" column={1}>
              <Descriptions.Item label="요청 ID">{selectedRequest.id}</Descriptions.Item>
              <Descriptions.Item label="외부 티켓 ID">{selectedRequest.externalTicketId}</Descriptions.Item>
              <Descriptions.Item label="상태">{renderStatusTag(selectedRequest.status)}</Descriptions.Item>
              <Descriptions.Item label="검증 상태">{renderValidationTag(selectedRequest.validationStatus)}</Descriptions.Item>
              <Descriptions.Item label="신청 제목">{selectedRequest.title}</Descriptions.Item>
              <Descriptions.Item label="신청자">{selectedRequest.requesterUsername}</Descriptions.Item>
              <Descriptions.Item label="이메일">{selectedRequest.requesterEmail}</Descriptions.Item>
              <Descriptions.Item label="접수 시간">{formatKstDateTime(selectedRequest.createdAt)}</Descriptions.Item>
              <Descriptions.Item label="수정 시간">{formatKstDateTime(selectedRequest.updatedAt)}</Descriptions.Item>
            </Descriptions>

            <Descriptions title="요청 자원 정보" bordered size="small" column={1}>
              <Descriptions.Item label="파티션">
                {selectedRequest.partitionType ? partitionLabels[selectedRequest.partitionType] : '-'}
              </Descriptions.Item>
              <Descriptions.Item label="Slurm partition">{valueOrDash(selectedRequest.slurmPartition)}</Descriptions.Item>
              <Descriptions.Item label="CPU">{valueOrDash(selectedRequest.requestedCpuCores)}</Descriptions.Item>
              <Descriptions.Item label="Memory">
                {selectedRequest.requestedMemoryGb !== null ? `${selectedRequest.requestedMemoryGb}GB` : '-'}
              </Descriptions.Item>
              <Descriptions.Item label="GPU">{valueOrDash(selectedRequest.requestedGpuCount)}</Descriptions.Item>
              <Descriptions.Item label="Disk">
                {selectedRequest.requestedDiskGb ? `${selectedRequest.requestedDiskGb}GB` : '-'}
              </Descriptions.Item>
              <Descriptions.Item label="시작 시간">{formatKstDateTime(selectedRequest.startAt)}</Descriptions.Item>
              <Descriptions.Item label="종료 시간">{formatKstDateTime(selectedRequest.endAt)}</Descriptions.Item>
              <Descriptions.Item label="사용 시간">{selectedRequest.durationText}</Descriptions.Item>
            </Descriptions>

            <Descriptions title="검증 결과" bordered size="small" column={1}>
              <Descriptions.Item label="메시지">
                <ul className="resource-reservation-detail-list">
                  {selectedRequest.validationMessages.map((message) => (
                    <li key={message}>{message}</li>
                  ))}
                </ul>
              </Descriptions.Item>
            </Descriptions>

            <Descriptions title="승인/거절/취소 정보" bordered size="small" column={1}>
              <Descriptions.Item label="승인자">{valueOrDash(selectedRequest.approvedBy)}</Descriptions.Item>
              <Descriptions.Item label="승인 시간">{formatKstDateTime(selectedRequest.approvedAt)}</Descriptions.Item>
              <Descriptions.Item label="거절자">{valueOrDash(selectedRequest.rejectedBy)}</Descriptions.Item>
              <Descriptions.Item label="거절 시간">{formatKstDateTime(selectedRequest.rejectedAt)}</Descriptions.Item>
              <Descriptions.Item label="거절 사유">{valueOrDash(selectedRequest.rejectionReason)}</Descriptions.Item>
              <Descriptions.Item label="취소자">{valueOrDash(selectedRequest.cancelledBy)}</Descriptions.Item>
              <Descriptions.Item label="취소 시간">{formatKstDateTime(selectedRequest.cancelledAt)}</Descriptions.Item>
              <Descriptions.Item label="취소 사유">{valueOrDash(selectedRequest.cancellationReason)}</Descriptions.Item>
              <Descriptions.Item label="함께 종료한 작업">
                {selectedRequest.cancelledAt ? `${selectedRequest.cancelledJobCount ?? 0}개` : '-'}
              </Descriptions.Item>
              <Descriptions.Item label="관리자 메모">{valueOrDash(selectedRequest.adminMemo)}</Descriptions.Item>
              <Descriptions.Item label="결과 메일">
                <Space wrap>
                  {selectedRequest.notificationStatus ? (
                    <Tag color={notificationTags[selectedRequest.notificationStatus].color}>
                      {notificationTags[selectedRequest.notificationStatus].label}
                    </Tag>
                  ) : '-'}
                  {selectedRequest.notificationError ? (
                    <Typography.Text type="secondary">{selectedRequest.notificationError}</Typography.Text>
                  ) : null}
                  {['SLURM_RESERVED', 'REJECTED', 'CANCELLED'].includes(selectedRequest.status) ? (
                    <Button
                      size="small"
                      disabled={actionLoadingKey !== null}
                      loading={actionLoadingKey === `notify:${selectedRequest.id}`}
                      onClick={() => resendNotification(selectedRequest)}
                    >
                      {selectedRequest.notificationStatus === 'SENT' ? '다시 보내기' : '메일 보내기'}
                    </Button>
                  ) : null}
                </Space>
              </Descriptions.Item>
            </Descriptions>

            <Descriptions title="Slurm 생성 예정 정보" bordered size="small" column={1}>
              <Descriptions.Item label="slurmReservationName">
                {valueOrDash(selectedRequest.slurmReservationName)}
              </Descriptions.Item>
              <Descriptions.Item label="slurmPayloadPreview">
                <pre className="resource-reservation-json-preview">
                  {selectedRequest.slurmPayloadPreview
                    ? JSON.stringify(selectedRequest.slurmPayloadPreview, null, 2)
                    : '-'}
                </pre>
              </Descriptions.Item>
              <Descriptions.Item label="slurmError">{valueOrDash(selectedRequest.slurmError)}</Descriptions.Item>
            </Descriptions>

            <Descriptions title="처리 이력" bordered size="small" column={1}>
              <Descriptions.Item label="auditLogs">
                <div className="resource-reservation-audit-list">
                  {selectedRequest.auditLogs.map((log) => (
                    <div key={`${log.action}-${log.createdAt}`}>
                      <Typography.Text strong>{formatKstDateTime(log.createdAt)}</Typography.Text>
                      <Typography.Text>{` | ${log.action} | ${log.actor} | ${log.message}`}</Typography.Text>
                    </div>
                  ))}
                </div>
              </Descriptions.Item>
            </Descriptions>
          </Space>
        ) : null}
      </Drawer>

      {cancelTarget ? (
        <ReservationCancelModal
          key={cancelTarget.requestId}
          target={cancelTarget}
          onClose={() => setCancelTarget(null)}
          onDone={() => { void loadRequests(); }}
        />
      ) : null}
    </div>
  );
}
