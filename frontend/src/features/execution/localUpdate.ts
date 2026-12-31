import type { LocalUpdate } from "../../api/execution";

type Writable = { write(data: ArrayBuffer): Promise<void>; close(): Promise<void>; abort(): Promise<void> };
export type LocalFile = { getFile(): Promise<Blob>; createWritable(): Promise<Writable> };
export type LocalDirectory = {
  name: string;
  queryPermission?(options: { mode: "readwrite" }): Promise<PermissionState>;
  isSameEntry(other: LocalDirectory): Promise<boolean>;
  getDirectoryHandle(name: string): Promise<LocalDirectory>;
  getFileHandle(name: string): Promise<LocalFile>;
};

const picker = globalThis as typeof globalThis & {
  showDirectoryPicker?: (opts: { mode: "readwrite" }) => Promise<LocalDirectory>;
};
export const localUpdateAvailable = () => Boolean(picker.showDirectoryPicker && navigator.locks);
export const pickLocalProject = () => picker.showDirectoryPicker!({ mode: "readwrite" });

const hashPattern = /^[0-9a-f]{64}$/;
const gitPattern = /^[0-9a-f]{40}$/;

export async function sha256(bytes: ArrayBuffer) {
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
    (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function parts(path: string) {
  const names = path.split("/");
  if (!path.toLowerCase().endsWith(".php") || path.toLowerCase().startsWith("database/migrations/")
      || !names.every((name) => /^[a-z0-9_][a-z0-9_. -]*$/i.test(name)
        && !/[. ]$/.test(name) && !/^(vendor|node_modules)$/i.test(name))) {
    throw new Error("The accepted delivery contains a path that this local updater does not support.");
  }
  return names;
}

async function read(directory: LocalDirectory, names: string[]) {
  let parent = directory;
  for (const name of names.slice(0, -1)) parent = await parent.getDirectoryHandle(name);
  const file = await parent.getFileHandle(names[names.length - 1]);
  const snapshot = await file.getFile();
  if (snapshot.size > 2 * 1024 * 1024) throw new Error("A local file exceeds the update size limit.");
  const bytes = await snapshot.arrayBuffer();
  return { file, bytes, digest: await sha256(bytes) };
}

async function write(file: LocalFile, bytes: ArrayBuffer, expectedDigest: string, path: string) {
  const stream = await file.createWritable();
  try {
    await stream.write(bytes);
    if (await sha256(await (await file.getFile()).arrayBuffer()) !== expectedDigest) {
      throw new Error(`Local changes detected in ${path}.`);
    }
    await stream.close();
  } catch (error) {
    await stream.abort().catch(() => undefined);
    throw error;
  }
}

type SavedUpdate = { directory: LocalDirectory; originals: Record<string, ArrayBuffer> };
export type UpdateJournal = {
  load(key: string): Promise<SavedUpdate | undefined>;
  save(key: string, record: SavedUpdate): Promise<void>;
  clear(key: string): Promise<void>;
};

async function journalRequest<T>(mode: IDBTransactionMode, operation: (store: IDBObjectStore) => IDBRequest<T>, name = "pending") {
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const opening = indexedDB.open("iap-local-deliveries", 2);
    opening.onupgradeneeded = () => {
      for (const store of ["pending", "handoff"]) {
        if (!opening.result.objectStoreNames.contains(store)) opening.result.createObjectStore(store);
      }
    };
    opening.onsuccess = () => resolve(opening.result);
    opening.onerror = () => reject(opening.error);
  });
  try {
    return await new Promise<T>((resolve, reject) => {
      const tx = db.transaction(name, mode);
      const request = operation(tx.objectStore(name));
      tx.oncomplete = () => resolve(request.result);
      tx.onabort = () => reject(tx.error ?? new Error("Could not save local update recovery data."));
    });
  } finally {
    db.close();
  }
}

export type LocalHandoff = { directory: LocalDirectory; applied: boolean };
export const loadLocalHandoff = (key: string): Promise<LocalHandoff | undefined> =>
  journalRequest("readonly", (store) => store.get(key), "handoff");
