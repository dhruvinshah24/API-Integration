export class ApiError extends Error {
  public readonly status: number;
  public readonly errorCode: string;
  public readonly detail: string;

  constructor(status: number, detail: string, errorCode = "api_error") {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.errorCode = errorCode;
  }
}

interface ClientConfig {
  getAccessToken: () => string | null;
  getWorkspaceId: () => string | null;
  onUnauthorized: () => void;
}

let clientConfig: ClientConfig = {
  getAccessToken: () => null,
  getWorkspaceId: () => null,
  onUnauthorized: () => {},
};

export function configureApiClient(nextConfig: ClientConfig): void {
  clientConfig = nextConfig;
}

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "";

export function uploadMultipart<T>(
  path: string,
  body: FormData,
  onProgress: (percent: number) => void,
): Promise<{ data: T; deduplicated: boolean }> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", `${API_BASE_URL}${path}`);
    request.responseType = "json";
    request.setRequestHeader("Accept", "application/json");
    const token = clientConfig.getAccessToken();
    if (token) request.setRequestHeader("Authorization", `Bearer ${token}`);
    const workspace = clientConfig.getWorkspaceId();
    if (workspace) request.setRequestHeader("X-Workspace-Id", workspace);
    request.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable && event.total) onProgress(Math.round(event.loaded / event.total * 100));
    });
    request.addEventListener("load", () => {
      if (request.status >= 200 && request.status < 300 && request.response) {
        resolve({
          data: request.response as T,
          deduplicated: request.getResponseHeader("X-Repository-Deduplicated") === "true",
        });
        return;
      }
      if (request.status === 401) clientConfig.onUnauthorized();
      const { detail, code } = extractErrorMessage(request.status, request.response);
      reject(new ApiError(request.status, detail, code));
    });
    request.addEventListener("error", () => reject(new ApiError(0, "Unable to upload the selected folder. Check your connection and retry.", "network_error")));
    request.addEventListener("abort", () => reject(new ApiError(0, "Folder upload was cancelled.", "upload_cancelled")));
    request.send(body);
  });
}

function extractErrorMessage(status: number, payload: unknown): { detail: string; code: string } {
  if (status >= 500) {
    return {
      detail: "A server error occurred. Please try again shortly.",
      code: "internal_error",
    };
  }
  if (payload && typeof payload === "object") {
    const record = payload as Record<string, unknown>;
    const code = typeof record.error_code === "string" ? record.error_code : `http_${status}`;
    if (typeof record.detail === "string" && record.detail.trim()) {
      return { detail: record.detail, code };
    }
    if (Array.isArray(record.detail) && record.detail.length > 0) {
      const messages = record.detail
        .map((item) => {
          if (item && typeof item === "object") {
            const entry = item as Record<string, unknown>;
            const loc = Array.isArray(entry.loc) ? entry.loc.slice(1).join(".") : "";
            const msg = typeof entry.msg === "string" ? entry.msg : "Validation error";
            return loc ? `${loc}: ${msg}` : msg;
          }
          return "Validation error";
        })
        .join("; ");
      return { detail: messages, code: "validation_error" };
    }
  }

  switch (status) {
    case 401:
      return { detail: "Authentication required or session expired.", code: "unauthorized" };
    case 403:
      return { detail: "You do not have permission for this action.", code: "forbidden" };
    case 404:
      return { detail: "The requested resource was not found.", code: "not_found" };
    case 409:
      return { detail: "Action conflicted with the current resource state.", code: "conflict" };
    case 422:
      return { detail: "Please check the submitted input fields.", code: "validation_error" };
    default:
      return { detail: `Request failed with status ${status}.`, code: `http_${status}` };
  }
}

export interface RequestOptions {
  responseType?: "blob";
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  body?: unknown;
  headers?: Record<string, string>;
  skipAuth?: boolean;
  includeWorkspace?: boolean;
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const {
    method = "GET",
    body,
    headers: extraHeaders = {},
    skipAuth = false,
    includeWorkspace = true,
  } = options;

  const headers: Record<string, string> = {
    Accept: "application/json",
    ...extraHeaders,
  };

  const isFormData = typeof FormData !== "undefined" && body instanceof FormData;
  if (body !== undefined && !isFormData) {
    headers["Content-Type"] = "application/json";
  }

  if (!skipAuth) {
    const token = clientConfig.getAccessToken();
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
  }

  if (includeWorkspace) {
    const workspaceId = clientConfig.getWorkspaceId();
    if (workspaceId) {
      headers["X-Workspace-Id"] = workspaceId;
    }
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      method,
      headers,
      body:
        body === undefined
          ? undefined
          : isFormData
            ? (body as FormData)
            : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Unable to reach the backend API. Check that the server is running.", "network_error");
  }

  let parsedBody: unknown = null;
  const contentType = response.headers.get("content-type") ?? "";
  if (contentType.includes("application/json") && (!response.ok || options.responseType !== "blob")) {
    try {
      parsedBody = await response.json();
    } catch {
      parsedBody = null;
    }
  }

  if (!response.ok) {
    if (response.status === 401 && !skipAuth) {
      clientConfig.onUnauthorized();
    }
    const { detail, code } = extractErrorMessage(response.status, parsedBody);
    throw new ApiError(response.status, detail, code);
  }

  if (options.responseType === "blob") return (await response.blob()) as T;
  return parsedBody as T;
}

export async function apiRequestWithHeaders<T>(
  path: string,
  options: RequestOptions = {}
): Promise<{ data: T; headers: Headers }> {
  const {
    method = "GET",
    body,
    headers: extraHeaders = {},
    skipAuth = false,
    includeWorkspace = true,
  } = options;

  const headers: Record<string, string> = {
    Accept: "application/json",
    ...extraHeaders,
  };
  const isFormData = typeof FormData !== "undefined" && body instanceof FormData;
  if (body !== undefined && !isFormData) {
    headers["Content-Type"] = "application/json";
  }
  if (!skipAuth) {
    const token = clientConfig.getAccessToken();
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
  }
  if (includeWorkspace) {
    const workspaceId = clientConfig.getWorkspaceId();
    if (workspaceId) {
      headers["X-Workspace-Id"] = workspaceId;
    }
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      method,
      headers,
      body:
        body === undefined
          ? undefined
          : isFormData
            ? (body as FormData)
            : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Unable to reach the backend API. Check that the server is running.", "network_error");
  }

  let parsedBody: unknown = null;
  const contentType = response.headers.get("content-type") ?? "";
  if (contentType.includes("application/json")) {
    try {
      parsedBody = await response.json();
    } catch {
      parsedBody = null;
    }
  }

  if (!response.ok) {
    if (response.status === 401 && !skipAuth) {
      clientConfig.onUnauthorized();
    }
    const { detail, code } = extractErrorMessage(response.status, parsedBody);
    throw new ApiError(response.status, detail, code);
  }

  return { data: parsedBody as T, headers: response.headers };
}
