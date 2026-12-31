import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, apiRequest, configureApiClient } from "../api/client";

describe("apiRequest and ApiError handling", () => {
  const originalFetch = globalThis.fetch;
  const onUnauthorized = vi.fn();

  beforeEach(() => {
    onUnauthorized.mockReset();
    configureApiClient({
      getAccessToken: () => "test-jwt-token",
      getWorkspaceId: () => "ws-123",
      onUnauthorized,
    });
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("attaches Authorization and X-Workspace-Id headers on authenticated requests", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    const data = await apiRequest<{ ok: boolean }>("/api/v1/integrations");
    expect(data.ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    const headers = init.headers as Record<string, string>;
    expect(headers.Authorization).toBe("Bearer test-jwt-token");
    expect(headers["X-Workspace-Id"]).toBe("ws-123");
  });

  it.each([
    [401, { detail: "Invalid or expired token", error_code: "unauthorized" }, "Invalid or expired token", true],
    [403, { detail: "Insufficient workspace role", error_code: "forbidden" }, "Insufficient workspace role", false],
    [404, { detail: "Case not found", error_code: "not_found" }, "Case not found", false],
    [409, { detail: "Transition conflict", error_code: "conflict" }, "Transition conflict", false],
    [
      422,
      { detail: [{ loc: ["body", "title"], msg: "String should have at least 3 characters" }] },
      "title: String should have at least 3 characters",
      false,
    ],
    [500, { detail: "Internal secret stacktrace" }, "A server error occurred. Please try again shortly.", false],
  ])(
    "maps HTTP %s into ApiError cleanly without leaking 500 internals",
    async (status, body, expectedDetail, shouldTriggerUnauthorized) => {
      globalThis.fetch = vi.fn().mockResolvedValue(
        new Response(JSON.stringify(body), {
          status,
          headers: { "Content-Type": "application/json" },
        })
      ) as unknown as typeof fetch;

      await expect(apiRequest("/api/v1/integrations")).rejects.toMatchObject({
        name: "ApiError",
        status,
        detail: expectedDetail,
      } satisfies Partial<ApiError>);

      if (shouldTriggerUnauthorized) {
        expect(onUnauthorized).toHaveBeenCalledTimes(1);
      } else {
        expect(onUnauthorized).not.toHaveBeenCalled();
      }
    }
  );
});
