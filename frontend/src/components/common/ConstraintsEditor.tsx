import { Code2, ListPlus, Plus, Trash2 } from "lucide-react";
import { useState } from "react";

export type ConstraintValueType = "string" | "number" | "boolean" | "json";

interface ConstraintRow {
  id: string;
  key: string;
  type: ConstraintValueType;
  rawValue: string;
}

interface ConstraintsEditorProps {
  value: Record<string, unknown>;
  onChange: (nextValue: Record<string, unknown>, validationError: string | null) => void;
  disabled?: boolean;
}

let nextRowCounter = 1;
function makeRowId(): string {
  nextRowCounter += 1;
  return `row-${nextRowCounter}`;
}

function inferTypeAndRaw(val: unknown): { type: ConstraintValueType; rawValue: string } {
  if (typeof val === "number") {
    return { type: "number", rawValue: String(val) };
  }
  if (typeof val === "boolean") {
    return { type: "boolean", rawValue: val ? "true" : "false" };
  }
  if (val !== null && typeof val === "object") {
    return { type: "json", rawValue: JSON.stringify(val, null, 2) };
  }
  if (val === null) {
    return { type: "json", rawValue: "null" };
  }
  return { type: "string", rawValue: String(val) };
}

function objectToRows(obj: Record<string, unknown>): ConstraintRow[] {
  return Object.entries(obj).map(([key, val]) => {
    const { type, rawValue } = inferTypeAndRaw(val);
    return { id: makeRowId(), key, type, rawValue };
  });
}

function parseRows(rows: ConstraintRow[]): {
  value: Record<string, unknown>;
  error: string | null;
} {
  const result: Record<string, unknown> = {};
  const seenKeys = new Set<string>();

  for (let i = 0; i < rows.length; i += 1) {
    const row = rows[i];
    const trimmedKey = row.key.trim();
    if (!trimmedKey) {
      return { value: result, error: `Constraint row ${i + 1}: key cannot be empty.` };
    }
    if (seenKeys.has(trimmedKey)) {
      return { value: result, error: `Duplicate constraint key: "${trimmedKey}".` };
    }
    seenKeys.add(trimmedKey);

    if (row.type === "string") {
      result[trimmedKey] = row.rawValue;
    } else if (row.type === "number") {
      if (!row.rawValue.trim()) {
        return { value: result, error: `Constraint "${trimmedKey}": numeric value is required.` };
      }
      const num = Number(row.rawValue);
      if (!Number.isFinite(num)) {
        return { value: result, error: `Constraint "${trimmedKey}": must be a valid finite number.` };
      }
      result[trimmedKey] = num;
    } else if (row.type === "boolean") {
      result[trimmedKey] = row.rawValue === "true";
    } else {
      try {
        result[trimmedKey] = JSON.parse(row.rawValue);
      } catch (err) {
        const msg = err instanceof Error ? err.message : "Invalid JSON";
        return { value: result, error: `Constraint "${trimmedKey}" JSON error: ${msg}` };
      }
    }
  }

  return { value: result, error: null };
}

function parseRawJsonObject(text: string): {
  value: Record<string, unknown> | null;
  error: string | null;
} {
  const trimmed = text.trim();
  if (!trimmed) {
    return { value: {}, error: null };
  }
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return {
        value: null,
        error: "Root value must be a JSON object (e.g. {\"timeout_s\": 15} or {}).",
      };
    }
    return { value: parsed as Record<string, unknown>, error: null };
  } catch (err) {
    const msg = err instanceof Error ? err.message : "Invalid JSON syntax";
    return { value: null, error: `Invalid JSON: ${msg}` };
  }
}

