"use client";

import ChipRow from "./ChipRow";
import {
  FUNCTION_FAMILIES,
  FUNCTION_FAMILY_LABELS,
  SENIORITY_BANDS,
  SENIORITY_BAND_LABELS,
  type CandidateProfile,
  type FunctionFamily,
  type SeniorityBand,
} from "@/lib/types";

const selectClass =
  "w-full rounded-lg border border-line bg-panel px-3 py-2 text-[0.9rem] text-ink focus:border-accent";

export default function ProfileEditor({
  profile,
  onChange,
  onSubmit,
  busy,
}: {
  profile: CandidateProfile;
  onChange: (next: CandidateProfile) => void;
  onSubmit: () => void;
  busy: boolean;
}) {
  function patch(partial: Partial<CandidateProfile>) {
    onChange({ ...profile, ...partial });
  }

  return (
    <section className="anim-rise rounded-xl border border-line bg-panel p-6 shadow-card sm:p-8">
      <div className="mb-6 border-b border-line pb-5">
        <div className="sysline mb-1 text-accent">What we read</div>
        <h2 className="font-display text-2xl font-semibold tracking-tight">
          {profile.current_title ?? "Your profile"}
        </h2>
        <p className="mt-1 text-[0.875rem] text-ink-soft">
          Correct anything before matching — every chip below is editable.
        </p>
      </div>

      <div className="mb-6 grid grid-cols-1 gap-4 sm:grid-cols-2">
        <label className="block">
          <span className="sysline mb-2 block text-ink-soft">Function</span>
          <select
            className={selectClass}
            value={profile.function_family ?? ""}
            onChange={(e) =>
              patch({
                function_family: (e.target.value || null) as FunctionFamily | null,
              })
            }
          >
            <option value="">Not detected</option>
            {FUNCTION_FAMILIES.map((family) => (
              <option key={family} value={family}>
                {FUNCTION_FAMILY_LABELS[family]}
              </option>
            ))}
          </select>
        </label>

        <label className="block">
          <span className="sysline mb-2 block text-ink-soft">Seniority</span>
          <select
            className={selectClass}
            value={profile.seniority_band ?? ""}
            onChange={(e) =>
              patch({
                seniority_band: (e.target.value || null) as SeniorityBand | null,
              })
            }
          >
            <option value="">Not detected</option>
            {SENIORITY_BANDS.map((band) => (
              <option key={band} value={band}>
                {SENIORITY_BAND_LABELS[band]}
              </option>
            ))}
          </select>
        </label>

        <label className="block">
          <span className="sysline mb-2 block text-ink-soft">
            Years of experience
          </span>
          <input
            type="number"
            min={0}
            max={60}
            value={profile.years_experience ?? ""}
            onChange={(e) =>
              patch({
                years_experience:
                  e.target.value === "" ? null : Math.max(0, Number(e.target.value)),
              })
            }
            placeholder="Not stated"
            className={selectClass}
          />
        </label>

        <label className="block">
          <span className="sysline mb-2 block text-ink-soft">
            Country (ISO-2)
          </span>
          <input
            type="text"
            maxLength={2}
            value={profile.country ?? ""}
            onChange={(e) =>
              patch({
                country:
                  e.target.value.trim() === ""
                    ? null
                    : e.target.value.toUpperCase().replace(/[^A-Z]/g, ""),
              })
            }
            placeholder="e.g. IN"
            className={`${selectClass} font-mono uppercase`}
          />
        </label>
      </div>

      <div className="space-y-5">
        <ChipRow
          label="Locations of interest"
          items={profile.locations_of_interest}
          onChange={(next) => patch({ locations_of_interest: next })}
          placeholder="Add a city…"
        />
        <ChipRow
          label="Skills"
          items={profile.skills}
          onChange={(next) => patch({ skills: next })}
          placeholder="Add a skill…"
        />
        <ChipRow
          label="Specialisations"
          items={profile.specialisations}
          onChange={(next) => patch({ specialisations: next })}
          placeholder="Add one…"
        />
      </div>

      <div className="mt-6 flex flex-col gap-4 border-t border-line pt-5 sm:flex-row sm:items-center sm:justify-between">
        <button
          type="button"
          role="switch"
          aria-checked={profile.open_to_remote}
          onClick={() => patch({ open_to_remote: !profile.open_to_remote })}
          className="group inline-flex items-center gap-3"
        >
          <span
            aria-hidden
            className={`relative h-6 w-11 rounded-full transition-colors ${
              profile.open_to_remote ? "bg-accent" : "bg-line-strong"
            }`}
          >
            <span
              className={`absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-all ${
                profile.open_to_remote ? "left-[1.4rem]" : "left-0.5"
              }`}
            />
          </span>
          <span className="text-[0.9rem]">Open to remote roles</span>
        </button>

        <button
          type="button"
          onClick={onSubmit}
          disabled={busy}
          className="font-display rounded-lg bg-accent px-8 py-3 text-base font-semibold text-white shadow-card transition-colors hover:bg-accent-deep disabled:opacity-60"
        >
          {busy ? "Finding roles…" : "Find roles"}
        </button>
      </div>
    </section>
  );
}
