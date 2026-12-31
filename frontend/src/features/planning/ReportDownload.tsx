import { useMutation } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { apiRequest } from "../../api/client";

type Props = { caseId: string } & (
  | { kind: "gaps" | "plans"; version: number }
  | { kind: "plan-designs"; version: string }
);

const word = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
const reports = {
  "report.docx": [word, "Implementation-Plan.docx", "Download Implementation Design"],
  "report.md": ["text/markdown", "Implementation-Plan.md", "Download Markdown"],
  "report.html": ["text/html", "START-HERE.html", "HTML presentation"],
  "gap.md": ["text/markdown", "Gap-Analysis-Report.md", "Gap Analysis · Markdown"],
  "gap.docx": [word, "Gap-Analysis-Report.docx", "Gap Analysis · Word"],
  "technical.md": ["text/markdown", "Technical-Report.md", "Technical report"],
  "trace.csv": ["text/csv", "Requirement-Traceability.csv", "Traceability CSV"],
  "package.zip": ["application/zip", "Design-Reports.zip", "Download ZIP"],
} as const;
type Report = keyof typeof reports;

export function ReportDownload({ caseId, kind, version }: Props) {
  const label = kind === "gaps" ? "Gap Analysis Report"
    : kind === "plan-designs" ? "Implementation Design" : "Implementation Plan";
  const download = useMutation({
    mutationFn: async (format: "docx" | "md" | Report) => {
      const file: Report = format === "docx" || format === "md" ? `report.${format}` : format;
      const blob = await apiRequest<Blob>(
        `/api/v1/integrations/${encodeURIComponent(caseId)}/${kind}/${encodeURIComponent(version)}/${file}`,
        { responseType: "blob" },
      );
      const mime = reports[file][0];
      if (!blob.size || blob.type.split(";")[0] !== mime) {
        throw new Error("The server did not return the requested document format.");
      }
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = kind === "plan-designs" ? reports[file][1]
        : `${kind === "gaps" ? "gap-analysis" : "implementation-plan"}-v${version}.${format}`;
      document.body.appendChild(link);
      try {
        link.click();
        return link.download;
      } finally {
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
      }
    },
  });
  if (kind === "plan-designs") return <div className="design-downloads">
    {(Object.keys(reports) as Report[]).map(file=><button type="button" className="btn" key={file}
      disabled={download.isPending} onClick={()=>download.mutate(file)}>
      <Download size={14} aria-hidden="true"/>{download.isPending && download.variables===file ? "Preparing…" : reports[file][2]}
    </button>)}
    {download.isSuccess && <p role="status">Requested {download.data}. Check browser downloads.</p>}
    {download.error && <p role="alert">{download.error.message}</p>}
  </div>;
  return <div>
    <button className="btn" type="button" disabled={download.isPending} onClick={() => download.mutate("docx")}>
      <Download size={15} aria-hidden="true" />
      {download.isPending && download.variables === "docx" ? "Preparing document…" : `Download ${label}`}
    </button>
    {kind !== "gaps" && <button className="btn" type="button" disabled={download.isPending}
      onClick={() => download.mutate("md")}>
      {download.isPending && download.variables === "md" ? "Preparing document…" : "Download Markdown"}
    </button>}
    {download.isSuccess && <p role="status">Requested {download.data}. Check browser downloads.</p>}
    {download.error && <p role="alert">{download.error.message}</p>}
  </div>;
}
