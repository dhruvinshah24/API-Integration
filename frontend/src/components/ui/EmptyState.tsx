import type { ReactNode } from "react";

interface EmptyStateProps {
  icon?: ReactNode;
  title: string;
  description: string;
  action?: ReactNode;
}

export function EmptyState({ icon, title, description, action }: EmptyStateProps) {
  return (
    <div
      style={{
        padding: "44px 20px",
        textAlign: "center",
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        gap: 8,
      }}
    >
      {icon && <div style={{ color: "var(--text-muted)", marginBottom: 4 }}>{icon}</div>}
      <div style={{ fontWeight: 600, fontSize: 14.5 }}>{title}</div>
      <div style={{ color: "var(--text-secondary)", fontSize: 13, maxWidth: 420 }}>
        {description}
      </div>
      {action && <div style={{ marginTop: 10 }}>{action}</div>}
    </div>
  );
}
