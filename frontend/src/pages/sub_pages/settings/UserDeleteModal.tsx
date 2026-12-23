import { useState } from 'react';
import { Alert, Descriptions, Input, Modal, Space, Typography } from 'antd';

export type UserDeleteTarget = {
  id: number;
  username: string;
  fullName: string;
  uidNumber?: number | null;
};

type Props = {
  target: UserDeleteTarget;
  onClose: () => void;
  // 삭제가 끝난 뒤 서버가 돌려준 안내 문구를 넘긴다.
  onDone: (message: string) => void;
  // 로그인이 풀렸을 때.
  onUnauthorized: () => void;
};

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';

// 부모는 대상이 바뀔 때 key 를 바꿔 이 창을 새로 만든다. 그래서 입력값을 따로 비우지 않는다.
export default function UserDeleteModal({ target, onClose, onDone, onUnauthorized }: Props) {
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
      const response = await fetch(`${API_BASE_URL}/api/v1/users/${target.id}/delete`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${localStorage.getItem('token') || ''}`,
        },
        body: JSON.stringify({ reason: trimmed, terminate_jobs: activeJobs !== null }),
      });
      if (response.status === 401 || response.status === 403) {
        onUnauthorized();
        return;
      }
      const data = await response.json();
      if (!response.ok) {
        setErrorText(typeof data.detail === 'string' ? data.detail : '계정을 삭제하지 못했습니다.');
      } else if (data.success) {
        onDone(data.message);
        onClose();
      } else if (data.active_job_count) {
        setActiveJobs(data.active_job_count);
      } else {
        setErrorText(data.message || '계정을 삭제하지 못했습니다.');
      }
    } catch {
      setErrorText('서버 연결을 확인한 후 다시 시도해 주세요.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open
      title="계정 삭제"
      okText={activeJobs !== null ? `작업 ${activeJobs}개 종료하고 삭제` : '계정 삭제'}
      okButtonProps={{ danger: true }}
      cancelText="닫기"
      confirmLoading={saving}
      maskClosable={false}
      onOk={() => { void submit(); }}
      onCancel={onClose}
    >
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Descriptions bordered size="small" column={1}>
          <Descriptions.Item label="이름">{target.fullName || '-'}</Descriptions.Item>
          <Descriptions.Item label="아이디">{target.username}</Descriptions.Item>
          <Descriptions.Item label="UID">{target.uidNumber ?? '-'}</Descriptions.Item>
        </Descriptions>
        <Alert
          type="warning"
          showIcon
          message="삭제하면 되돌릴 수 없습니다."
          description={(
            <>
              Desk 로그인 계정이 지워지고, 이 아이디와 UID는 다시 발급되지 않습니다.
              홈 폴더는 지워지지 않습니다. 사유는 본인에게 메일로 전달됩니다.
            </>
          )}
        />
        {/* 글자 수 표시가 입력칸 아래로 나와 있어 그만큼 자리를 비운다. */}
        <div style={{ paddingBottom: 12 }}>
          <Input.TextArea
            rows={3}
            maxLength={500}
            showCount
            placeholder="삭제 사유 (필수)"
            status={reasonMissing ? 'error' : undefined}
            value={reason}
            onChange={(event) => {
              setReason(event.target.value);
              setReasonMissing(false);
            }}
          />
          {reasonMissing ? <Typography.Text type="danger">삭제 사유를 입력해 주세요.</Typography.Text> : null}
        </div>
        {activeJobs !== null ? (
          <Alert
            type="error"
            showIcon
            message={`이 사용자의 작업 ${activeJobs}개가 아직 끝나지 않았습니다.`}
            description="삭제하면 이 작업들이 강제 종료됩니다."
          />
        ) : null}
        {errorText ? <Alert type="error" showIcon message={errorText} /> : null}
      </Space>
    </Modal>
  );
}