export const saveLocalHandoff = async (key: string, value: LocalHandoff) => {
  await journalRequest("readwrite", (store) => store.put(value, key), "handoff");
};
export const clearLocalHandoff = async (key: string) => {
  await journalRequest("readwrite", (store) => store.delete(key), "handoff");
};

const browserJournal: UpdateJournal = {
  load: (key) => journalRequest("readonly", (store) => store.get(key)),
  save: async (key, value) => { await journalRequest("readwrite", (store) => store.put(value, key)); },
  clear: async (key) => { await journalRequest("readwrite", (store) => store.delete(key)); },
};

export async function updateProject(directory: LocalDirectory, bundle: LocalUpdate, key: string, journal: UpdateJournal) {
  if (!gitPattern.test(bundle.head_commit) || !hashPattern.test(bundle.diff_sha256) || !bundle.files.length) {
    throw new Error("The accepted local update has an invalid identity.");
  }
  if ((await read(directory, ["composer.json"])).digest !== bundle.composer_sha256) {
    throw new Error("This folder’s composer.json differs from the reviewed project.");
  }
  const pending = await journal.load(key);
  if (pending && !await directory.isSameEntry(pending.directory)) {
    throw new Error("Select the same folder to resume the interrupted update.");
  }
  const seen = new Set<string>();
  const files = [];
  let totalBytes = 0;
  for (const item of bundle.files) {
    const names = parts(item.path);
    const normalized = item.path.toLowerCase();
    if (seen.has(normalized) || !hashPattern.test(item.before_sha256) || !hashPattern.test(item.after_sha256)) {
      throw new Error("The accepted update contains an invalid file entry.");
    }
    seen.add(normalized);
    const bytes = Uint8Array.from(atob(item.content_base64), (character) => character.charCodeAt(0)).buffer;
    if (await sha256(bytes) !== item.after_sha256) throw new Error(`Update bytes did not match ${item.path}.`);
    const current = await read(directory, names);
    totalBytes += current.bytes.byteLength + bytes.byteLength;
    if (totalBytes > 2 * 1024 * 1024) throw new Error("The local update exceeds the supported size limit.");
    if (current.digest !== item.before_sha256 && current.digest !== item.after_sha256) {
      throw new Error(`Local changes in ${item.path} conflict with the reviewed delivery.`);
    }
    files.push({ item, names, bytes, current });
  }
  if (files.every(({ item, current }) => current.digest === item.after_sha256)) {
    if (pending) await journal.clear(key);
    return;
  }
  if (!pending && files.some(({ item, current }) => current.digest === item.after_sha256)) {
    throw new Error("Some files are already updated. Review the folder before applying the remaining files.");
  }
  const originals = pending?.originals ?? Object.fromEntries(files.map(({ item, current }) => [item.path, current.bytes]));
  for (const { item } of files) {
    const original = originals[item.path];
    if (!original || await sha256(original) !== item.before_sha256) {
      throw new Error(`Recovery data did not match ${item.path}.`);
    }
  }
  if (!pending) await journal.save(key, { directory, originals });
  try {
    for (const { item, names, bytes } of files) {
      const current = await read(directory, names);
      if (current.digest === item.after_sha256) continue;
      if (current.digest !== item.before_sha256) throw new Error(`Local changes detected in ${item.path}.`);
      await write(current.file, bytes, item.before_sha256, item.path);
      if ((await read(directory, names)).digest !== item.after_sha256) throw new Error(`Could not verify ${item.path}.`);
    }
  } catch (error) {
    for (const { item, names } of files.slice().reverse()) {
      const current = await read(directory, names);
      if (current.digest === item.after_sha256) {
        await write(current.file, originals[item.path], item.after_sha256, item.path);
      }
    }
    throw error;
  }
  await journal.clear(key);
}

export const applyLocalUpdate = (directory: LocalDirectory, bundle: LocalUpdate, key: string) =>
  navigator.locks.request("iap-local-project-update", () => updateProject(directory, bundle, key, browserJournal));
