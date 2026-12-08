import { useCallback, useEffect, useState } from 'react';
import { Button, Descriptions, Divider, Drawer, Form, Input, Space, Table, Typography, message } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useNavigate } from 'react-router-dom';
import { clearAuthStorage } from '../../../utils/auth';
import { PHONE_MESSAGE, PHONE_PATTERN, formatPhone } from '../../../utils/phone';
import { formatKstDateTime } from '../../../utils/time';
import SignupSourceTag from '../../../components/SignupSourceTag';
import { signupSourceFilters } from '../../../utils/signupSource';
import UserDeleteModal from './UserDeleteModal';

type UserRow = {
  id: number;
  username: string;
  surname?: string | null;
  given_name?: string | null;
  full_name?: string | null;
  group_name?: string | null;
  uid_number?: number | null;
  email?: string | null;
  phone?: string | null;
  affiliation?: string | null;
  created_at: string;
  updated_at: string;
  reviewed_at?: string | null;
  reviewed_by?: string | null;
  signup_source?: string | null;
  external_user_id?: string | null;
};

// 관리자가 고칠 수 있는 항목. 아이디·UID·그룹은 백엔드도 받지 않는다.
type ProfileFields = {
  surname: string;
  given_name: string;
  email?: string;
  phone?: string;
  affiliation?: string;
};

type PasswordFields = {
  password: string;
  password_confirm: string;
};

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';
const PROFILE_KEYS = ['surname', 'given_name', 'email', 'phone', 'affiliation'] as const;

function profileValues(user: UserRow): ProfileFields {
  return {
    surname: user.surname ?? '',
    given_name: user.given_name ?? '',
    email: user.email ?? '',
    phone: user.phone ?? '',
    affiliation: user.affiliation ?? '',
  };
}

