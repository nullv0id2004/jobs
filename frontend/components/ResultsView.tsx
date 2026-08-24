"use client";

import { useState } from "react";
import ResultCard, { type ApplyState } from "./ResultCard";
import { ApiRequestError, applyToJob } from "@/lib/api";
import type { MatchResult, ResultsMeta } from "@/lib/types";

export default function ResultsView({
  results,
  meta,
  onEditProfile,
  onStartOver,
}: {
  results: MatchResult[];
  meta: ResultsMeta | null;
  onEditProfile: () => void;
  onStartOver: () => void;
}) {
  const [applyStates, setApplyStates] = useState<Record<string, ApplyState>>({});
  const [highlightId, setHighlightId] = useState<string | null>(null);

  const thin = Boolean(meta?.thin_corpus ?? meta?.thin);
  const shownIds = new Set(results.map((r) => r.job_id));

  function setState(jobId: string, state: ApplyState) {
    setApplyStates((prev) => ({ ...prev, [jobId]: state }));
  }

  async function handleApply(result: MatchResult) {
    setState(result.job_id, { status: "checking" });

    // Open the tab synchronously inside the click gesture so popup blockers
    // allow it; navigate it once liveness is confirmed.
    const tab = typeof window !== "undefined" ? window.open("", "_blank") : null;
    if (tab) tab.opener = null;

    try {
      const { redirect_url } = await applyToJob(result.job_id);
      if (tab) {
        tab.location.href = redirect_url;
      } else {
        window.open(redirect_url, "_blank", "noopener");
      }
      setState(result.job_id, { status: "idle" });
    } catch (err) {
      tab?.close();
      if (err instanceof ApiRequestError && err.status === 409) {
        // The next-best result is normally already one of the ranked cards on
        // this page — highlight it and scroll to it. Only render an extra card
        // when the backend offers a job the page has never shown.
        const nb = err.nextBest ?? null;
        if (nb && shownIds.has(nb.job_id)) {
          setHighlightId(nb.job_id);
          setState(result.job_id, { status: "filled", nextBest: null });
          document
            .getElementById(`job-${nb.job_id}`)
            ?.scrollIntoView({ behavior: "smooth", block: "center" });
        } else {
          setState(result.job_id, { status: "filled", nextBest: nb });
        }
      } else {
        setState(result.job_id, {
          status: "error",
          message:
            err instanceof ApiRequestError
              ? err.message
              : "Something went wrong checking this role — try again.",
        });
      }
    }
  }

  return (
    <div>
      <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="sysline mb-1 text-accent">
            Step 03 · Verified at the source
          </div>
          <h2 className="font-display text-2xl font-semibold tracking-tight">
            {results.length} {results.length === 1 ? "role" : "roles"}, ranked
          </h2>
          <p className="mt-1 font-mono text-[0.75rem] text-ink-soft">
            Every card was checked against the employer's board before display
            {typeof meta?.latency_ms === "number" &&
              ` · matched in ${(meta.latency_ms / 1000).toFixed(1)}s`}
          </p>
        </div>
        <div className="flex gap-2">
          <button
            type="button"
            onClick={onEditProfile}
            className="rounded-lg border border-line-strong px-4 py-2 text-[0.85rem] font-medium text-ink transition-colors hover:border-accent hover:text-accent-deep"
          >
            Edit profile
          </button>
          <button
            type="button"
            onClick={onStartOver}
            className="rounded-lg border border-line-strong px-4 py-2 text-[0.85rem] font-medium text-ink transition-colors hover:border-accent hover:text-accent-deep"
          >
            Start over
          </button>
        </div>
      </div>

      {thin && (
        <div className="anim-rise mb-5 rounded-xl border border-caution/40 bg-caution-wash px-5 py-4 text-[0.9rem] text-caution">
          We found {results.length} strong{" "}
          {results.length === 1 ? "match" : "matches"} rather than 30 — the
          prototype covers a limited set of companies.
        </div>
      )}

      {results.length === 0 ? (
        <div className="anim-rise rounded-xl border border-line bg-panel p-10 text-center shadow-card">
          <h3 className="font-display text-xl font-semibold tracking-tight">
            No strong matches in the current corpus
          </h3>
          <p className="mx-auto mt-2 max-w-md text-[0.9rem] text-ink-soft">
            The prototype covers a limited set of companies. Try widening the
            profile — add locations, enable remote, or adjust the function —
            and search again.
          </p>
          <button
            type="button"
            onClick={onEditProfile}
            className="font-display mt-5 rounded-lg bg-accent px-6 py-2.5 font-semibold text-white transition-colors hover:bg-accent-deep"
          >
            Edit profile
          </button>
        </div>
      ) : (
        <ol className="space-y-4">
          {results.map((result, i) => {
            const state = applyStates[result.job_id] ?? { status: "idle" };
            const nextBest = state.status === "filled" ? state.nextBest : null;
            return (
              <li key={result.job_id} id={`job-${result.job_id}`} className="space-y-4">
                <ResultCard
                  result={result}
                  state={state}
                  onApply={handleApply}
                  stagger={Math.min(i, 8)}
                  eyebrow={
                    highlightId === result.job_id ? "Next best match" : undefined
                  }
                />
                {nextBest && (
                  <ResultCard
                    result={nextBest}
                    state={applyStates[nextBest.job_id] ?? { status: "idle" }}
                    onApply={handleApply}
                    eyebrow="Next best match"
                  />
                )}
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}
