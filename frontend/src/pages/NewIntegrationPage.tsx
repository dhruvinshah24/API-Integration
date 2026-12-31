import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError } from "../api/client";
import { createIntegration } from "../api/integrations";
import { useAuth } from "../auth/AuthContext";
import { ConstraintsEditor } from "../components/common/ConstraintsEditor";
import { ErrorBanner } from "../components/ui/ErrorBanner";

export function NewIntegrationPage() {
  const { selectedWorkspaceId, canWrite } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [repoSourcePath, setRepoSourcePath] = useState("");
  const [constraints, setConstraints] = useState<Record<string, unknown>>({});
  const [constraintsError, setConstraintsError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  const mutation = useMutation({
    mutationFn: createIntegration,
    onSuccess: (created) => {
      void queryClient.invalidateQueries({ queryKey: ["integrations", selectedWorkspaceId] });
      navigate(`/integrations/${created.id}`, { replace: true });
    },
    onError: (err) => {
      if (err instanceof ApiError) {
        setFormError(err.detail);
      } else {
        setFormError("Failed to create integration case.");
      }
    },
  });

  const handleSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setFormError(null);

    const trimmedTitle = title.trim();
    const trimmedGoal = goal.trim();
    if (trimmedTitle.length < 3) {
      setFormError("Title must be at least 3 characters.");
      return;
    }
    if (trimmedGoal.length < 5) {
      setFormError("Goal must be at least 5 characters.");
      return;
    }
    if (constraintsError) {
      setFormError(constraintsError);
      return;
    }

    const cleanRepo = repoSourcePath.trim();
    mutation.mutate({
      title: trimmedTitle,
      goal: trimmedGoal,
      constraints_json: constraints,
      repo_source_path: cleanRepo || null,
    });
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <Link
            to="/integrations"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              fontSize: 12.5,
              color: "var(--text-muted)",
              marginBottom: 8,
            }}
          >
            <ArrowLeft size={14} aria-hidden="true" />
            <span>Back to Integrations</span>
          </Link>
          <h1 className="page-title">New Integration Case</h1>
          <p className="page-subtitle">
            Register a new third-party API integration request in the active workspace.
          </p>
        </div>
      </div>

      {!canWrite ? (
        <ErrorBanner message="Your workspace role is viewer (read-only). Ask an admin or developer to create an integration." />
      ) : (
        <div className="intake-grid">
        <section className="panel">
          <div className="panel-body">
            {formError && <ErrorBanner message={formError} />}

            <form onSubmit={handleSubmit} noValidate>
              <div className="field">
                <label htmlFor="case-title" className="field-label">
                  Integration title
                </label>
                <input
                  id="case-title"
                  className="input"
                  placeholder="e.g., Sample OCR API Integration"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  disabled={mutation.isPending}
                  required
                />
              </div>

              <div className="field">
                <label htmlFor="case-goal" className="field-label">
                  Goal &amp; integration scope
                </label>
                <textarea
                  id="case-goal"
                  className="textarea"
                  placeholder="Describe the third-party service endpoints and expected outcome..."
                  value={goal}
                  onChange={(e) => setGoal(e.target.value)}
                  disabled={mutation.isPending}
                  required
                />
              </div>

              <div className="field">
                <label htmlFor="case-repo" className="field-label">
                  Target repository path (optional)
                </label>
                <input
                  id="case-repo"
                  className="input mono"
                  placeholder="samples/target-fastapi-app"
                  value={repoSourcePath}
                  onChange={(e) => setRepoSourcePath(e.target.value)}
                  disabled={mutation.isPending}
                />
                <span className="field-hint">
                  Must remain a relative path inside <span className="mono">samples/</span>.
                </span>
              </div>

              <div className="field">
                <ConstraintsEditor
                  value={constraints}
                  onChange={(nextVal, err) => {
                    setConstraints(nextVal);
                    setConstraintsError(err);
                  }}
                  disabled={mutation.isPending}
                />
              </div>

              <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", marginTop: 18 }}>
                <Link to="/integrations" className="btn">
                  Cancel
                </Link>
                <button type="submit" className="btn btn-primary" disabled={mutation.isPending}>
                  {mutation.isPending ? "Creating..." : "Create Integration Case"}
                </button>
              </div>
            </form>
          </div>
        </section>
        <aside className="panel intake-next" aria-labelledby="intake-next-heading">
          <div className="panel-header">
            <h2 id="intake-next-heading" className="panel-title">Prepare your inputs</h2>
          </div>
          <dl className="panel-body">
            <dt>API documentation</dt>
            <dd>Have the provider’s OpenAPI file or other supported documentation ready.</dd>
            <dt>PHP repository</dt>
            <dd>Add a local folder, ZIP archive, or public GitHub link after creating the case.</dd>
          </dl>
        </aside>
        </div>
      )}
    </div>
  );
}
