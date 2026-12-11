import { expect, test, vi } from "vitest";
import { __setWorkerFactory, bootWorker, pyodideFetch } from "./client";
import { isUnsaved, markSaved, writeCount } from "./unsaved";

// The client keeps one worker until a boot fails, so each construction makes a fresh fake;
// the tests talk to the newest. `posted` collects what every fake was sent.
type Listener = (e: Event) => void;
const posted: { type: string; id: number; path: string; query: string }[] = [];
const fakes: { listeners: Record<string, Listener[]>; terminate: ReturnType<typeof vi.fn> }[] = [];
__setWorkerFactory(() => {
  // By event type: "message" carries replies, "error" is the worker itself failing.
  const listeners: Record<string, Listener[]> = {};
  const fake = {
    listeners,
    postMessage(msg: { type: string; id: number; path: string; query: string }) {
      posted.push(msg);
    },
    addEventListener(t: string, l: Listener, opts?: AddEventListenerOptions) {
      listeners[t] = [...(listeners[t] ?? []), l];
      opts?.signal?.addEventListener("abort", () => {
        listeners[t] = listeners[t].filter((x) => x !== l);
      });
    },
    terminate: vi.fn(),
  };
  fakes.push(fake);
  return fake as unknown as Worker;
});
const current = () => fakes[fakes.length - 1];

function reply(data: Record<string, unknown>) {
  for (const l of current().listeners.message ?? []) l({ data } as MessageEvent);
}

function crash(message: string) {
  for (const l of current().listeners.error ?? []) l({ message } as ErrorEvent);
}

function respond(id: number, body: string, status = 200) {
  reply({ type: "response", id, status, headers: [["content-type", "application/json"]], body });
}

test("pyodideFetch resolves a Response from a worker response message", async () => {
  const req = pyodideFetch("GET", "households");
  const sent = posted.at(-1);
  if (!sent) throw new Error("nothing posted");
  respond(sent.id, '{"ok":true}');
  const res = await req;
  expect(res.status).toBe(200);
  expect(await res.json()).toEqual({ ok: true });
});

test("sends the query string apart from the path, as ASGI expects", () => {
  posted.length = 0;
  void pyodideFetch("GET", "tax-config?year=2026&country=NL");
  expect(posted[0]).toMatchObject({ path: "/api/tax-config", query: "year=2026&country=NL" });
  respond(posted[0].id, "{}");
});

test("posts one request at a time and drops queued ones whose signal aborted", async () => {
  posted.length = 0;
  const first = new AbortController();
  const second = new AbortController();
  const a = pyodideFetch("POST", "project", {}, first.signal);
  const b = pyodideFetch("POST", "project", {}, second.signal);
  const c = pyodideFetch("POST", "project");
  // Only the first reaches the single-threaded worker; the rest wait on the main thread.
  expect(posted).toHaveLength(1);
  const [inFlight] = posted;

  first.abort(); // in flight: cannot be interrupted, only stops waiting
  second.abort(); // queued: never posted at all
  await expect(a).rejects.toMatchObject({ name: "AbortError" });
  await expect(b).rejects.toMatchObject({ name: "AbortError" });
  expect(posted).toHaveLength(1);

  // The abandoned result arrives, is ignored, and frees the worker for the next request.
  respond(inFlight.id, '{"stale":true}');
  expect(posted).toHaveLength(2);
  respond(posted[1].id, '{"fresh":true}');
  expect(await (await c).json()).toEqual({ fresh: true });
});

test("rejects at once when the signal has already aborted", async () => {
  posted.length = 0;
  const done = new AbortController();
  done.abort();
  await expect(pyodideFetch("GET", "meta", undefined, done.signal)).rejects.toMatchObject({
    name: "AbortError",
  });
  expect(posted).toHaveLength(0);
});

test("resolves a 204 with no body, as every DELETE returns", async () => {
  posted.length = 0;
  const req = pyodideFetch("DELETE", "households/1/all");
  respond(posted[0].id, "", 204);
  const res = await req;
  expect(res.status).toBe(204);
  expect(res.ok).toBe(true);
});

// A 4xx is the one answer sure to have written nothing: a 500 or a worker error may
// come after the commit.
test.each([
  ["a 422", { type: "response", status: 422 }, false],
  ["a 200", { type: "response", status: 200 }, true],
  ["a 500", { type: "response", status: 500 }, true],
  ["a worker error", { type: "error", message: "boom" }, true],
])("a PUT answered by %s marks edits unsaved: %s", async (_name, answer, after) => {
  vi.stubGlobal("addEventListener", vi.fn());
  vi.stubGlobal("removeEventListener", vi.fn());
  const req = pyodideFetch("PUT", "households/1", { name: "Hidde" });
  const { id } = posted.at(-1) as { id: number };
  reply({ id, headers: [], body: "{}", ...answer });
  await req.catch(() => {});
  expect(isUnsaved()).toBe(after);
  markSaved(writeCount());
  expect(isUnsaved()).toBe(false);
  vi.unstubAllGlobals();
});

// Without these the browser build hangs with no error: every later request waits behind
// one that will never be answered.
test("a request the worker fails rejects, and the next queued one still runs", async () => {
  posted.length = 0;
  const a = pyodideFetch("POST", "project");
  const b = pyodideFetch("POST", "project");
  expect(posted).toHaveLength(1);
  reply({ type: "error", id: posted[0].id, message: "boom" });
  await expect(a).rejects.toThrow("boom");
  expect(posted).toHaveLength(2);
  respond(posted[1].id, '{"ok":true}');
  expect(await (await b).json()).toEqual({ ok: true });
});

test("an uncaught error in the worker rejects the request in flight and frees the queue", async () => {
  posted.length = 0;
  const a = pyodideFetch("POST", "project");
  const b = pyodideFetch("POST", "project");
  crash("worker crashed");
  await expect(a).rejects.toThrow("worker crashed");
  expect(posted).toHaveLength(2);
  respond(posted[1].id, "{}");
  expect((await b).status).toBe(200);
});

test.each([
  ["an error reply with no id", () => reply({ type: "error", message: "no wasm" })],
  ["an uncaught worker error", () => crash("no wasm")],
])("a boot that fails on %s retries in a new worker", async (_name, fail) => {
  vi.stubGlobal("location", { href: "https://example.org/" });
  const failed = bootWorker(() => {});
  const dead = current();
  fail();
  await expect(failed).rejects.toThrow("no wasm");
  expect(dead.terminate).toHaveBeenCalled();

  posted.length = 0;
  const retry = bootWorker(() => {});
  expect(current()).not.toBe(dead);
  expect(posted).toMatchObject([{ type: "init" }]);
  reply({ type: "progress", stage: "ready" });
  await retry;
  vi.unstubAllGlobals();
});

test("after boot, an uncaught error fails only the request in flight", async () => {
  // The worker the previous test booted is live: boot's own listeners must be gone.
  const live = current();
  posted.length = 0;
  const a = pyodideFetch("POST", "project");
  crash("boom");
  await expect(a).rejects.toThrow("boom");
  expect(live.terminate).not.toHaveBeenCalled();
  const b = pyodideFetch("POST", "project");
  respond(posted[1].id, "{}");
  expect((await b).status).toBe(200);
});
