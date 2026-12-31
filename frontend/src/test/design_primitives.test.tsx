import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  ConfidenceIndicator,
  ConflictIndicator,
  EmptyState,
  ErrorState,
  EvidenceDrawer,
  KeyFindings,
  LoadingState,
  SourceAttribution,
  StatusSummary,
  SummarySection,
  TechnicalDetails,
} from "../components/ui";

describe("M1 Shared Design Primitives", () => {
  it("renders SummarySection with title, badge, and actions", () => {
    render(
      <SummarySection
        title="Unified API Understanding"
        subtitle="Merged from 2 sources"
        badge={<span className="badge badge-info">Spec v2</span>}
        actions={<button type="button">Re-analyse</button>}
      >
        <p>Main insight content</p>
      </SummarySection>,
    );

    expect(screen.getByRole("heading", { name: "Unified API Understanding" })).toBeInTheDocument();
    expect(screen.getByText("Merged from 2 sources")).toBeInTheDocument();
    expect(screen.getByText("Spec v2")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Re-analyse" })).toBeInTheDocument();
    expect(screen.getByText("Main insight content")).toBeInTheDocument();
  });

  it("keeps raw JSON collapsed by default in TechnicalDetails and expands on click", () => {
    render(
      <TechnicalDetails
        label="Technical Raw JSON"
        summary="ServiceSpec payload"
        jsonData={{ api_name: "Payments API", version: "2.0" }}
      />,
    );

    const toggle = screen.getByRole("button", { name: /Technical Raw JSON/i });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/Payments API/)).not.toBeInTheDocument();

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/Payments API/)).toBeInTheDocument();
  });

  it("renders grouped EvidenceDrawer collapsed by default and supports navigation callback", () => {
    const onNavigate = vi.fn();
    render(
      <EvidenceDrawer
        items={[
          {
            id: "ev-1",
            title: "payments-openapi.yaml",
            badge: "OPENAPI",
            location: "paths./v1/payments.post",
            excerpt: "summary: Create payment",
            onNavigate,
          },
          {
            id: "ev-2",
            title: "app/Http/Controllers/PaymentController.php",
            badge: "LARAVEL",
            location: "L14-L42",
          },
        ]}
      />,
    );

    const trigger = screen.getByRole("button", { name: /Evidence \(2\)/i });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("payments-openapi.yaml")).not.toBeInTheDocument();

    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "true");

    const sourceLink = screen.getByRole("button", { name: "payments-openapi.yaml" });
    fireEvent.click(sourceLink);
    expect(onNavigate).toHaveBeenCalledTimes(1);
    expect(screen.getByText("app/Http/Controllers/PaymentController.php")).toBeInTheDocument();
    expect(screen.getByText("summary: Create payment")).toBeInTheDocument();
  });

  it("renders ConfidenceIndicator, ConflictIndicator, and SourceAttribution cleanly", () => {
    render(
      <div>
        <ConfidenceIndicator level="high" status="explicitly_implemented" />
        <ConflictIndicator
          resolutionStatus="primary_retained_with_alternatives"
          competingCount={1}
          winningLabel="OPENAPI"
        />
        <ConflictIndicator resolutionStatus="unresolved_conflict" competingCount={2} />
        <SourceAttribution filename="payments.yaml" format="openapi" location="paths./charge" />
      </div>,
    );

    expect(screen.getByText("High confidence")).toBeInTheDocument();
    expect(screen.getByText("explicitly implemented")).toBeInTheDocument();
    expect(screen.getByText(/Precedence Applied · OPENAPI \(1 alt\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Unresolved Conflict \(2 alt\)/i)).toBeInTheDocument();
    expect(screen.getByText("payments.yaml")).toBeInTheDocument();
    expect(screen.getByText("OPENAPI")).toBeInTheDocument();
  });

  it("renders LoadingState, ErrorState, EmptyState, KeyFindings, and StatusSummary", () => {
    const onRetry = vi.fn();
    render(
      <div>
        <LoadingState label="Analysing API repository…" description="Inspecting routes" rows={2} />
        <ErrorState
          title="Analysis failed"
          message="Timeout while parsing specification"
          onRetry={onRetry}
          technicalDetails={{ code: "E_TIMEOUT" }}
        />
        <EmptyState title="No gaps found" description="Upload both documentation and repo." />
        <KeyFindings
          items={[
            {
              id: "f1",
              title: "2 conflicting values detected",
              detail: "OpenAPI and Markdown disagree on bearer header name.",
              tone: "warn",
            },
          ]}
        />
        <StatusSummary
          items={[
            { label: "Endpoints", value: 4, tone: "info" },
            { label: "Blockers", value: 1, tone: "danger" },
          ]}
        />
      </div>,
    );

    expect(screen.getByText("Analysing API repository…")).toBeInTheDocument();
    expect(screen.getByText("Analysis failed")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
    expect(screen.getByText("No gaps found")).toBeInTheDocument();
    expect(screen.getByText("2 conflicting values detected")).toBeInTheDocument();
    expect(screen.getByText("Endpoints")).toBeInTheDocument();
    expect(screen.getByText("Blockers")).toBeInTheDocument();
  });
});
