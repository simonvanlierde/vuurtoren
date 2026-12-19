import { type ReactNode, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { type MsgKey, useT } from "../lib/i18n";
import { PYODIDE } from "./flag";

type Phase = "idle" | "loading" | "ready" | "error";

/** The ways in, and the view each lands on. Only the example keeps the seeded household. */
const WAYS = {
  example: { label: "demo.gate.start", hash: "#plan" },
  empty: { label: "demo.gate.empty", hash: "#today" },
  import: { label: "demo.gate.import", hash: "#settings/import" },
} as const satisfies Record<string, { label: MsgKey; hash: string }>;
type Way = keyof typeof WAYS;

/** Browser build only: names the product and gates the app behind one of the `WAYS`, a
 * click that lazy-boots the Pyodide worker (tens of MB), showing progress. The server
 * build (PYODIDE=false) renders children straight through. Hooks run unconditionally, before any branch. */
export function PyodideGate({ children }: { children: ReactNode }) {
  const t = useT();
  const [phase, setPhase] = useState<Phase>("idle");
  const [stage, setStage] = useState<string>("runtime");
  const [way, setWay] = useState<Way>("example");
  const booted = useRef(false);

  // The start button unmounts with the gate, so hand focus to the app's content rather
  // than letting it fall back to <body> (WCAG 2.4.3).
  useEffect(() => {
    // A view that placed focus itself (Settings on the import path) keeps it.
    const main = document.querySelector<HTMLElement>("main");
    if (PYODIDE && phase === "ready" && !main?.contains(document.activeElement)) main?.focus();
  }, [phase]);

  if (!PYODIDE || phase === "ready") return <>{children}</>;

  async function start(next: Way) {
    if (phase === "loading") return;
    setWay(next);
    setPhase("loading");
    try {
      // Dynamic, like api.ts's import: a static one here kept the worker in its own
      // chunk's graph and shipped it with the server build.
      const { bootWorker, pyodideFetch } = await import("./client");
      if (!booted.current) {
        await bootWorker((s) => (s === "error" ? setPhase("error") : setStage(s)));
        booted.current = true;
      }
      if (next !== "example") {
        // The boot always seeds the example; the same reset as Settings' "Start with an
        // empty household" removes it.
        const res = await pyodideFetch("GET", "households");
        if (!res.ok) throw new Error(`GET households: ${res.status}`);
        for (const { id } of (await res.json()) as { id: number }[]) {
          const del = await pyodideFetch("DELETE", `households/${id}/all`);
          if (!del.ok) throw new Error(`DELETE household ${id}: ${del.status}`);
        }
      }
      // The example lands on the plan, its point; a deep link keeps its view. Set before
      // App mounts, which reads the hash once; replace, so Back leaves the site.
      if (next !== "example" || !location.hash) history.replaceState(null, "", WAYS[next].hash);
      setPhase("ready");
    } catch {
      setPhase("error");
    }
  }

  const loadingKey = (
    stage === "seed" && way !== "example" ? "demo.gate.loading.empty" : `demo.gate.loading.${stage}`
  ) as MsgKey;
  const loading = phase === "loading";
  return (
    // Centred text is hard to read in long lines on a phone, so it centres from `sm` up.
    <div aria-busy={loading} className="mx-auto max-w-prose px-4 py-16 sm:text-center">
      <h1 className="font-display text-2xl font-bold">{t("demo.gate.title")}</h1>
      <p className="mt-4 text-lg">{t("demo.gate.lede")}</p>
      <p className="mt-4">{t("demo.gate.proof")}</p>
      <p className="mt-4 text-ink-navy/70 dark:text-paper/70">{t("demo.gate.body")}</p>
      <p className="mt-2 text-ink-navy/70 dark:text-paper/70">{t("demo.gate.keep")}</p>
      {/* A phone has no Network tab to open. */}
      <p className="mt-2 hidden text-ink-navy/70 sm:block dark:text-paper/70">
        {t("demo.gate.network")}
      </p>
      {phase === "error" ? (
        <div className="mt-8 space-y-3">
          <p role="alert" className="text-brick">
            {t("demo.gate.error")}
          </p>
          <Button type="button" onClick={() => start(way)} variant="emphasis">
            {t("demo.gate.retry")}
          </Button>
        </div>
      ) : (
        <div className="mt-8 flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:justify-center">
          {(Object.keys(WAYS) as Way[]).map((w) => (
            // Stays mounted while loading, aria-disabled rather than disabled, so a keyboard
            // user's focus stays on it instead of dropping to <body> (WCAG 2.4.3).
            <Button
              key={w}
              type="button"
              onClick={() => start(w)}
              variant={w === "example" ? "emphasis" : "outline"}
              aria-disabled={loading}
              className="aria-disabled:opacity-50"
            >
              {t(WAYS[w].label)}
            </Button>
          ))}
        </div>
      )}
      {/* Mounted before it has anything to say, so the first stage is announced too. */}
      <p role="status" className="mt-4 min-h-5 text-sm">
        {loading && (
          <span className="animate-pulse motion-reduce:animate-none">{t(loadingKey)}</span>
        )}
      </p>
    </div>
  );
}
