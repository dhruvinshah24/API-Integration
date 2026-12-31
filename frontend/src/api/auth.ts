import { apiRequest } from "./client";
import type { CurrentUserResponse, LoginRequest, TokenResponse } from "../types/api";

export function login(payload: LoginRequest): Promise<TokenResponse> {
  return apiRequest<TokenResponse>("/api/v1/auth/login", {
    method: "POST",
    body: payload,
    skipAuth: true,
    includeWorkspace: false,
  });
}

export function fetchCurrentUser(): Promise<CurrentUserResponse> {
  return apiRequest<CurrentUserResponse>("/api/v1/auth/me", {
    includeWorkspace: false,
  });
}
