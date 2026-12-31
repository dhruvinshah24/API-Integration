import { useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { ApiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { ErrorBanner } from "../components/ui/ErrorBanner";

export function sanitizeInternalRedirect(rawPath: string | undefined): string {
  if (!rawPath || !rawPath.startsWith("/") || rawPath.startsWith("//") || rawPath.includes("\\")) {
    return "/";
  }
  return rawPath;
}

export function LoginPage() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state as { from?: { pathname?: string; search?: string } } | null)?.from;
  const pathname = sanitizeInternalRedirect(from?.pathname);
  // Restore only the known case tab. Do not replay arbitrary query strings on login.
  const tab = new URLSearchParams(from?.search).get("tab");
  const fromPath = /^\/integrations\/[\da-f-]{36}$/i.test(pathname) && tab &&
    ["documentation","repository","gaps","plans","execution","workflow","jobs","audit"].includes(tab)
    ? pathname + "?tab=" + tab : pathname;

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError(null);

    const trimmedEmail = email.trim();
    if (!trimmedEmail || !trimmedEmail.includes("@")) {
      setError("Please enter a valid email address.");
      return;
    }
    if (!password) {
      setError("Please enter your password.");
      return;
    }

    setSubmitting(true);
    try {
      await login(trimmedEmail, password);
      navigate(fromPath, { replace: true });
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.detail);
      } else {
        setError("Sign in failed. Please try again.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="login-page">
      <div className="login-card">
        <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 18 }}>
          <div className="brand-mark" aria-hidden="true">
            IA
          </div>
          <div>
            <h1 style={{ margin: 0, fontSize: 17, fontWeight: 600 }}>
              Integration Automation Platform
            </h1>
            <p style={{ margin: 0, fontSize: 12.5, color: "var(--text-muted)" }}>
              Sign in to access your workspace
            </p>
          </div>
        </div>

        {error && <ErrorBanner message={error} />}

        <form onSubmit={handleSubmit} noValidate>
          <div className="field">
            <label htmlFor="login-email" className="field-label">
              Email address
            </label>
            <input
              id="login-email"
              type="email"
              className="input"
              autoComplete="email"
              placeholder="dev@local.dev"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              disabled={submitting}
              required
            />
          </div>

          <div className="field">
            <label htmlFor="login-password" className="field-label">
              Password
            </label>
            <input
              id="login-password"
              type="password"
              className="input"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              disabled={submitting}
              required
            />
          </div>

          <button
            type="submit"
            className="btn btn-primary"
            style={{ width: "100%", marginTop: 6, height: 38 }}
            disabled={submitting}
          >
            {submitting ? "Signing in..." : "Sign in"}
          </button>
        </form>

        <p style={{ margin: "16px 0 0", fontSize: 11.5, color: "var(--text-muted)" }}>
          Sessions are kept in memory for security and require sign-in after a full browser reload.
        </p>
      </div>
    </div>
  );
}
