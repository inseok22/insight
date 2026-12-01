import { useState } from 'react';
import { Button, Form, Input, Select, Typography, message } from 'antd';
import { UserOutlined, LockOutlined, TeamOutlined, MailOutlined } from '@ant-design/icons';
import { useSearchParams } from 'react-router-dom';
import { safeRedirectUrl } from '../utils/redirect';

type RegisterFields = {
    username: string;
    password: string;
    confirmPassword: string;
    surname: string;       // 성 (LDAP sn)
    given_name: string;    // 이름 (LDAP cn)
    group_name: string;    // 그룹 (LDAP gidNumber 매핑)
    birth_year: string;
    birth_month: string;
    birth_day: string;
    affiliation: string;
    email: string;
};

// 그룹 목록 (현재는 tslurm만, gidNumber 변환은 백엔드 담당)
const groupOptions = [{ value: 'tslurm', label: 'tslurm' }];

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';

const months = Array.from({ length: 12 }, (_, i) => ({
    value: String(i + 1).padStart(2, '0'),
    label: `${i + 1}월`,
}));

export default function Register() {
    const [loading, setLoading] = useState(false);
    const [messageApi, contextHolder] = message.useMessage();

    // TSlurmDesk에서 넘겨준 redirect URL을 쿼리파라미터에서 읽음
    // 예: /register?redirect=https://tslurmdesk/dex/auth/...
    // redirect가 없거나 http(s)가 아니면(javascript: 등) 기본값으로 Insight 로그인 페이지 사용
    const [searchParams] = useSearchParams();
    const redirectUrl = safeRedirectUrl(searchParams.get('redirect'), window.location.origin);

    const onFinish = async (values: RegisterFields) => {
        // 생년월일 조합: "1990-01-15" 형식으로 만들기
        const birth_date = `${values.birth_year}-${values.birth_month}-${values.birth_day.padStart(2, '0')}`;

        try {
            setLoading(true);

            // 백엔드 /auth/register 호출 (인증 토큰 불필요한 public 엔드포인트)
            const response = await fetch(`${API_BASE_URL}/api/v1/auth/register`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    username: values.username,
                    password: values.password,
                    surname: values.surname,
                    given_name: values.given_name,
                    group_name: values.group_name,
                    email: values.email,
                    birth_date,
                    affiliation: values.affiliation,
                }),
            });

            const data = await response.json();

            if (!response.ok) {
                // 중복 아이디 등 에러 처리
                messageApi.error(data.detail || '가입신청 중 오류가 발생했습니다.');
                return;
            }

            // 가입신청 성공 → 팝업 → TSlurmDesk Dex 로그인 페이지로 이동
            messageApi.success('가입 신청이 완료되었습니다. Desk 등록 대기 상태입니다.');
            setTimeout(() => {
                // 외부 URL(TSlurmDesk)로 이동이므로 navigate 대신 location.href 사용
                window.location.href = redirectUrl;
            }, 1500);

        } catch {
            messageApi.error('서버 연결 중 오류가 발생했습니다.');
        } finally {
            setLoading(false);
        }
    };

    return (
        <div className="auth-screen">
            {contextHolder}
            <div className="auth-card">
                <Typography.Title level={3} style={{ textAlign: 'center', marginBottom: 8, color: 'rgb(18, 25, 35)' }}>
                    TSlurmDesk
                </Typography.Title>
                <Typography.Text type="secondary" style={{ display: 'block', textAlign: 'center', marginBottom: 24 }}>
                    가입신청
                </Typography.Text>

                <Form<RegisterFields>
                    name="register"
                    layout="vertical"
                    onFinish={onFinish}
                    requiredMark="optional"
                    autoComplete="off"
                >
                    {/* 아이디 (LDAP uid → 소문자/숫자/-/_ 만, 소문자로 시작) */}
                    <Form.Item
                        label="아이디"
                        name="username"
                        rules={[
                            { required: true, message: '아이디를 입력해 주세요.' },
                            {
                                pattern: /^[a-z][a-z0-9_-]{2,31}$/,
                                message: '소문자로 시작, 소문자·숫자·-·_ 만, 3~32자 (공백/대문자/한글 불가)',
                            },
                        ]}
                    >
                        <Input size="large" prefix={<UserOutlined />} placeholder="아이디 (예: user1)" allowClear />
                    </Form.Item>

                    {/* 비밀번호 */}
                    <Form.Item
                        label="비밀번호"
                        name="password"
                        rules={[
                            { required: true, message: '비밀번호를 입력해 주세요.' },
                            { min: 8, message: '8자 이상 입력해 주세요.' },
                            { max: 128, message: '128자 이내로 입력해 주세요.' },
                        ]}
                    >
                        <Input.Password size="large" prefix={<LockOutlined />} placeholder="비밀번호" />
                    </Form.Item>

                    {/* 비밀번호 재확인 */}
                    <Form.Item
                        label="비밀번호 재확인"
                        name="confirmPassword"
                        dependencies={['password']}
                        rules={[
                            { required: true, message: '비밀번호를 다시 입력해 주세요.' },
                            ({ getFieldValue }) => ({
                                // 비밀번호를 고치면 dependencies 때문에 이 검사가 다시 돈다.
                                validator: (_, value) => (
                                    !value || value === getFieldValue('password')
                                        ? Promise.resolve()
                                        : Promise.reject(new Error('비밀번호가 일치하지 않습니다.'))
                                ),
                            }),
                        ]}
                    >
                        <Input.Password size="large" prefix={<LockOutlined />} placeholder="비밀번호 재확인" />
                    </Form.Item>

                    {/* 성 / 이름 (LDAP sn / cn) */}
                    <Form.Item label="이름" required>
                        <div style={{ display: 'flex', gap: 8 }}>
                            <Form.Item
                                name="surname"
                                noStyle
                                rules={[{ required: true, message: '성을 입력해 주세요.' }]}
                            >
                                <Input size="large" placeholder="성" style={{ width: 120 }} allowClear />
                            </Form.Item>
                            <Form.Item
                                name="given_name"
                                noStyle
                                rules={[{ required: true, message: '이름을 입력해 주세요.' }]}
                            >
                                <Input size="large" placeholder="이름" style={{ flex: 1 }} allowClear />
                            </Form.Item>
                        </div>
                    </Form.Item>

                    {/* 그룹 (LDAP gidNumber 매핑) */}
                    <Form.Item
                        label="그룹"
                        name="group_name"
                        initialValue="tslurm"
                        rules={[{ required: true, message: '그룹을 선택해 주세요.' }]}
                    >
                        <Select size="large" placeholder="그룹 선택" options={groupOptions} />
                    </Form.Item>

                    {/* 생년월일: 년/월/일 세 개 필드 조합 */}
                    <Form.Item label="생년월일" required>
                        <div style={{ display: 'flex', gap: 8 }}>
                            <Form.Item
                                name="birth_year"
                                noStyle
                                rules={[
                                    { required: true, message: '년도를 입력해 주세요.' },
                                    { pattern: /^\d{4}$/, message: '4자리 숫자로 입력해 주세요.' },
                                ]}
                            >
                                <Input size="large" placeholder="년(4자)" maxLength={4} style={{ width: 110 }} />
                            </Form.Item>
                            <Form.Item
                                name="birth_month"
                                noStyle
                                rules={[{ required: true, message: '월을 선택해 주세요.' }]}
                            >
                                <Select size="large" placeholder="월" style={{ width: 90 }} options={months} />
                            </Form.Item>
                            <Form.Item
                                name="birth_day"
                                noStyle
                                rules={[
                                    { required: true, message: '일을 입력해 주세요.' },
                                    { pattern: /^\d{1,2}$/, message: '숫자로 입력해 주세요.' },
                                ]}
                            >
                                <Input size="large" placeholder="일" maxLength={2} style={{ width: 80 }} />
                            </Form.Item>
                        </div>
                    </Form.Item>

                    {/* 소속 */}
                    <Form.Item
                        label="소속"
                        name="affiliation"
                        rules={[{ required: true, message: '소속을 입력해 주세요.' }]}
                    >
                        <Input size="large" prefix={<TeamOutlined />} placeholder="소속 기관 / 부서" allowClear />
                    </Form.Item>

                    {/* 이메일 */}
                    <Form.Item
                        label="이메일"
                        name="email"
                        rules={[
                            { required: true, message: '이메일을 입력해 주세요.' },
                            { type: 'email', message: '올바른 이메일 형식이 아닙니다.' },
                        ]}
                    >
                        <Input size="large" prefix={<MailOutlined />} placeholder="이메일" allowClear />
                    </Form.Item>

                    <Form.Item style={{ marginTop: 8 }}>
                        <Button type="primary" htmlType="submit" size="large" block loading={loading}>
                            가입신청
                        </Button>
                    </Form.Item>
                </Form>

                {/* 로그인 버튼: redirect URL(TSlurmDesk Dex)로 이동 */}
                <Typography.Text type="secondary" style={{ display: 'block', textAlign: 'center', fontSize: 13 }}>
                    이미 계정이 있으신가요?{' '}
                    <Typography.Link onClick={() => { window.location.href = redirectUrl; }}>
                        로그인
                    </Typography.Link>
                </Typography.Text>
            </div>
        </div>
    );
}
