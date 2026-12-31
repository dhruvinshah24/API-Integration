// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { LocalUpdate } from "../../api/execution";
import { sha256, updateProject, type LocalDirectory, type UpdateJournal } from "./localUpdate";

const bytes = (value: string) => new TextEncoder().encode(value).buffer;
const files = ["app/Client.php", "tests/ClientTest.php"];

async function setup(failingFile?: string) {
  const content = new Map([["composer.json", bytes("{}")], ...files.map((path) => [path, bytes("before")] as const)]);
  let fail = failingFile;
  const directory = (prefix = ""): LocalDirectory => ({
    name: "demo",
    isSameEntry: async (other) => other === root,
    getDirectoryHandle: async (name) => directory(`${prefix}${name}/`),
    getFileHandle: async (name) => {
      const path = prefix + name;
      if (!content.has(path)) throw new Error("Missing file");
      return {
        getFile: async () => ({ arrayBuffer: async () => content.get(path)! } as Blob),
        createWritable: async () => {
          let saved: ArrayBuffer;
          return {
            write: async (data) => { saved = data; },
            close: async () => {
              if (fail === path) { fail = undefined; throw new Error("Write interrupted"); }
              content.set(path, saved);
            },
            abort: async () => undefined,
          };
        },
      };
    },
  });
  const root = directory();
  let recovery: Awaited<ReturnType<UpdateJournal["load"]>>;
  const journal: UpdateJournal = {
    load: async () => recovery,
    save: async (_, record) => { recovery = record; },
    clear: async () => { recovery = undefined; },
  };
  const bundle: LocalUpdate = {
    head_commit: "a".repeat(40), diff_sha256: "b".repeat(64), composer_sha256: await sha256(bytes("{}")),
    files: await Promise.all(files.map(async (path) => ({
      path, before_sha256: await sha256(bytes("before")),
      after_sha256: await sha256(bytes("after")), content_base64: btoa("after"),
    }))),
  };
  const apply = () => updateProject(root, bundle, "update", journal);
  const read = (path: string) => new TextDecoder().decode(content.get(path));
  return { root, content, bundle, apply, read, journal };
}

describe("accepted local update", () => {
  it("writes the approved bytes and safely repeats an already completed update", async () => {
    const state = await setup();
    await state.apply();
    await state.apply();
    expect(files.map(state.read)).toEqual(["after", "after"]);
    expect(await state.journal.load("update")).toBeUndefined();
  });

  it("rejects a conflicting local edit before writing any file", async () => {
    const state = await setup();
    state.content.set(files[1], bytes("user edit"));
    await expect(state.apply()).rejects.toThrow("Local changes");
    expect(files.map(state.read)).toEqual(["before", "user edit"]);
  });

  it("restores completed writes after failure and permits retry", async () => {
    const state = await setup(files[1]);
    await expect(state.apply()).rejects.toThrow("Write interrupted");
    expect(files.map(state.read)).toEqual(["before", "before"]);
    await state.apply();
    expect(files.map(state.read)).toEqual(["after", "after"]);
  });

  it("recovers a partially applied update only with its journal", async () => {
    const state = await setup();
    state.content.set(files[0], bytes("after"));
    await expect(state.apply()).rejects.toThrow("Some files are already updated");
    await state.journal.save("update", {
      directory: state.root, originals: Object.fromEntries(files.map((path) => [path, bytes("before")])),
    });
    await state.apply();
    expect(files.map(state.read)).toEqual(["after", "after"]);
  });

  it("rejects an unsafe path before touching the project", async () => {
    const state = await setup();
    state.bundle.files[1].path = "../Outside.php";
    await expect(state.apply()).rejects.toThrow("path");
    expect(files.map(state.read)).toEqual(["before", "before"]);
  });
});
