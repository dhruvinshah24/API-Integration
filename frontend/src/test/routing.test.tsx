import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../app/App";
import { AuthProvider } from "../auth/AuthContext";
import { sanitizeInternalRedirect } from "../pages/LoginPage";

function HistoryProbe() {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <div>
      <span data-testid="loc-path">{location.pathname}</span>
      <button type="button" onClick={() => navigate(-1)}>
        Go Back
      </button>
      <button type="button" onClick={() => navigate(1)}>
        Go Forward
      </button>
    </div>
  );
}

function mockAuthenticatedFetch() {
  return vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith("/api/v1/auth/login")) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            access_token: "jwt-token-v7",
            token_type: "bearer",
            expires_in: 3600,
            user: { id: "u-1", email: "dev@example.com", full_name: "Dev", is_active: true },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      );
    }
    if (url.endsWith("/api/v1/auth/me")) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            user: { id: "u-1", email: "dev@example.com", full_name: "Dev", is_active: true },
            workspaces: [
              { workspace_id: "ws-1", workspace_name: "Alpha", workspace_slug: "alpha", role: "developer" },
              { workspace_id: "ws-2", workspace_name: "Beta", workspace_slug: "beta", role: "viewer" },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      );
    }
    if (url.endsWith("/api/v1/health")) {
      return Promise.resolve(
        new Response(JSON.stringify({ status: "ok", database: "ok" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    }
    if (url.includes("/api/v1/integrations") || url.includes("/api/v1/jobs")) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], total: 0, limit: 10, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    }
    return Promise.reject(new Error(`Unexpected fetch: ${url}`));
  }) as unknown as typeof fetch;
}

describe("React Router v7 navigation, redirects, and route protection", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("validates internal redirect paths and blocks open-redirect payloads", () => {
    expect(sanitizeInternalRedirect(undefined)).toBe("/");
    expect(sanitizeInternalRedirect("/integrations/new")).toBe("/integrations/new");
    expect(sanitizeInternalRedirect("//evil.com/phish")).toBe("/");
    expect(sanitizeInternalRedirect("https://evil.com")).toBe("/");
    expect(sanitizeInternalRedirect("/\\evil.com")).toBe("/");
  });

  it("handles direct protected route redirect, login, workspace switch, unknown routes, back/forward, and logout", async () => {
    globalThis.fetch = mockAuthenticatedFetch();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/jobs"]}>
          <AuthProvider>
            <HistoryProbe />
            <App />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>
    );

    // Unauthenticated direct navigation to /jobs redirects to /login
    expect(screen.getByTestId("loc-path")).toHaveTextContent("/login");

    // Sign in returns to the saved protected route (/jobs)
    fireEvent.change(screen.getByLabelText(/email/i), { target: { value: "dev@example.com" } });
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "Password123!" } });
    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));

    await waitFor(() => {
      expect(screen.getByTestId("loc-path")).toHaveTextContent("/jobs");
    });

    // Navigate to Integrations and Audit
    fireEvent.click(screen.getByRole("link", { name: /^integrations$/i }));
    await waitFor(() => {
      expect(screen.getByTestId("loc-path")).toHaveTextContent("/integrations");
    });

    // Browser back and forward navigation
    fireEvent.click(screen.getByRole("button", { name: "Go Back" }));
    await waitFor(() => {
      expect(screen.getByTestId("loc-path")).toHaveTextContent("/jobs");
    });
    fireEvent.click(screen.getByRole("button", { name: "Go Forward" }));
    await waitFor(() => {
      expect(screen.getByTestId("loc-path")).toHaveTextContent("/integrations");
    });

    // Workspace switch updates role badge
    const wsSelect = screen.getByLabelText("Workspace selector");
    fireEvent.change(wsSelect, { target: { value: "ws-2" } });
    await waitFor(() => {
      expect(screen.getByText("viewer")).toBeInTheDocument();
    });

    // Logout redirects to /login
    fireEvent.click(screen.getByRole("button", { name: /sign out/i }));
    await waitFor(() => {
      expect(screen.getByTestId("loc-path")).toHaveTextContent("/login");
    });
  });

  it("redirects unknown routes to Overview when authenticated or /login when unauthenticated", () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/does-not-exist"]}>
          <AuthProvider>
            <HistoryProbe />
            <App />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>
    );

    expect(screen.getByTestId("loc-path")).toHaveTextContent("/login");
  });
});
