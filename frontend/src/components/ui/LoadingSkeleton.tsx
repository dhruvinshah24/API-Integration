export function TableSkeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div style={{ padding: 18, display: "flex", flexDirection: "column", gap: 12 }} aria-busy="true">
      {Array.from({ length: rows }).map((_, idx) => (
        <div key={idx} style={{ display: "grid", gridTemplateColumns: "2fr 1fr 1fr 1fr", gap: 12 }}>
          <div className="skeleton" />
          <div className="skeleton" />
          <div className="skeleton" />
          <div className="skeleton" />
        </div>
      ))}
    </div>
  );
}