export function ConstraintsEditor({ value, onChange, disabled = false }: ConstraintsEditorProps) {
  const [mode, setMode] = useState<"guided" | "json">("guided");
  const [rows, setRows] = useState<ConstraintRow[]>(() => objectToRows(value));
  const [jsonText, setJsonText] = useState<string>(() => JSON.stringify(value, null, 2));
  const [localError, setLocalError] = useState<string | null>(null);

  const commitRows = (nextRows: ConstraintRow[]) => {
    setRows(nextRows);
    const parsed = parseRows(nextRows);
    setLocalError(parsed.error);
    if (!parsed.error) {
      setJsonText(JSON.stringify(parsed.value, null, 2));
    }
    onChange(parsed.value, parsed.error);
  };

  const handleJsonChange = (nextText: string) => {
    setJsonText(nextText);
    const parsed = parseRawJsonObject(nextText);
    setLocalError(parsed.error);
    if (parsed.value !== null) {
      onChange(parsed.value, null);
    } else {
      onChange(value, parsed.error);
    }
  };

  const switchMode = (target: "guided" | "json") => {
    if (target === mode) {
      return;
    }
    if (target === "json") {
      const parsed = parseRows(rows);
      if (parsed.error) {
        setLocalError(parsed.error);
        return;
      }
      setJsonText(JSON.stringify(parsed.value, null, 2));
      setLocalError(null);
      setMode("json");
      return;
    }

    const parsed = parseRawJsonObject(jsonText);
    if (parsed.error || parsed.value === null) {
      setLocalError(parsed.error ?? "Invalid JSON object.");
      return;
    }
    setRows(objectToRows(parsed.value));
    setLocalError(null);
    setMode("guided");
  };

  const addRow = () => {
    commitRows([
      ...rows,
      { id: makeRowId(), key: "", type: "string", rawValue: "" },
    ]);
  };

  const updateRow = (id: string, patch: Partial<ConstraintRow>) => {
    commitRows(
      rows.map((r) => {
        if (r.id !== id) {
          return r;
        }
        const next = { ...r, ...patch };
        if (patch.type && patch.type !== r.type) {
          if (patch.type === "boolean") {
            next.rawValue = "true";
          } else if (patch.type === "number") {
            next.rawValue = "0";
          } else if (patch.type === "json") {
            next.rawValue = "{}";
          } else {
            next.rawValue = "";
          }
        }
        return next;
      })
    );
  };

  const removeRow = (id: string) => {
    commitRows(rows.filter((r) => r.id !== id));
  };

  return (
    <div className="constraints-editor">
      <div className="constraints-toolbar">
        <div>
          <span className="field-label" style={{ marginBottom: 0 }}>
            Technical constraints
          </span>
          <div className="field-hint">
            Optional key-value rules (empty object <code>{"{}"}</code> is valid).
          </div>
        </div>
        <div className="mode-toggle" role="tablist" aria-label="Constraints editor mode">
          <button
            type="button"
            role="tab"
            aria-selected={mode === "guided"}
            className={`mode-btn ${mode === "guided" ? "active" : ""}`}
            onClick={() => switchMode("guided")}
            disabled={disabled}
          >
            <ListPlus size={13} aria-hidden="true" />
            <span>Guided Editor</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "json"}
            className={`mode-btn ${mode === "json" ? "active" : ""}`}
            onClick={() => switchMode("json")}
            disabled={disabled}
          >
            <Code2 size={13} aria-hidden="true" />
            <span>Advanced JSON</span>
          </button>
        </div>
      </div>

      {localError && (
        <div className="constraints-error" role="alert">
          {localError}
        </div>
      )}

      {mode === "guided" ? (
        <div className="constraints-guided">
          {rows.length === 0 ? (
            <div className="constraints-empty">
              No constraints configured (<code>{"{}"}</code>). Add a key-value constraint or switch
              to Advanced JSON.
            </div>
          ) : (
            <div className="constraints-rows">
              {rows.map((row, idx) => (
                <div key={row.id} className="constraint-row">
                  <div className="constraint-cell">
                    <label className="sr-only" htmlFor={`constraint-key-${row.id}`}>
                      Constraint {idx + 1} key
                    </label>
                    <input
                      id={`constraint-key-${row.id}`}
                      className="input mono"
                      placeholder="key (e.g., timeout_s)"
                      value={row.key}
                      onChange={(e) => updateRow(row.id, { key: e.target.value })}
                      disabled={disabled}
                    />
                  </div>

                  <div className="constraint-cell constraint-type">
                    <label className="sr-only" htmlFor={`constraint-type-${row.id}`}>
                      Constraint {idx + 1} type
                    </label>
                    <select
                      id={`constraint-type-${row.id}`}
                      className="select"
                      value={row.type}
                      onChange={(e) =>
                        updateRow(row.id, { type: e.target.value as ConstraintValueType })
                      }
                      disabled={disabled}
                    >
                      <option value="string">String</option>
                      <option value="number">Number</option>
                      <option value="boolean">Boolean</option>
                      <option value="json">Nested JSON</option>
                    </select>
                  </div>

                  <div className="constraint-cell constraint-val">
                    <label className="sr-only" htmlFor={`constraint-val-${row.id}`}>
                      Constraint {idx + 1} value
                    </label>
                    {row.type === "boolean" ? (
                      <select
                        id={`constraint-val-${row.id}`}
                        className="select"
                        value={row.rawValue}
                        onChange={(e) => updateRow(row.id, { rawValue: e.target.value })}
                        disabled={disabled}
                      >
                        <option value="true">true</option>
                        <option value="false">false</option>
                      </select>
                    ) : row.type === "json" ? (
                      <textarea
                        id={`constraint-val-${row.id}`}
                        className="textarea mono"
                        style={{ minHeight: 54 }}
                        placeholder='{"retries": 3}'
                        value={row.rawValue}
                        onChange={(e) => updateRow(row.id, { rawValue: e.target.value })}
                        disabled={disabled}
                      />
                    ) : (
                      <input
                        id={`constraint-val-${row.id}`}
                        type={row.type === "number" ? "number" : "text"}
                        step="any"
                        className="input"
                        placeholder={row.type === "number" ? "15" : "value"}
                        value={row.rawValue}
                        onChange={(e) => updateRow(row.id, { rawValue: e.target.value })}
                        disabled={disabled}
                      />
                    )}
                  </div>

                  <button
                    type="button"
                    className="btn btn-sm btn-danger"
                    aria-label={`Remove constraint ${row.key || idx + 1}`}
                    onClick={() => removeRow(row.id)}
                    disabled={disabled}
                  >
                    <Trash2 size={13} aria-hidden="true" />
                    <span>Remove</span>
                  </button>
                </div>
              ))}
            </div>
          )}

          <div style={{ marginTop: 10 }}>
            <button
              type="button"
              className="btn btn-sm"
              onClick={addRow}
              disabled={disabled}
            >
              <Plus size={14} aria-hidden="true" />
              <span>Add Constraint</span>
            </button>
          </div>
        </div>
      ) : (
        <div>
          <label className="sr-only" htmlFor="constraints-raw-json">
            Technical constraints raw JSON
          </label>
          <textarea
            id="constraints-raw-json"
            className="textarea mono"
            style={{ minHeight: 140 }}
            value={jsonText}
            onChange={(e) => handleJsonChange(e.target.value)}
            disabled={disabled}
          />
        </div>
      )}
    </div>
  );
}
