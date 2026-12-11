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
]);

let dirty = false;
const listeners = new Set<() => void>();

function warn(e: BeforeUnloadEvent) {
  e.preventDefault();
}

function set(next: boolean) {
  if (dirty === next) return;
  dirty = next;
  // Listening only while dirty: a beforeunload listener keeps the page out of the bfcache.
  if (dirty) addEventListener("beforeunload", warn);
  else removeEventListener("beforeunload", warn);
  for (const l of listeners) l();
}

/** Records a request the app answered with a 2xx. `path` has no `/api/` prefix or query.
 * Export clears the flag, and so do Import and Start empty: after either one the state is
 * a file the visitor holds or nothing at all. Any other write sets it. */
export function noteSuccess(method: string, path: string) {
  if (method === "GET") {
    if (path === "export") set(false);
  } else if (path === "import" || /^households\/\d+\/all$/.test(path)) {
    set(false);
  } else if (!(method === "POST" && READ_ONLY.has(path))) {
    set(true);
  }
}

export const isUnsaved = () => dirty;

export function subscribeUnsaved(l: () => void) {
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
}
