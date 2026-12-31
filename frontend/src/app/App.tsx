import { Navigate, Route, Routes } from "react-router-dom";
import { ProtectedRoute } from "../auth/ProtectedRoute";
import { AppLayout } from "../components/layout/AppLayout";
import { AuditPage } from "../pages/AuditPage";
import { IntegrationDetailPage } from "../pages/IntegrationDetailPage";
import { IntegrationsListPage } from "../pages/IntegrationsListPage";
import { JobsPage } from "../pages/JobsPage";
import { LoginPage } from "../pages/LoginPage";
import { NewIntegrationPage } from "../pages/NewIntegrationPage";
import { OverviewPage } from "../pages/OverviewPage";

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route element={<ProtectedRoute />}>
        <Route element={<AppLayout />}>
          <Route path="/" element={<OverviewPage />} />
          <Route path="/integrations" element={<IntegrationsListPage />} />
          <Route path="/integrations/new" element={<NewIntegrationPage />} />
          <Route path="/integrations/:caseId" element={<IntegrationDetailPage />} />
          <Route path="/jobs" element={<JobsPage />} />
          <Route path="/audit" element={<AuditPage />} />
        </Route>
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

export default App;
