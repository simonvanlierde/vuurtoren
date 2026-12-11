import { expect, test, vi } from "vitest";

// Own file: client.test.ts swaps the factory out at import, and this checks the real one.
test("the worker starts from a blob: module that imports the absolute worker URL", async () => {
  vi.stubGlobal("location", { href: "https://example.org/vuurtoren/" });
  const createObjectURL = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:x");
  const started: [string, WorkerOptions][] = [];
  vi.stubGlobal(
    "Worker",
    class {
      constructor(url: string, options: WorkerOptions) {
        started.push([url, options]);
      }
      addEventListener() {}
      postMessage() {}
    },
  );
  const { bootWorker } = await import("./client");
  void bootWorker(() => {});
  expect(started).toEqual([["blob:x", { type: "module" }]]);
  const blob = createObjectURL.mock.calls[0]?.[0] as Blob;
  expect(await blob.text()).toMatch(/^import "https:\/\/example\.org\/[^"]*worker[^"]*";$/);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
