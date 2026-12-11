import { beforeEach, expect, test, vi } from "vitest";

// The flag drives a window beforeunload listener; vitest runs in node, so stand in an EventTarget.
const win = new EventTarget();
vi.stubGlobal("addEventListener", win.addEventListener.bind(win));
vi.stubGlobal("removeEventListener", win.removeEventListener.bind(win));
const { isUnsaved, noteSuccess } = await import("./unsaved");

function reloadAsks() {
  const e = new Event("beforeunload", { cancelable: true });
  win.dispatchEvent(e);
  return e.defaultPrevented;
}

beforeEach(() => noteSuccess("GET", "export"));

test.each([
  ["PUT", "accounts/3", true],
  ["POST", "scenarios", true],
  ["DELETE", "flows/2", true],
  ["POST", "refresh-prices", true],
  ["POST", "project", false],
  ["POST", "reporting/fbar", false],
  ["GET", "accounts", false],
])("%s %s from clean marks unsaved: %s", (method, path, after) => {
  noteSuccess(method, path);
  expect(isUnsaved()).toBe(after);
  expect(reloadAsks()).toBe(after);
});

test.each([
  ["GET", "export"],
  ["POST", "import"],
  ["DELETE", "households/1/all"],
])("%s %s clears unsaved edits", (method, path) => {
  noteSuccess("PUT", "households/1");
  expect(reloadAsks()).toBe(true);
  noteSuccess(method, path);
  expect(isUnsaved()).toBe(false);
  expect(reloadAsks()).toBe(false);
});
