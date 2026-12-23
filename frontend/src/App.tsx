import type { ReactNode } from 'react';
import { Routes, Route, Navigate } from 'react-router-dom';
import PrivateRoute from './components/PrivateRoute';
import FeatureRoute from './components/FeatureRoute';
import Login from './pages/Login';
import Layout from './pages/Layout';
import Terminal from './pages/sub_pages/Terminal';
import Settings from './pages/sub_pages/Settings';
import ResourceReservationPage from './pages/sub_pages/settings/ResourceReservationPage';
import AdminUserCreatePage from './pages/sub_pages/settings/AdminUserCreatePage';
import UserManagementPage from './pages/sub_pages/settings/UserManagementPage';
import Register from './pages/Register';
import NotFoundInDashboard from './pages/error/NotFoundInDashboard';
import { monitoringPages } from './config/monitoring';
import { useProduct } from './config/product';

function ProductHome() {
    const { home_path } = useProduct();
    return <Navigate to={home_path} replace />;
}

// 가입신청·승인 화면은 signup 기능이 켜진 납품 구성에서만 열고, 그 외에는 없는 경로로 취급한다.
function SignupOnly({ children }: { children: ReactNode }) {
    return useProduct().features.includes('signup') ? children : <NotFoundInDashboard />;
}

export default function App() {
    return (
        <Routes>
            <Route path="/" element={<Navigate to="/login" replace />} />
            <Route path="/login" element={<Login />} />
            <Route path="/register" element={<SignupOnly><Register /></SignupOnly>} />
            <Route element={<PrivateRoute />}>
                <Route path="/ops" element={<Layout />}>
                    <Route index element={<ProductHome />} />
                    {/* Direct URL only; account creation also requires active-admin API authentication. */}
                    <Route path="admin-users/new" element={<AdminUserCreatePage />} />
                    {monitoringPages.map(({ path, feature, component: Page }) => (
                        <Route key={path} path={path} element={<FeatureRoute feature={feature}><Page /></FeatureRoute>} />
                    ))}
                    <Route path="terminal">
                        <Route index element={<FeatureRoute feature="terminal"><Navigate to="master" replace /></FeatureRoute>} />
                        <Route path=":target" element={<FeatureRoute feature="terminal"><Terminal /></FeatureRoute>} />
                    </Route>
                    <Route path="settings" element={<SignupOnly><Settings /></SignupOnly>} />
                    <Route path="users" element={<SignupOnly><UserManagementPage /></SignupOnly>} />
                    <Route path="resource-reservations" element={<FeatureRoute feature="resource_reservations"><ResourceReservationPage /></FeatureRoute>} />
                    <Route path="*" element={<NotFoundInDashboard />} />
                </Route>
            </Route>
            <Route path="*" element={<NotFoundInDashboard />} />
        </Routes>
    );
}
