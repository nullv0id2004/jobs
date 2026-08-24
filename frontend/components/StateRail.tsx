export type Phase = "upload" | "parsing" | "profile" | "matching" | "results";

const STEPS: { key: "upload" | "profile" | "results"; label: string }[] = [
  { key: "upload", label: "Résumé" },
  { key: "profile", label: "Profile" },
  { key: "results", label: "Roles" },
];

/** Which of the three visible steps a phase belongs to. */
function stepIndex(phase: Phase): number {
  if (phase === "upload" || phase === "parsing") return 0;
  if (phase === "profile" || phase === "matching") return 1;
  return 2;
}

export default function StateRail({ phase }: { phase: Phase }) {
  const active = stepIndex(phase);
  return (
    <ol className="flex items-center gap-3" aria-label="Progress">
      {STEPS.map((step, i) => {
        const state = i < active ? "done" : i === active ? "active" : "todo";
        return (
          <li key={step.key} className="flex items-center gap-3">
            {i > 0 && (
              <span
                aria-hidden
                className={`h-px w-6 sm:w-10 ${
                  i <= active ? "bg-accent" : "bg-line-strong"
                }`}
              />
            )}
            <span
              className={`sysline flex items-center gap-1.5 ${
                state === "active"
                  ? "text-accent-deep"
                  : state === "done"
                    ? "text-ink-soft"
                    : "text-ink-faint"
              }`}
              aria-current={state === "active" ? "step" : undefined}
            >
              <span
                className={
                  state === "active" ? "font-semibold text-accent" : undefined
                }
              >
                {String(i + 1).padStart(2, "0")}
              </span>
              {step.label}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
