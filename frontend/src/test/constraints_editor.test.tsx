import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { ConstraintsEditor } from "../components/common/ConstraintsEditor";

function Harness({
  initial = {},
  onUpdate,
}: {
  initial?: Record<string, unknown>;
  onUpdate: (val: Record<string, unknown>, err: string | null) => void;
}) {
  const [val, setVal] = useState<Record<string, unknown>>(initial);
  return (
    <ConstraintsEditor
      value={val}
      onChange={(next, err) => {
        setVal(next);
        onUpdate(next, err);
      }}
    />
  );
}

describe("ConstraintsEditor", () => {
  it("supports empty object, adding typed values, and nested JSON in guided mode", () => {
    const onUpdate = vi.fn();
    render(<Harness onUpdate={onUpdate} />);

    expect(screen.getByText(/no constraints configured/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /add constraint/i }));
    fireEvent.change(screen.getByLabelText(/constraint 1 key/i), {
      target: { value: "timeout_s" },
    });
    fireEvent.change(screen.getByLabelText(/constraint 1 type/i), {
      target: { value: "number" },
    });
    fireEvent.change(screen.getByLabelText(/constraint 1 value/i), {
      target: { value: "30" },
    });

    expect(onUpdate).toHaveBeenLastCalledWith({ timeout_s: 30 }, null);

    fireEvent.click(screen.getByRole("button", { name: /add constraint/i }));
    fireEvent.change(screen.getByLabelText(/constraint 2 key/i), {
      target: { value: "retry_policy" },
    });
    fireEvent.change(screen.getByLabelText(/constraint 2 type/i), {
      target: { value: "json" },
    });
    fireEvent.change(screen.getByLabelText(/constraint 2 value/i), {
      target: { value: '{"max_retries": 3, "backoff": true}' },
    });

    expect(onUpdate).toHaveBeenLastCalledWith(
      { timeout_s: 30, retry_policy: { max_retries: 3, backoff: true } },
      null
    );
  });

  it("prevents duplicate keys and blocks switching with invalid guided input", () => {
    const onUpdate = vi.fn();
    render(<Harness initial={{ env: "staging" }} onUpdate={onUpdate} />);

    fireEvent.click(screen.getByRole("button", { name: /add constraint/i }));
    fireEvent.change(screen.getByLabelText(/constraint 2 key/i), {
      target: { value: "env" },
    });

    expect(screen.getByRole("alert")).toHaveTextContent(/duplicate constraint key: "env"/i);
    fireEvent.click(screen.getByRole("tab", { name: /advanced json/i }));
    expect(screen.getByRole("tab", { name: /guided editor/i })).toHaveAttribute(
      "aria-selected",
      "true"
    );
  });

  it("validates raw JSON, rejects non-object roots, and preserves valid values across mode switches", () => {
    const onUpdate = vi.fn();
    render(<Harness initial={{ strict: true }} onUpdate={onUpdate} />);

    fireEvent.click(screen.getByRole("tab", { name: /advanced json/i }));
    const textarea = screen.getByLabelText(/technical constraints raw json/i);
    expect(textarea).toHaveValue('{\n  "strict": true\n}');

    // Malformed JSON shows parse error and blocks switching back without discarding text
    fireEvent.change(textarea, { target: { value: "{bad json" } });
    expect(screen.getByRole("alert")).toHaveTextContent(/invalid json/i);
    fireEvent.click(screen.getByRole("tab", { name: /guided editor/i }));
    expect(screen.getByLabelText(/technical constraints raw json/i)).toHaveValue("{bad json");

    // Non-object root rejected
    fireEvent.change(textarea, { target: { value: "[1, 2, 3]" } });
    expect(screen.getByRole("alert")).toHaveTextContent(/must be a json object/i);

    // Valid nested JSON preserves values when switching back to Guided Editor
    fireEvent.change(textarea, {
      target: { value: '{"rate_limit": 100, "tags": ["a", "b"]}' },
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: /guided editor/i }));
    expect(screen.getByLabelText(/constraint 1 key/i)).toHaveValue("rate_limit");
    expect(screen.getByLabelText(/constraint 2 key/i)).toHaveValue("tags");
  });
});
