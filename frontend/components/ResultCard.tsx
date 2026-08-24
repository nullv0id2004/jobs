"use client";

import { jobDateLine } from "@/lib/dates";
import type { MatchResult } from "@/lib/types";

export type ApplyState =
  | { status: "idle" }
  | { status: "checking" }
  | { status: "filled"; nextBest: MatchResult | null }
  | { status: "error"; message: string };

const SENIORITY_SIGNAL: Record<string, string> = {
  SENIOR_EXPLICIT: "Senior · stated years",
  SENIOR_INFERRED_HIGH: "Senior · strong signals",
  SENIOR_INFERRED_MEDIUM: "Senior · inferred",
};

export default function ResultCard({
  result,
  state,
  onApply,
  eyebrow,
  stagger = 0,
}: {
  result: MatchResult;
  state: ApplyState;
  onApply: (result: MatchResult) => void;
  eyebrow?: string;
  stagger?: number;
}) {
  const filled = state.status === "filled";
  const signal =
    SENIORITY_SIGNAL[result.seniority_outcome] ?? result.seniority_outcome;

  return (
    <article
      className={`anim-rise rounded-xl border bg-panel p-5 shadow-card sm:p-6 ${
        filled ? "border-line opacity-80" : "border-line"
      }`}
      style={{ "--stagger": stagger } as React.CSSProperties}
    >
      {eyebrow && <div className="sysline mb-3 text-accent">{eyebrow}</div>}

      <div className="flex items-start gap-4 sm:gap-5">
        {/* Signature element: the stamped score block. */}
        <div
          className={`flex h-16 w-16 shrink-0 flex-col items-center justify-center rounded-lg border-2 ${
            filled
              ? "border-line-strong text-ink-faint"
              : "border-accent text-accent-deep"
          }`}
          aria-label={`Match score ${result.match_score} out of 100`}
        >
          <span className="font-mono text-[1.35rem] leading-none font-medium">
            {result.match_score}
          </span>
          <span className="sysline mt-1 text-[0.55rem] tracking-[0.14em]">
            match
          </span>
        </div>

        <div className="min-w-0 grow">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-mono text-[0.72rem] text-ink-faint">
              {String(result.rank).padStart(2, "0")}
            </span>
            <h3 className="font-display text-lg leading-snug font-semibold tracking-tight">
              {result.title}
            </h3>
          </div>

          <p className="mt-0.5 text-[0.875rem] text-ink-soft">
            {result.company}
            {result.location && <> · {result.location}</>}
          </p>

          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            <span className="sysline rounded-full border border-line px-2.5 py-1 text-ink-soft">
              {signal}
            </span>
            {result.is_remote && (
              <span className="sysline rounded-full border border-accent/40 bg-accent-wash px-2.5 py-1 text-accent-deep">
                Remote{result.remote_region ? ` · ${result.remote_region}` : ""}
              </span>
            )}
            {result.eligibility_unconfirmed && (
              <span className="sysline rounded-full border border-caution/40 bg-caution-wash px-2.5 py-1 text-caution">
                Confirm work-location eligibility
              </span>
            )}
          </div>

          <p className="mt-3 border-l-2 border-accent/50 pl-3 text-[0.9rem] leading-relaxed">
            {result.reasoning}
          </p>

          <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
            <span className="flex items-center gap-2 font-mono text-[0.75rem] text-ink-soft">
              <span
                aria-hidden
                className={`inline-block h-1.5 w-1.5 rounded-full ${
                  filled ? "bg-line-strong" : "bg-accent"
                }`}
              />
              {jobDateLine(result)}
            </span>

            {!filled && (
              <button
                type="button"
                onClick={() => onApply(result)}
                disabled={state.status === "checking"}
                className="rounded-lg border border-accent px-5 py-2 text-[0.875rem] font-semibold text-accent-deep transition-colors hover:bg-accent hover:text-white disabled:opacity-60"
              >
                {state.status === "checking" ? "Checking it's open…" : "Apply"}
              </button>
            )}
          </div>

          {filled && (
            <div className="mt-3 rounded-lg bg-danger-wash px-4 py-3 text-[0.875rem] text-danger">
              This role has just been filled — it's gone from the employer's
              board since we last checked.
            </div>
          )}
          {state.status === "error" && (
            <div className="mt-3 rounded-lg bg-danger-wash px-4 py-3 text-[0.875rem] text-danger">
              {state.message}
            </div>
          )}
        </div>
      </div>
    </article>
  );
}
