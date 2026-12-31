import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as repository from "../api/repository";
import { RepositoryTab } from "../features/repository/RepositoryTab";
import type { RepositorySource } from "../types/api";

vi.mock("../api/repository");
vi.mock("../api/jobs", () => ({ listJobs: async () => ({ items: [] }) }));
vi.mock("../auth/AuthContext", () => ({
  useAuth: () => ({ selectedWorkspaceId: "workspace", canWrite: true }),
}));

const limits = {
  max_files: 2, max_file_bytes: 256, max_total_bytes: 300,
  max_directory_depth: 4, max_path_length: 500, max_path_component_bytes: 255,
};

function file(path: string, body = "<?php") {
  const item = new File([body], path.split("/").at(-1)!);
  Object.defineProperty(item, "webkitRelativePath", { value: path });
  return item;
}

async function selectFolderMode() {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <RepositoryTab caseId="case-1" />
  </QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Select local folder" }));
  await screen.findByLabelText("Select PHP project folder");
  const input = screen.getByLabelText("Select PHP project folder");
  expect(input).toHaveAttribute("webkitdirectory");
  await screen.findByText("No PHP repository uploaded yet");
  return input;
}

describe("Local folder repository input", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(repository.listRepositories).mockResolvedValue({ repositories: [], total: 0 });
    vi.mocked(repository.getCapabilityMap).mockRejectedValue(new Error("No map yet"));
    vi.mocked(repository.getRepositoryFolderLimits).mockResolvedValue(limits);
  });

  it("shows selected paths, progress, processing and success with one submission", async () => {
    let finish: (repo: { data: RepositorySource; deduplicated: boolean }) => void = () => {};
    vi.mocked(repository.uploadRepositoryFolder).mockImplementation((_id, _files, progress) => {
      progress(42);
      return new Promise((resolve) => { finish = resolve; });
    });
    const input = await selectFolderMode();
    const files = [file("laravel-app/routes/api.php"), file("laravel-app/config/services.php")];
    fireEvent.change(input, { target: { files } });
    expect(screen.getByText("laravel-app · 2 files · 10 B")).toBeVisible();
    const upload = screen.getByRole("button", { name: "Upload folder" });
    fireEvent.click(upload);
    expect(await screen.findByText("Uploading folder… 42%")).toBeVisible();
    expect(screen.getByRole("progressbar", { name: "Folder upload progress" })).toHaveValue(42);
    fireEvent.click(screen.getByRole("button", { name: "Uploading…" }));
    expect(repository.uploadRepositoryFolder).toHaveBeenCalledTimes(1);
    expect(repository.uploadRepositoryFolder).toHaveBeenCalledWith("case-1", files, expect.any(Function));
    act(() => vi.mocked(repository.uploadRepositoryFolder).mock.calls[0][2](100));
    expect(screen.getByText("Validating repository snapshot…")).toBeVisible();
    act(() => finish({ data: { file_count: 2, excluded_files_count: 0 } as RepositorySource, deduplicated: false }));
    expect(await screen.findByText(/Uploaded folder 'laravel-app'/)).toBeVisible();
    expect(await screen.findByRole("button", { name: "Upload folder" })).toBeDisabled();
  });

  it("shows empty and oversized selection errors and retains a failed selection for retry", async () => {
    vi.mocked(repository.uploadRepositoryFolder).mockRejectedValue(new Error("Folder rejected by server."));
    const input = await selectFolderMode();
    fireEvent.change(input, { target: { files: [] } });
    expect(screen.getByText("Select a project folder containing PHP source files.")).toBeVisible();
    const upload = screen.getByRole("button", { name: "Upload folder" });
    expect(upload).toBeDisabled();
    fireEvent.change(input, { target: { files: [file("app/a.php", "x".repeat(257))] } });
    expect(await screen.findByText(/A selected file exceeds/)).toBeVisible();
    expect(upload).toBeDisabled();
    fireEvent.change(input, { target: { files: [file("app/a.php"), file("app/b.php"), file("app/c.php")] } });
    expect(screen.getByText("Select at most 2 files.")).toBeVisible();
    expect(upload).toBeDisabled();
    fireEvent.change(input, { target: { files: [file("app/a.php")] } });
    fireEvent.click(upload);
    expect(await screen.findByText("Folder rejected by server.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Upload folder" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Clear folder" }));
    expect(screen.getByRole("button", { name: "Upload folder" })).toBeDisabled();
  });

  it("checks the per-component UTF-8 byte limit before upload", async () => {
    const input = await selectFolderMode();
    fireEvent.change(input, { target: { files: [file(`app/${"é".repeat(126)}.php`)] } });
    expect(await screen.findByText("A folder path component exceeds 255 UTF-8 bytes.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Upload folder" })).toBeDisabled();
    fireEvent.change(input, { target: { files: [file(`app/${"é".repeat(125)}a.php`)] } });
    expect(screen.queryByText("A folder path component exceeds 255 UTF-8 bytes.")).toBeNull();
    expect(screen.getByRole("button", { name: "Upload folder" })).toBeEnabled();
    expect(repository.uploadRepositoryFolder).not.toHaveBeenCalled();
  });
});
