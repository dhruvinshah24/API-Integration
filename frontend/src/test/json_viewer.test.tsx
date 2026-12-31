import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SafeJsonBlock } from "../components/common/SafeJsonBlock";

describe("SafeJsonBlock structured JSON viewer", () => {
  it("renders readable empty state when data is null or empty", () => {
    const { rerender } = render(<SafeJsonBlock data={null} emptyText="Nothing recorded." />);
    expect(screen.getByText("Nothing recorded.")).toBeInTheDocument();

    rerender(<SafeJsonBlock data={{}} emptyText="Nothing recorded." />);
    expect(screen.getByText("Nothing recorded.")).toBeInTheDocument();
  });

  it("expands and collapses nested objects and arrays", () => {
    render(
      <SafeJsonBlock
        data={{
          summary: "ok",
          meta: { worker_id: "w-1", region: "local" },
          steps: ["init", "done"],
        }}
      />
    );

    // Top-level branches start collapsed at depth 0 if defaultExpandedDepth=1? Wait: depth 0 < 1 -> expanded!
    const metaToggle = screen.getByRole("button", { name: /meta:/i });
    expect(metaToggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/"w-1"/)).toBeInTheDocument();

    fireEvent.click(metaToggle);
    expect(metaToggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/"w-1"/)).not.toBeInTheDocument();

    const stepsToggle = screen.getByRole("button", { name: /steps:/i });
    expect(stepsToggle).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(stepsToggle);
    expect(stepsToggle).toHaveAttribute("aria-expanded", "false");
  });

  it("masks secrets, renders long strings safely without HTML execution, and copies JSON", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });

    const longPayload = `${"<script>alert(1)</script> "} ${"x".repeat(250)}`;
    render(
      <SafeJsonBlock
        title="Execution Result"
        variant="success"
        data={{
          api_key: "secret-123",
          output: longPayload,
        }}
      />
    );

    expect(screen.queryByText("secret-123")).not.toBeInTheDocument();
    expect(screen.getByText(/"\[REDACTED\]"/)).toBeInTheDocument();
    expect(document.querySelector("script")).toBeNull();

    const expandStrBtn = screen.getByRole("button", { name: /show full/i });
    fireEvent.click(expandStrBtn);
    expect(screen.getByRole("button", { name: /show less/i })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /copy execution result/i }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledTimes(1);
    });
    expect(writeText.mock.calls[0]?.[0]).toContain("[REDACTED]");
    expect(writeText.mock.calls[0]?.[0]).not.toContain("secret-123");
  });
});
