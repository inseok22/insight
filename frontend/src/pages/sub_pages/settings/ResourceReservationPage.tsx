import { Tabs, Typography } from 'antd';
import { useSearchParams } from 'react-router-dom';
import ResourceReservationApprovalTab from './ResourceReservationApprovalTab';
import ResourceReservationLookupTab from './ResourceReservationLookupTab';
import './ResourceReservationPage.css';

export default function ResourceReservationPage() {
  // 알림에서 승인/거절 탭으로 바로 들어올 수 있게 탭을 주소(?tab=)로 정한다.
  const [searchParams, setSearchParams] = useSearchParams();
  const activeTab = searchParams.get('tab') === 'approval' ? 'approval' : 'lookup';

  return (
    <div className="resource-reservation-page">
      <div className="resource-reservation-header">
        <div>
          <Typography.Title level={4} style={{ marginBottom: 4 }}>
            자원 예약 현황
          </Typography.Title>
          <Typography.Text type="secondary">
            Slurm 예약 조회와 외부 예약 요청 승인/거절을 관리합니다.
          </Typography.Text>
        </div>
      </div>

      <Tabs
        activeKey={activeTab}
        onChange={(key) => setSearchParams({ tab: key }, { replace: true })}
        items={[
          {
            key: 'lookup',
            label: '자원 예약 조회',
            children: <ResourceReservationLookupTab />,
          },
          {
            key: 'approval',
            label: '자원 예약 승인/거절',
            children: <ResourceReservationApprovalTab />,
          },
        ]}
      />
    </div>
  );
}