export default function UserManagementPage() {
  const [messageApi, contextHolder] = message.useMessage();
  const navigate = useNavigate();
  const [profileForm] = Form.useForm<ProfileFields>();
  const [passwordForm] = Form.useForm<PasswordFields>();
  const [searchText, setSearchText] = useState('');
  const [listLoading, setListLoading] = useState(false);
  const [profileSaving, setProfileSaving] = useState(false);
  const [passwordSaving, setPasswordSaving] = useState(false);
  const [rows, setRows] = useState<UserRow[]>([]);
  const [selected, setSelected] = useState<UserRow | null>(null);
  const [deleting, setDeleting] = useState(false);

  // 성공하면 응답 본문을, 실패하면 오류를 화면에 알리고 null 을 돌려준다.
  const request = useCallback(async (path: string, fallback: string, init?: RequestInit) => {
    try {
      const response = await fetch(`${API_BASE_URL}/api/v1/users${path}`, {
        ...init,
        headers: {
          ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
          Authorization: `Bearer ${localStorage.getItem('token') || ''}`,
        },
      });
      if (response.status === 401 || response.status === 403) {
        clearAuthStorage();
        navigate('/login', { replace: true });
        return null;
      }
      const data = await response.json();
      if (!response.ok) {
        messageApi.error(typeof data.detail === 'string' ? data.detail : fallback);
        return null;
      }
      return data;
    } catch {
      messageApi.error('서버 연결을 확인한 후 다시 시도해 주세요.');
      return null;
    }
  }, [messageApi, navigate]);

  const loadList = useCallback(async (q = '') => {
    setListLoading(true);
    const qs = new URLSearchParams({ approval_status: 'approved' });
    if (q.trim()) qs.set('q', q.trim());
    const data = await request(`?${qs.toString()}`, '사용자 목록을 불러오지 못했습니다.');
    if (Array.isArray(data)) setRows(data as UserRow[]);
    setListLoading(false);
  }, [request]);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  const openUser = (user: UserRow) => {
    // 폼 객체는 서랍을 닫아도 앞 사람의 입력값을 쥐고 있고, 그 값이 initialValues 보다 우선한다.
    // 그대로 두면 다른 사용자를 열었을 때 앞 사람의 이름·이메일이 보이고 저장하면 덮어쓰게 된다.
    profileForm.setFieldsValue(profileValues(user));
    passwordForm.resetFields();
    setSelected(user);
  };

  const closeDrawer = () => {
    setDeleting(false);
    setSelected(null);
  };

  // 변경 응답은 LSC 동기화 결과까지 문장으로 담고 있어 그대로 보여 준다.
  const showResult = (text: string) => {
    if (text.includes('실패')) void messageApi.warning(text, 8);
    else void messageApi.success(text);
  };

  const saveProfile = async (values: ProfileFields) => {
    if (!selected) return;
    const before = profileValues(selected);
    const changes: Record<string, string> = {};
    for (const key of PROFILE_KEYS) {
      const value = (values[key] ?? '').trim();
      if (value !== before[key]) changes[key] = value;
    }
    if (Object.keys(changes).length === 0) {
      messageApi.info('변경된 내용이 없습니다.');
      return;
    }
    setProfileSaving(true);
    const result = await request(`/${selected.id}`, '사용자 정보를 변경하지 못했습니다.', {
      method: 'PATCH', body: JSON.stringify(changes),
    });
    if (result) {
      showResult(result.message);
      const fresh = await request(`/${selected.id}`, '변경된 정보를 다시 불러오지 못했습니다.');
      if (fresh) {
        setSelected(fresh as UserRow);
        profileForm.setFieldsValue(profileValues(fresh as UserRow));
      }
      await loadList(searchText);
    }
    setProfileSaving(false);
  };

  const savePassword = async (values: PasswordFields) => {
    if (!selected) return;
    setPasswordSaving(true);
    const result = await request(`/${selected.id}/password`, '비밀번호를 변경하지 못했습니다.', {
      method: 'PUT', body: JSON.stringify(values),
    });
    if (result) {
      showResult(result.message);
      passwordForm.resetFields();
    }
    setPasswordSaving(false);
  };

  const columns: ColumnsType<UserRow> = [
    { title: '이름', dataIndex: 'full_name', key: 'full_name', width: 140, render: (value?: string | null) => value || '-' },
    { title: '아이디', dataIndex: 'username', key: 'username', width: 150 },
    { title: '소속', dataIndex: 'affiliation', key: 'affiliation', width: 180, render: (value?: string | null) => value || '-' },
    {
      title: '신청 경로', key: 'signup_source', width: 120,
      render: (_: unknown, record: UserRow) => <SignupSourceTag origin={record} />,
      ...signupSourceFilters(rows),
    },
    { title: '이메일', dataIndex: 'email', key: 'email', render: (value?: string | null) => value || '-' },
    { title: '연락처', dataIndex: 'phone', key: 'phone', width: 150, render: (value?: string | null) => value || '-' },
    { title: 'UID', dataIndex: 'uid_number', key: 'uid_number', width: 100, render: (value?: number | null) => value ?? '-' },
    { title: '승인일시', dataIndex: 'reviewed_at', key: 'reviewed_at', width: 200, render: (value?: string | null) => formatKstDateTime(value) },
  ];

  return (
    <div>
      {contextHolder}
      <Space style={{ width: '100%', justifyContent: 'space-between', marginBottom: 16 }} align="start">
        <div>
          <Typography.Title level={4} style={{ marginBottom: 4 }}>
            Desk 사용자 관리
          </Typography.Title>
          <Typography.Text type="secondary">
            승인된 사용자입니다. 행을 선택하면 정보와 비밀번호를 변경할 수 있습니다.
          </Typography.Text>
        </div>
        <Space>
          <Input.Search
            placeholder="이름, 아이디 또는 이메일 검색"
            allowClear
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
            onSearch={(value) => { void loadList(value); }}
            style={{ width: 280 }}
          />
          <Button onClick={() => { void loadList(searchText); }}>새로고침</Button>
        </Space>
      </Space>

      <Table<UserRow>
        rowKey="id"
        loading={listLoading}
        columns={columns}
        dataSource={rows}
        scroll={{ x: 1050 }}
        pagination={{ pageSize: 15, showSizeChanger: false, showTotal: (total) => `총 ${total}명` }}
        onRow={(record) => ({ onClick: () => openUser(record), style: { cursor: 'pointer' } })}
      />

      <Drawer
        title={selected ? `${selected.full_name || selected.username} (${selected.username})` : ''}
        open={selected !== null}
        onClose={closeDrawer}
        width={520}
        destroyOnClose
      >
        <Descriptions bordered size="small" column={1}>
          <Descriptions.Item label="아이디">{selected?.username}</Descriptions.Item>
          <Descriptions.Item label="UID">{selected?.uid_number ?? '-'}</Descriptions.Item>
          <Descriptions.Item label="그룹">{selected?.group_name || '-'}</Descriptions.Item>
          <Descriptions.Item label="신청 경로">
            <SignupSourceTag origin={selected} />
            {selected?.external_user_id ? `회원 번호 ${selected.external_user_id}` : ''}
          </Descriptions.Item>
          <Descriptions.Item label="신청일시">{formatKstDateTime(selected?.created_at)}</Descriptions.Item>
          <Descriptions.Item label="승인">
            {formatKstDateTime(selected?.reviewed_at)}{selected?.reviewed_by ? ` · ${selected.reviewed_by}` : ''}
          </Descriptions.Item>
          <Descriptions.Item label="최근 변경">{formatKstDateTime(selected?.updated_at)}</Descriptions.Item>
        </Descriptions>
        <Typography.Paragraph type="secondary" style={{ marginTop: 8 }}>
          아이디, UID, 그룹은 변경할 수 없습니다.
        </Typography.Paragraph>

        <Divider orientation="left">신상정보 변경</Divider>
        <Form<ProfileFields> form={profileForm} layout="vertical" key={selected?.id}
          initialValues={selected ? profileValues(selected) : undefined} onFinish={saveProfile} autoComplete="off">
          <Form.Item label="이름" required style={{ marginBottom: 0 }}>
            <div style={{ display: 'flex', gap: 8 }}>
              <Form.Item name="surname" style={{ width: 140 }}
                rules={[{ required: true, whitespace: true, message: '성을 입력해 주세요.' }, { max: 50, message: '50자 이내로 입력해 주세요.' }]}>
                <Input placeholder="성" />
              </Form.Item>
              <Form.Item name="given_name" style={{ flex: 1 }}
                rules={[{ required: true, whitespace: true, message: '이름을 입력해 주세요.' }, { max: 50, message: '50자 이내로 입력해 주세요.' }]}>
                <Input placeholder="이름" />
              </Form.Item>
            </div>
          </Form.Item>
          <Form.Item label="이메일" name="email"
            rules={[{ type: 'email', message: '올바른 이메일 형식이 아닙니다.' }, { max: 100, message: '100자 이내로 입력해 주세요.' }]}>
            <Input allowClear />
          </Form.Item>
          <Form.Item label="연락처" name="phone" normalize={formatPhone}
            rules={[{ required: true, message: '연락처를 입력해 주세요.' }, { pattern: PHONE_PATTERN, message: PHONE_MESSAGE }]}>
            <Input placeholder="010-0000-0000" maxLength={13} inputMode="numeric" />
          </Form.Item>
          <Form.Item label="소속" name="affiliation" rules={[{ max: 100, message: '100자 이내로 입력해 주세요.' }]}>
            <Input allowClear />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={profileSaving}>정보 저장</Button>
        </Form>

        <Divider orientation="left">비밀번호 변경</Divider>
        <Form<PasswordFields> form={passwordForm} layout="vertical" onFinish={savePassword} autoComplete="off">
          <Form.Item label="새 비밀번호" name="password"
            rules={[
              { required: true, message: '새 비밀번호를 입력해 주세요.' },
              { min: 8, message: '8자 이상 입력해 주세요.' },
              { max: 128, message: '128자 이내로 입력해 주세요.' },
            ]}>
            <Input.Password autoComplete="new-password" />
          </Form.Item>
          <Form.Item label="새 비밀번호 재확인" name="password_confirm" dependencies={['password']}
            rules={[
              { required: true, message: '새 비밀번호를 다시 입력해 주세요.' },
              ({ getFieldValue }) => ({
                // 새 비밀번호를 고치면 dependencies 때문에 이 검사가 다시 돈다.
                validator: (_, value) => (
                  !value || value === getFieldValue('password')
                    ? Promise.resolve()
                    : Promise.reject(new Error('비밀번호가 일치하지 않습니다.'))
                ),
              }),
            ]}>
            <Input.Password autoComplete="new-password" />
          </Form.Item>
          <Button type="primary" danger htmlType="submit" loading={passwordSaving}>비밀번호 변경</Button>
        </Form>

        <Divider orientation="left">계정 삭제</Divider>
        <Typography.Paragraph type="secondary">
          Desk 로그인 계정을 지웁니다. 정리되지 않은 자원 예약이 있으면 삭제할 수 없습니다.
        </Typography.Paragraph>
        <Button danger onClick={() => setDeleting(true)}>계정 삭제</Button>
      </Drawer>

      {selected && deleting ? (
        <UserDeleteModal
          key={selected.id}
          target={{
            id: selected.id, username: selected.username,
            fullName: selected.full_name || '', uidNumber: selected.uid_number,
          }}
          onClose={() => setDeleting(false)}
          onUnauthorized={() => {
            clearAuthStorage();
            navigate('/login', { replace: true });
          }}
          onDone={(text) => {
            if (text.includes('실패')) void messageApi.warning(text, 10);
            else void messageApi.success(text, 8);
            setSelected(null);
            void loadList(searchText);
          }}
        />
      ) : null}
    </div>
  );
}
