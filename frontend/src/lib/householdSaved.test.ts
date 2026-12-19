import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { onHouseholdSaved } from "./api";

describe("onHouseholdSaved", () => {
  it("fires when a save invalidates the cache, not when a query fetches", async () => {
    const client = new QueryClient();
    let saved = 0;
    const stop = onHouseholdSaved(client, () => {
      saved += 1;
    });
    await client.fetchQuery({ queryKey: ["people"], queryFn: () => [] });
    expect(saved).toBe(0);
    await client.invalidateQueries();
    expect(saved).toBeGreaterThan(0);
    stop();
    const before = saved;
    await client.invalidateQueries();
    expect(saved).toBe(before);
  });
});
