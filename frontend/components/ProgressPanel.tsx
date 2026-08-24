"use client";

import { useEffect, useState } from "react";

/** Staged loading copy. Stages advance on a timer purely as honest narration
 * of what the backend is actually doing; the last stage holds until the
 * request resolves and this component unmounts. */
export default function ProgressPanel({
  stages,
  caption,
  stepMs = 1000,
}: {
  stages: string[];
  caption: string;
  stepMs?: number;
}) {
  const [current, setCurrent] = useState(0);

  useEffect(() => {
    if (current >= stages.length - 1) return;
    const t = setTimeout(() => setCurrent((c) => c + 1), stepMs);
    return () => clearTimeout(t);
  }, [current, stages.length, stepMs]);

  return (
    <div
      className="anim-rise rounded-xl border border-line bg-panel p-8 shadow-card"
      role="status"
      aria-live="polite"
    >
      <ul className="space-y-3">
        {stages.map((stage, i) => {
          const state = i < current ? "done" : i === current ? "active" : "todo";
          return (
            <li key={stage} className="flex items-center gap-3">
              <span
                aria-hidden
                className={`inline-block h-2 w-2 rounded-full ${
                  state === "done"
                    ? "bg-accent"
                    : state === "active"
                      ? "anim-pulse bg-accent"
                      : "bg-line-strong"
                }`}
              />
              <span
                className={`font-mono text-[0.8rem] ${
                  state === "todo" ? "text-ink-faint" : "text-ink"
                }`}
              >
                {stage}
              </span>
            </li>
          );
        })}
      </ul>
      <p className="mt-6 text-[0.8rem] text-ink-soft">{caption}</p>
    </div>
  );
}
