import { beforeEach, expect, test, vi } from "vitest";

// The flag drives a window beforeunload listener; vitest runs in node, so stand in an EventTarget.
const win = new EventTarget();
vi.stubGlobal("addEventListener", win.addEventListener.bind(win));
vi.stubGlobal("removeEventListener", win.removeEventListener.bind(win));
const { isUnsaved, markSaved, noteResponse, writeCount } = await import("./unsaved");

function reloadAsks() {
  const e = new Event("beforeunload", { cancelable: true });
  win.dispatchEvent(e);
  return e.defaultPrevented;
}

beforeEach(() => markSaved(writeCount()));

test.each([
  ["PUT", "accounts/3", true],
  ["POST", "scenarios", true],
  ["DELETE", "flows/2", true],
  ["POST", "refresh-prices", true],
  ["POST", "import/apply", true],
  ["POST", "import/actual/preview", false],
  ["POST", "import/sure/preview", false],
  ["POST", "project", false],
  ["POST", "reporting/fbar", false],
  ["GET", "accounts", false],
  ["GET", "export", false],
])("%s %s from clean marks unsaved: %s", (method, path, after) => {
  noteResponse(method, path, 200);
  expect(isUnsaved()).toBe(after);
  expect(reloadAsks()).toBe(after);
});

test.each([
  ["POST", "import"],
  ["DELETE", "households/1/all"],
])("a successful %s %s clears unsaved edits, a failed one does not", (method, path) => {
  noteResponse("PUT", "households/1", 200);
  noteResponse(method, path, 409);
  expect(reloadAsks()).toBe(true);
  noteResponse(method, path, 200);
  expect(isUnsaved()).toBe(false);
  expect(reloadAsks()).toBe(false);
  noteResponse("PUT", "households/1", 200);
  noteResponse(method, path, 500);
  expect(isUnsaved()).toBe(true);
});

test("an export clears only when no write landed while it ran", () => {
  noteResponse("PUT", "households/1", 200);
  const atExport = writeCount();
  noteResponse("PUT", "accounts/2", 200);
  markSaved(atExport);
  expect(isUnsaved()).toBe(true);
  markSaved(writeCount());
  expect(isUnsaved()).toBe(false);
  expect(reloadAsks()).toBe(false);
});
