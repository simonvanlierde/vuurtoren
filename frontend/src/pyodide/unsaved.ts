// Whether the browser build holds edits a reload would lose. Its database lives in the
// worker's memory, so an export is the only save. Kept apart from client.ts so App can
// read it without pulling the worker into the server build.

// POSTs that compute an answer and write nothing.
const READ_ONLY = new Set([
  "project",
  "solve",
  "retirement",
  "sweep",
  "sensitivity",
  "tax-explanation",
  "reporting/fbar",
  "import/actual/preview",
  "import/sure/preview",
]);

let dirty = false;
// Counts writes, so an export clears the flag only when none landed while it ran.
let writes = 0;
const listeners = new Set<() => void>();

function warn(e: BeforeUnloadEvent) {
  e.preventDefault();
  // Older Chromium and Android WebView ask only when returnValue is set.
  e.returnValue = true;
}

function set(next: boolean) {
  if (dirty === next) return;
  dirty = next;
  // Listening only while dirty: a beforeunload listener keeps the page out of the bfcache.
  if (dirty) addEventListener("beforeunload", warn);
  else removeEventListener("beforeunload", warn);
  for (const l of listeners) l();
}

/** Records a finished request. `path` has no `/api/` prefix or query; `status` is
 * undefined when the worker failed the request outright. Only a 4xx is sure to have
 * written nothing: a 500 or a worker error may come after the commit, so they count as
 * writes. A successful Import or Start empty clears the flag, because the state is then
 * a file the visitor holds or nothing at all. */
export function noteResponse(method: string, path: string, status?: number) {
  if (method === "GET" || (method === "POST" && READ_ONLY.has(path))) return;
  if (status !== undefined && status >= 400 && status < 500) return;
  writes++;
  const replaced = path === "import" || /^households\/\d+\/all$/.test(path);
  set(!(replaced && status !== undefined && status < 300));
}

/** The write count to pass to `markSaved`, read when the export document arrives. */
export const writeCount = () => writes;

/** Clears the flag once an export taken at `count` writes is handed to the visitor. */
export function markSaved(count: number) {
  if (count === writes) set(false);
}

export const isUnsaved = () => dirty;

export function subscribeUnsaved(l: () => void) {
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
}
