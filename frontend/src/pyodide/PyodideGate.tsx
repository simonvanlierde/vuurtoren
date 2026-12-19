import { type ReactNode, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { type MsgKey, useT } from "../lib/i18n";
import { PYODIDE } from "./flag";

/** `boot`: the engine did not start (most often the CDN). `reset`: it started, but the
 * example household could not be removed. */
type Failure = "boot" | "reset";
type Phase = "idle" | "loading" | "ready" | Failure;

/** The ways in, and the view each lands on. Only the example keeps the seeded household. */
const WAYS = {
  example: { label: "demo.gate.start", hash: "#plan" },
  empty: { label: "demo.gate.empty", hash: "#today" },
  import: { label: "demo.gate.import", hash: "#settings/import" },
} as const satisfies Record<string, { label: MsgKey; hash: string }>;
type Way = keyof typeof WAYS;

/** The status line for a worker stage. `ready` arrives before the gate is done (the empty
 * ways still clear the example), so it keeps the last stage's message. */
export function statusKey(stage: string, way: Way): MsgKey {
  if ((stage === "seed" || stage === "ready") && way !== "example") {
    return "demo.gate.loading.empty";
  }
  return `demo.gate.loading.${stage === "ready" ? "seed" : stage}` as MsgKey;
}

/** The ways in, under the reason the last try failed, if it did. Any way retries a failed
 * boot, so a visitor is never stuck on the one that failed. */
export function GateActions({
  failure,
  loading,
  onStart,
}: {
  failure: Failure | null;
  loading: boolean;
  onStart: (way: Way) => void;
}) {
  const t = useT();
  return (
    <>
      {failure && (
        <p role="alert" className="mt-8 text-brick">
          {t(failure === "boot" ? "demo.gate.error" : "demo.gate.resetError")}
        </p>
      )}
      <div className="mt-8 flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:justify-center">
        {(Object.keys(WAYS) as Way[]).map((w) => (
          // Stays mounted while loading, aria-disabled rather than disabled, so a keyboard
          // user's focus stays on it instead of dropping to <body> (WCAG 2.4.3).
          <Button
            key={w}
            type="button"
            onClick={() => onStart(w)}
            variant={w === "example" ? "emphasis" : "outline"}
            aria-disabled={loading}
            className="aria-disabled:opacity-50"
          >
            {t(WAYS[w].label)}
          </Button>
        ))}
      </div>
    </>
  );
}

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
    let client: typeof import("./client");
    try {
      // Dynamic, like api.ts's import: a static one here kept the worker in its own
      // chunk's graph and shipped it with the server build.
      client = await import("./client");
      if (!booted.current) {
        await client.bootWorker((s) => (s === "error" ? setPhase("boot") : setStage(s)));
        booted.current = true;
      }
    } catch {
      setPhase("boot");
      return;
    }
    const { pyodideFetch } = client;
    if (next !== "example") {
      try {
        // The boot always seeds the example; the same reset as Settings' "Start with an
        // empty household" removes it.
        const res = await pyodideFetch("GET", "households");
        if (!res.ok) throw new Error(`GET households: ${res.status}`);
        for (const { id } of (await res.json()) as { id: number }[]) {
          const del = await pyodideFetch("DELETE", `households/${id}/all`);
          if (!del.ok) throw new Error(`DELETE household ${id}: ${del.status}`);
        }
      } catch (e) {
        console.error(e);
        setPhase("reset");
        return;
      }
    }
    // The example lands on the plan, its point; a deep link keeps its view. Set before
    // App mounts, which reads the hash once; replace, so Back leaves the site.
    if (next !== "example" || !location.hash) history.replaceState(null, "", WAYS[next].hash);
    setPhase("ready");
  }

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
      <GateActions
        failure={phase === "boot" || phase === "reset" ? phase : null}
        loading={loading}
        onStart={start}
      />
      {/* Mounted before it has anything to say, so the first stage is announced too. */}
      <p role="status" className="mt-4 min-h-5 text-sm">
        {loading && (
          <span className="animate-pulse motion-reduce:animate-none">
            {t(statusKey(stage, way))}
          </span>
        )}
      </p>
    </div>
  );
}
