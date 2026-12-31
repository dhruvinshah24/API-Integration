import type { DocEvidenceRef } from "../../types/api";

export interface SourceStatusDisplay {
  label: string;
  badgeClass: string;
}

export interface SchemaFieldRow {
  name: string;
  type: string;
  required: boolean;
  description: string | null;
}

const DOC_TYPE_LABELS: Record<string, string> = {
  openapi_json: "OpenAPI JSON",
  openapi_yaml: "OpenAPI YAML",
  postman_collection: "Postman",
  markdown: "Markdown",
  html: "HTML",
  pdf: "PDF",
};

const SOURCE_STATUS_DISPLAY: Record<string, SourceStatusDisplay> = {
  uploaded: { label: "Uploaded", badgeClass: "badge badge-warn" },
  parsing: { label: "Processing", badgeClass: "badge badge-info" },
  parsed: { label: "Processed", badgeClass: "badge badge-success" },
  needs_ocr_or_manual_review: {
    label: "Needs Review",
    badgeClass: "badge badge-warn",
  },
  failed: { label: "Failed", badgeClass: "badge badge-danger" },
};

export function formatDocTypeLabel(sourceType: string): string {
  const normalized = sourceType.toLowerCase();
  return DOC_TYPE_LABELS[normalized] ?? sourceType.replaceAll("_", " ").toUpperCase();
}

export function formatOriginLabel(originKind: string): string {
  return originKind === "url_fetch" ? "Fetched URL" : "Uploaded file";
}

export function formatSourceStatus(parseStatus: string): SourceStatusDisplay {
  const normalized = parseStatus.toLowerCase();
  return (
    SOURCE_STATUS_DISPLAY[normalized] ?? {
      label: parseStatus.replaceAll("_", " "),
      badgeClass: "badge",
    }
  );
}

export function formatByteSize(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  const kb = bytes / 1024;
  if (kb < 1024) {
    return `${kb.toFixed(1)} KB`;
  }
  return `${(kb / 1024).toFixed(2)} MB`;
}

export function formatEvidenceLocation(ev: DocEvidenceRef): string {
  if (ev.page_number !== null && ev.page_number !== undefined) {
    return ev.heading ? `Page ${ev.page_number} · ${ev.heading}` : `Page ${ev.page_number}`;
  }
  if (
    ev.line_start !== null &&
    ev.line_start !== undefined &&
    ev.line_end !== null &&
    ev.line_end !== undefined
  ) {
    return ev.line_start === ev.line_end
      ? `Line ${ev.line_start}`
      : `Lines ${ev.line_start}-${ev.line_end}`;
  }
  if (ev.anchor) {
    return `#${ev.anchor.replace(/^#/, "")}`;
  }
  if (ev.schema_path) {
    return ev.schema_path;
  }
  if (ev.heading) {
    return ev.heading;
  }
  return formatDocTypeLabel(ev.format);
}

export function methodBadgeClass(method: string): string {
  const m = method.toUpperCase();
  if (m === "GET" || m === "HEAD") {
    return "badge badge-info";
  }
  if (m === "POST") {
    return "badge badge-success";
  }
  if (m === "PUT" || m === "PATCH") {
    return "badge badge-warn";
  }
  if (m === "DELETE") {
    return "badge badge-danger";
  }
  return "badge";
}

export function formatSchemaType(schemaDef: Record<string, unknown> | undefined): string {
  if (!schemaDef) {
    return "any";
  }
  const rawType = typeof schemaDef.type === "string" ? schemaDef.type : null;
  const format = typeof schemaDef.format === "string" ? schemaDef.format : null;
  if (rawType === "array" && typeof schemaDef.items === "object" && schemaDef.items !== null) {
    const itemType = formatSchemaType(schemaDef.items as Record<string, unknown>);
    return `${itemType}[]`;
  }
  if (Array.isArray(schemaDef.enum) && schemaDef.enum.length > 0) {
    const vals = schemaDef.enum.slice(0, 4).map((v) => String(v));
    return `${rawType ?? "enum"} (${vals.join(" | ")}${schemaDef.enum.length > 4 ? " | ..." : ""})`;
  }
  if (rawType && format) {
    return `${rawType} (${format})`;
  }
  if (rawType) {
    return rawType;
  }
  if (typeof schemaDef.$ref === "string") {
    const parts = schemaDef.$ref.split("/");
    return parts[parts.length - 1] || schemaDef.$ref;
  }
  return "object";
}

export function extractSchemaFields(
  schema: Record<string, unknown> | undefined
): SchemaFieldRow[] {
  if (!schema || typeof schema !== "object") {
    return [];
  }
  const targetSchema =
    schema.type === "array" &&
    typeof schema.items === "object" &&
    schema.items !== null
      ? (schema.items as Record<string, unknown>)
      : schema;

  const props = targetSchema.properties;
  if (!props || typeof props !== "object" || Array.isArray(props)) {
    return [];
  }
  const requiredSet = new Set(
    Array.isArray(targetSchema.required)
      ? targetSchema.required.filter((item): item is string => typeof item === "string")
      : []
  );

  return Object.entries(props as Record<string, unknown>).map(([name, rawProp]) => {
    const propObj =
      rawProp && typeof rawProp === "object" && !Array.isArray(rawProp)
        ? (rawProp as Record<string, unknown>)
        : {};
    return {
      name,
      type: formatSchemaType(propObj),
      required: requiredSet.has(name),
      description:
        typeof propObj.description === "string" && propObj.description.trim()
          ? propObj.description.trim()
          : null,
    };
  });
}

export function uniqueSourceFilenames(evidence: DocEvidenceRef[]): string[] {
  const seen = new Set<string>();
  const names: string[] = [];
  for (const ev of evidence) {
    if (ev.filename && !seen.has(ev.filename)) {
      seen.add(ev.filename);
      names.push(ev.filename);
    }
  }
  return names;
}
