import { useQueryClient } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { fetchCurrentUser, login as apiLogin } from "../api/auth";
import { configureApiClient } from "../api/client";
import type { UserSummary, WorkspaceMembership, WorkspaceRole } from "../types/api";

interface AuthState {
  accessToken: string | null;
  user: UserSummary | null;
  workspaces: WorkspaceMembership[];
  selectedWorkspaceId: string | null;
}

interface AuthContextValue {
  isAuthenticated: boolean;
  user: UserSummary | null;
  workspaces: WorkspaceMembership[];
  selectedWorkspace: WorkspaceMembership | null;
  selectedWorkspaceId: string | null;
  currentRole: WorkspaceRole | null;
  canWrite: boolean;
  login: (email: string, password: string) => Promise<void>;
  logout: () => void;
  selectWorkspace: (workspaceId: string) => void;
  refreshSession: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

const INITIAL_STATE: AuthState = {
  accessToken: null,
  user: null,
  workspaces: [],
  selectedWorkspaceId: null,
};

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  // Access token is intentionally kept in memory only (not localStorage) to reduce XSS exposure.
  const [state, setState] = useState<AuthState>(INITIAL_STATE);
  const stateRef = useRef<AuthState>(state);
  stateRef.current = state;

  const logout = useCallback(() => {
    setState(INITIAL_STATE);
    queryClient.clear();
  }, [queryClient]);

  useEffect(() => {
    configureApiClient({
      getAccessToken: () => stateRef.current.accessToken,
      getWorkspaceId: () => stateRef.current.selectedWorkspaceId,
      onUnauthorized: logout,
    });
  }, [logout]);

  const login = useCallback(
    async (email: string, password: string) => {
      const tokenResp = await apiLogin({ email, password });
      // Temporarily expose token for the immediate /auth/me call.
      stateRef.current = {
        accessToken: tokenResp.access_token,
        user: tokenResp.user,
        workspaces: [],
        selectedWorkspaceId: null,
      };
      const me = await fetchCurrentUser();
      const defaultWorkspaceId = me.workspaces[0]?.workspace_id ?? null;

      setState({
        accessToken: tokenResp.access_token,
        user: me.user,
        workspaces: me.workspaces,
        selectedWorkspaceId: defaultWorkspaceId,
      });
      queryClient.clear();
    },
    [queryClient]
  );

  const selectWorkspace = useCallback(
    (workspaceId: string) => {
      setState((prev) => {
        const exists = prev.workspaces.some((w) => w.workspace_id === workspaceId);
        if (!exists || prev.selectedWorkspaceId === workspaceId) {
          return prev;
        }
        return { ...prev, selectedWorkspaceId: workspaceId };
      });
      // Remove cached workspace-scoped queries so no data leaks across workspaces.
      queryClient.removeQueries({ queryKey: ["integrations"] });
      queryClient.removeQueries({ queryKey: ["integration"] });
      queryClient.removeQueries({ queryKey: ["workflow"] });
      queryClient.removeQueries({ queryKey: ["jobs"] });
      queryClient.removeQueries({ queryKey: ["job"] });
      queryClient.removeQueries({ queryKey: ["audit"] });
    },
    [queryClient]
  );

  const refreshSession = useCallback(async () => {
    if (!stateRef.current.accessToken) {
      return;
    }
    const me = await fetchCurrentUser();
    setState((prev) => {
      const stillValid = me.workspaces.some((w) => w.workspace_id === prev.selectedWorkspaceId);
      return {
        ...prev,
        user: me.user,
        workspaces: me.workspaces,
        selectedWorkspaceId: stillValid
          ? prev.selectedWorkspaceId
          : (me.workspaces[0]?.workspace_id ?? null),
      };
    });
  }, []);

  const selectedWorkspace = useMemo(
    () => state.workspaces.find((w) => w.workspace_id === state.selectedWorkspaceId) ?? null,
    [state.workspaces, state.selectedWorkspaceId]
  );

  const currentRole = selectedWorkspace?.role ?? null;
  const canWrite = currentRole === "admin" || currentRole === "developer";

  const value = useMemo<AuthContextValue>(
    () => ({
      isAuthenticated: Boolean(state.accessToken && state.user),
      user: state.user,
      workspaces: state.workspaces,
      selectedWorkspace,
      selectedWorkspaceId: state.selectedWorkspaceId,
      currentRole,
      canWrite,
      login,
      logout,
      selectWorkspace,
      refreshSession,
    }),
    [
      state.accessToken,
      state.user,
      state.workspaces,
      state.selectedWorkspaceId,
      selectedWorkspace,
      currentRole,
      canWrite,
      login,
      logout,
      selectWorkspace,
      refreshSession,
    ]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider.");
  }
  return ctx;
}
