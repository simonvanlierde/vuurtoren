import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { onHouseholdSaved } from "./api";

/** A mutation shaped like the ones in `api.ts`: a write invalidates in `onSettled`.
 * Resolves once the cache's batched notifications have gone out. */
async function run(client: QueryClient, opts: { fails?: boolean; writes?: boolean }) {
  await client
    .getMutationCache()
    .build(client, {
      mutationFn: async () => {
        if (opts.fails) throw new Error("422");
        return {};
      },
      onSettled: opts.writes ? () => client.invalidateQueries() : undefined,
    })
    .execute(undefined)
    .catch(() => undefined);
  await new Promise((resolve) => setTimeout(resolve, 0));
}

describe("onHouseholdSaved", () => {
  it("fires on a successful write only", async () => {
    const client = new QueryClient();
    // An observed query, as the app always has on screen: a write refetches it, which
    // clears its invalidated flag, so the next write invalidates it again.
    const observer = new QueryObserver(client, { queryKey: ["people"], queryFn: () => [] });
    const unobserve = observer.subscribe(() => undefined);
    let saved = 0;
    const stop = onHouseholdSaved(client, () => {
      saved += 1;
    });
    // A refused save (a 422) changed nothing, and a computation writes nothing.
    await run(client, { writes: true, fails: true });
    await run(client, { writes: false });
    expect(saved).toBe(0);
    await run(client, { writes: true });
    expect(saved).toBe(1);
    stop();
    await run(client, { writes: true });
    expect(saved).toBe(1);
    unobserve();
  });
});
