import { readFileSync } from "node:fs";
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { onHouseholdSaved, WRITES } from "./api";

/** A mutation shaped like the ones in `api.ts`. A write carries `WRITES` and refetches
 * everything in `onSettled`. `wait` holds the mutation open until it resolves. */
function start(
  client: QueryClient,
  opts: { writes?: boolean; fails?: boolean; wait?: Promise<void> },
) {
  return client
    .getMutationCache()
    .build(client, {
      meta: opts.writes ? WRITES : undefined,
      mutationFn: async () => {
        await opts.wait;
        if (opts.fails) throw new Error("422");
        return {};
      },
      onSettled: opts.writes ? () => client.invalidateQueries() : undefined,
    })
    .execute(undefined)
    .catch(() => undefined);
}

/** Lets the cache's batched notifications go out. */
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

function setup(queryFn: () => unknown = () => []) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // An observed query, as the app always has on screen, so a write refetches it.
  new QueryObserver(client, { queryKey: ["people"], queryFn }).subscribe(() => undefined);
  let saved = 0;
  const stop = onHouseholdSaved(client, () => {
    saved += 1;
  });
  return { client, stop, saved: () => saved };
}

describe("onHouseholdSaved", () => {
  it("fires on a successful write only", async () => {
    const { client, stop, saved } = setup();
    await start(client, { writes: true, fails: true });
    await start(client, { writes: false });
    await flush();
    expect(saved()).toBe(0);
    await start(client, { writes: true });
    await flush();
    expect(saved()).toBe(1);
    stop();
    await start(client, { writes: true });
    await flush();
    expect(saved()).toBe(1);
  });

  /** A save whose refetch is held open, so another mutation can settle during it. */
  async function duringRefetch(save: { fails?: boolean }, other: { fails?: boolean }) {
    let release = () => {};
    let held: Promise<void> | undefined;
    const { client, saved } = setup(async () => {
      await held;
      return [];
    });
    await flush();
    held = new Promise((resolve) => {
      release = resolve;
    });
    const saving = start(client, { writes: true, ...save });
    await flush(); // the save has settled and is refetching
    await start(client, { writes: false, ...other });
    release();
    await saving;
    await flush();
    return saved();
  }

  it("ignores a computation that succeeds while a refused save refetches", async () => {
    expect(await duringRefetch({ fails: true }, {})).toBe(0);
  });

  it("counts a good save while a computation fails during its refetch", async () => {
    expect(await duringRefetch({}, { fails: true })).toBe(1);
  });

  it("counts a good save after a save whose refetch failed", async () => {
    let refetchFails = false;
    const { client, saved } = setup(() => {
      if (refetchFails) throw new Error("500");
      return [];
    });
    await flush();
    refetchFails = true;
    await start(client, { writes: true });
    refetchFails = false;
    await start(client, { writes: true });
    await flush();
    expect(saved()).toBe(2);
  });
});

describe("the write hooks", () => {
  it("every mutation that refetches everything is tagged as a write", () => {
    const source = readFileSync(new URL("./api.ts", import.meta.url), "utf8");
    const blocks = source
      .split("useMutation({")
      .slice(1)
      .map((b) => b.slice(0, b.indexOf("});")));
    const refetching = blocks.filter((b) => b.includes("invalidateQueries"));
    expect(refetching.length).toBeGreaterThan(0);
    for (const block of refetching) expect(block).toContain("meta: WRITES");
    // And nothing outside these hooks refetches everything.
    expect(source.split("invalidateQueries").length - 1).toBe(refetching.length);
  });
});
