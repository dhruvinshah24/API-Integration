import { render, screen, fireEvent } from "@testing-library/react";
import { expect, it } from "vitest";
import { AnalysisProgress, RepositoryInventory } from "./RepositoryInventory";

it("distinguishes batch progress from final parsing coverage", () => {
  const view = render(<AnalysisProgress percent={71} step="php_batch_500_of_1000" />);
  expect(screen.getByText(/PHP batch processed 500[/]1000/)).toBeTruthy();
  view.rerender(<AnalysisProgress percent={90} step="indexing_symbols_and_modules" />);
  expect(screen.getByText(/Indexing modules and callers/)).toBeTruthy();
  view.rerender(<AnalysisProgress percent={100} />);
  expect(screen.getByText("100%")).toBeTruthy();
});

it("counts only eligible PHP and finds evidence in a selected module", () => {
  render(<RepositoryInventory index={{
    snapshot_hash: "abc",
    files: ["parsed", "not_scanned", "metadata", "excluded"].map((state, i) => ({
      path: i + ".php", module: i === 0 ? "orders" : "billing", role: "service", state,
    })),
    symbols: [{ name: "BookSlot", path: "0.php", kind: "class", start: 3, end: 7 }],
    warnings: ["Unresolved calls"], edges: [],
  }} />);
  fireEvent.click(screen.getByText(/1\/2 eligible PHP files fully parsed/));
  expect(screen.getByText("Unresolved calls")).toBeTruthy();
  fireEvent.change(screen.getByRole("searchbox"), {target: {value:"bookslot"}});
  expect(screen.getByText("0.php")).toBeTruthy();
  fireEvent.change(screen.getByRole("combobox"), {target: {value:"billing"}});
  expect(screen.getByText(/0 matching/)).toBeTruthy();
});
