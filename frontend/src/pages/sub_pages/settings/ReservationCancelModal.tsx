import { useState } from 'react';
import { Alert, App, Descriptions, Input, Modal, Space, Typography } from 'antd';
import { cancelResourceReservationRequest } from '../../../api/resourceReservationRequestApi';

export type ReservationCancelTarget = {
  requestId: string;
  reservationName: string;
  title: string;
  requesterUsername: string;
};

type Props = {
  target: ReservationCancelTarget;
  onClose: () => void;
  // 취소가 끝난 뒤 목록을 다시 읽게 한다.
  onDone: () => void;
};

// 부모는 대상이 바뀔 때 key 를 바꿔 이 창을 새로 만든다. 그래서 입력값을 따로 비우지 않는다.
export default function ReservationCancelModal({ target, onClose, onDone }: Props) {
  const { message: messageApi } = App.useApp();
  const [reason, setReason] = useState('');
  const [reasonMissing, setReasonMissing] = useState(false);
  const [saving, setSaving] = useState(false);
  // 끝나지 않은 작업 수. 서버가 알려 준 뒤에만 채워지며, 그때부터는 강제 종료 확인 단계다.
  const [activeJobs, setActiveJobs] = useState<number | null>(null);
  const [errorText, setErrorText] = useState<string | null>(null);

  const submit = async () => {
    const trimmed = reason.trim();
    if (!trimmed) {
      setReasonMissing(true);
      return;
    }
    setSaving(true);
    setErrorText(null);
    try {
      const result = await cancelResourceReservationRequest(target.requestId, trimmed, activeJobs !== null);
      if (result.success) {
        if (result.message.includes('실패')) void messageApi.warning(result.message, 8);
        else void messageApi.success(result.message, 5);
        onDone();
        onClose();
      } else if (!result.slurmError && result.activeJobCount) {
        setActiveJobs(result.activeJobCount);
      } else {
        setErrorText([result.message, result.slurmError].filter(Boolean).join(' '));
      }
    } catch (error) {
      setErrorText(error instanceof Error ? error.message : '예약을 취소하지 못했습니다.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open
      title="예약 삭제"
      okText={activeJobs !== null ? `작업 ${activeJobs}개 종료하고 삭제` : '예약 삭제'}
      okButtonProps={{ danger: true }}
      cancelText="닫기"
      confirmLoading={saving}
      maskClosable={false}
      onOk={() => { void submit(); }}
      onCancel={onClose}
    >
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Descriptions bordered size="small" column={1}>
          <Descriptions.Item label="예약명">{target.reservationName}</Descriptions.Item>
          <Descriptions.Item label="제목">{target.title || '-'}</Descriptions.Item>
          <Descriptions.Item label="신청자">{target.requesterUsername || '-'}</Descriptions.Item>
        </Descriptions>
        <Typography.Text type="secondary">
          Slurm 예약을 지워 자원을 회수합니다. 사유는 신청자에게 메일로 전달됩니다.
        </Typography.Text>
        {/* 글자 수 표시가 입력칸 아래로 나와 있어 그만큼 자리를 비운다. */}
        <div style={{ paddingBottom: 12 }}>
          <Input.TextArea
            rows={3}
            maxLength={500}
            showCount
            placeholder="취소 사유 (필수)"
            status={reasonMissing ? 'error' : undefined}
            value={reason}
            onChange={(event) => {
              setReason(event.target.value);
              setReasonMissing(false);
            }}
          />
          {reasonMissing ? <Typography.Text type="danger">취소 사유를 입력해 주세요.</Typography.Text> : null}
        </div>
        {activeJobs !== null ? (
          <Alert
            type="warning"
            showIcon
            message={`이 예약으로 제출된 작업 ${activeJobs}개가 아직 끝나지 않았습니다.`}
            description="삭제하면 이 작업들이 강제 종료되며 되돌릴 수 없습니다."
          />
        ) : null}
        {errorText ? <Alert type="error" showIcon message={errorText} /> : null}
      </Space>
    </Modal>
  );
}
