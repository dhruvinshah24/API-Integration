import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  ChevronsUpDown,
  GitBranch,
  LayoutDashboard,
  LogOut,
  Menu,
  PlaySquare,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { fetchHealth } from "../../api/health";
import { useAuth } from "../../auth/AuthContext";
import { StatusBadge } from "../ui/StatusBadge";

const NAV_ITEMS = [
  { to: "/", label: "Overview", icon: LayoutDashboard, end: true },
  { to: "/integrations", label: "Integrations", icon: GitBranch, end: false },
  { to: "/jobs", label: "Jobs", icon: PlaySquare, end: false },
  { to: "/audit", label: "Activity / Audit", icon: Activity, end: false },
];

export function AppLayout() {
  const { user, workspaces, selectedWorkspaceId, currentRole, selectWorkspace, logout } = useAuth();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const mainColumn = useRef<HTMLDivElement>(null);
  const section = NAV_ITEMS.find(({ to, end }) => end ? pathname === to : pathname.startsWith(to));
  const caseRoute = pathname.startsWith("/integrations/");

  const healthQuery = useQuery({
    queryKey: ["health"],
    queryFn: fetchHealth,
    refetchInterval: 30_000,
    retry: false,
  });

  const handleLogout = () => {
    logout();
    navigate("/login", { replace: true });
  };

  const closeNavigation = () => {
    if (mainColumn.current) mainColumn.current.inert = false;
    setSidebarOpen(false);
    menuButton.current?.focus();
  };

  useEffect(() => {
    if (mainColumn.current) mainColumn.current.inert = sidebarOpen;
    if (sidebarOpen) closeButton.current?.focus();
  }, [sidebarOpen]);

  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const desktop = window.matchMedia("(min-width: 961px)");
    const closeOnDesktop = (event: MediaQueryListEvent) => {
      if (event.matches) setSidebarOpen(false);
    };
    desktop.addEventListener("change", closeOnDesktop);
    return () => desktop.removeEventListener("change", closeOnDesktop);
  }, []);

  return (
    <div className="app-shell" onKeyDown={(event) => {
      if (sidebarOpen && event.key === "Escape") closeNavigation();
    }}>
      <a className="skip-navigation" href="#main-content">Skip to main content</a>
      <aside className={`sidebar ${sidebarOpen ? "open" : ""}`} aria-label="Main navigation">
        <div className="sidebar-brand">
          <div className="brand-mark" aria-hidden="true">
            <GitBranch size={20} />
          </div>
          <div>
            <div className="brand-title">Integration</div>
            <div className="brand-subtitle">Engineering Platform</div>
          </div>
          <button
            ref={closeButton}
            type="button"
            className="btn btn-sm mobile-menu-btn"
            style={{ marginLeft: "auto" }}
            aria-label="Close navigation menu"
            onClick={closeNavigation}
          >
            <X size={15} />
          </button>
        </div>

        <div className="workspace-switch">
          <label htmlFor="workspace-selector">Workspace</label>
          <div className="workspace-select-shell">
            <select
              id="workspace-selector"
              aria-label="Workspace selector"
              value={selectedWorkspaceId ?? ""}
              onChange={(e) => selectWorkspace(e.target.value)}
              disabled={workspaces.length === 0}
            >
              {workspaces.length === 0 && <option value="">No workspaces</option>}
              {workspaces.map((ws) => (
                <option key={ws.workspace_id} value={ws.workspace_id}>
                  {ws.workspace_name} ({ws.role})
                </option>
              ))}
            </select>
            <ChevronsUpDown size={14} aria-hidden="true" />
          </div>
        </div>

        <nav id="workspace-navigation" className="nav-list" aria-label="Workspace">
          {NAV_ITEMS.map(({ to, label, icon: Icon, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
              onClick={() => setSidebarOpen(false)}
            >
              <Icon size={16} aria-hidden="true" />
              <span>{label}</span>
            </NavLink>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
            <span>API Health</span>
            {healthQuery.isLoading ? (
              <span className="badge">checking</span>
            ) : healthQuery.isError ? (
              <StatusBadge status="degraded" />
            ) : (
              <StatusBadge status={healthQuery.data?.status ?? "unavailable"} />
            )}
          </div>
        </div>
      </aside>
      {sidebarOpen && <button className="navigation-backdrop" tabIndex={-1}
        aria-label="Dismiss navigation" onClick={closeNavigation} />}

      <div className="main-column" ref={mainColumn}>
        <header className="topbar">
          <div className="topbar-left">
            <button
              ref={menuButton}
              type="button"
              className="btn btn-sm mobile-menu-btn"
              aria-label="Open navigation menu"
              aria-controls="workspace-navigation"
              aria-expanded={sidebarOpen}
              onClick={() => setSidebarOpen(true)}
            >
              <Menu size={16} />
            </button>
            <nav className="workspace-breadcrumbs" aria-label="Breadcrumb">
              {caseRoute ? (
                <><span>Integrations</span><span aria-hidden="true">/</span>
                  <span aria-current="page">{pathname.endsWith("/new") ? "New integration" : "Case detail"}</span></>
              ) : <span aria-current="page">{section?.label ?? "Workspace"}</span>}
            </nav>
          </div>

          <div className="topbar-right">
            <div className="workspace-user">
              <span className="workspace-avatar" aria-hidden="true">{user?.full_name.slice(0, 1)}</span>
              <div><strong>{user?.full_name}</strong><div>{currentRole}</div></div>
            </div>
            <button type="button" className="btn btn-sm" onClick={handleLogout}>
              <LogOut size={14} aria-hidden="true" />
              <span>Sign out</span>
            </button>
          </div>
        </header>

        <main id="main-content" className="content-area" tabIndex={-1}>
          <Outlet />
        </main>
      </div>
    </div>
  );
}
