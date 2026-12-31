import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "../auth/AuthContext";
import { ProtectedRoute } from "../auth/ProtectedRoute";
import { LoginPage } from "../pages/LoginPage";

function TestDashboard() {
  const { user, selectedWorkspaceId, workspaces, selectWorkspace, logout } = useAuth();
  return (
    <div>
      <div data-testid="user-email">{user?.email}</div>
      <div data-testid="active-ws">{selectedWorkspaceId}</div>
      {workspaces.map((ws) => (
        <button key={ws.workspace_id} type="button" onClick={() => selectWorkspace(ws.workspace_id)}>
          Switch {ws.workspace_name}
        </button>
      ))}
      <button type="button" onClick={logout}>
        Sign out
      </button>
    </div>
  );
}

describe("AuthContext, ProtectedRoute, and LoginPage", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    if (typeof window.localStorage?.clear === "function") {
      window.localStorage.clear();
    }
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("redirects unauthenticated users to /login", () => {
    const queryClient = new QueryClient();
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/integrations"]}>
          <AuthProvider>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route element={<ProtectedRoute />}>
                <Route path="/integrations" element={<div>Protected Content</div>} />
              </Route>
            </Routes>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>
    );

    expect(screen.getByRole("button", { name: /sign in/i })).toBeInTheDocument();
    expect(screen.queryByText("Protected Content")).not.toBeInTheDocument();
  });

  it("logs in, keeps token in memory only, clears workspace caches on switch, and logs out", async () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(["integrations", "ws-1"], { items: [], total: 0 });
    const removeSpy = vi.spyOn(queryClient, "removeQueries");

    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/login")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              access_token: "in-memory-jwt",
              token_type: "bearer",
              expires_in: 3600,
              user: {
                id: "u-1",
                email: "dev@example.com",
                full_name: "Dev User",
                is_active: true,
              },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: {
                id: "u-1",
                email: "dev@example.com",
                full_name: "Dev User",
                is_active: true,
              },
              workspaces: [
                {
                  workspace_id: "ws-1",
                  workspace_name: "Alpha",
                  workspace_slug: "alpha",
                  role: "admin",
                },
                {
                  workspace_id: "ws-2",
                  workspace_name: "Beta",
                  workspace_slug: "beta",
                  role: "viewer",
                },
              ],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      return Promise.reject(new Error(`Unexpected fetch: ${url}`));
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/login"]}>
          <AuthProvider>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route element={<ProtectedRoute />}>
                <Route path="/" element={<TestDashboard />} />
              </Route>
            </Routes>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>
    );

    fireEvent.change(screen.getByLabelText(/email/i), { target: { value: "dev@example.com" } });
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "Password123!" } });
    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));

    await waitFor(() => {
      expect(screen.getByTestId("user-email")).toHaveTextContent("dev@example.com");
    });
    expect(screen.getByTestId("active-ws")).toHaveTextContent("ws-1");
    expect(typeof window.localStorage?.length === "number" ? window.localStorage.length : 0).toBe(0);

    fireEvent.click(screen.getByRole("button", { name: "Switch Beta" }));
    expect(screen.getByTestId("active-ws")).toHaveTextContent("ws-2");
    expect(removeSpy).toHaveBeenCalledWith({ queryKey: ["integrations"] });
    expect(removeSpy).toHaveBeenCalledWith({ queryKey: ["jobs"] });

    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /sign in/i })).toBeInTheDocument();
    });
  });
});
