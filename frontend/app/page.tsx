"use client";

import { useEffect, useRef, useState } from "react";
import ProfileEditor from "@/components/ProfileEditor";
import ProgressPanel from "@/components/ProgressPanel";
import ResultsView from "@/components/ResultsView";
import StateRail, { type Phase } from "@/components/StateRail";
import UploadZone from "@/components/UploadZone";
import { ApiRequestError, refineAndFetchResults, uploadResume } from "@/lib/api";
import type { CandidateProfile, MatchResult, ResultsMeta } from "@/lib/types";

const PARSE_STAGES = [
  "Extracting text from the file",
  "Structuring your profile",
];

const MATCH_STAGES = [
  "Embedding your profile",
  "Searching the role corpus",
  "Ranking with reasoning",
  "Verifying each role is still open",
];

// §14: the parsed-profile state stays visible for at least a beat.
const PROFILE_MIN_VISIBLE_MS = 800;

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export default function Page() {
  const [phase, setPhase] = useState<Phase>("upload");
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [matchError, setMatchError] = useState<string | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [profile, setProfile] = useState<CandidateProfile | null>(null);
  const [results, setResults] = useState<MatchResult[]>([]);
  const [meta, setMeta] = useState<ResultsMeta | null>(null);
  const [synthetic, setSynthetic] = useState(false);
  // True from the moment "Find roles" is pressed until the phase changes —
  // covers the ≥800ms beat the profile state is held on screen.
  const [finding, setFinding] = useState(false);

  // When the profile state became visible — used to enforce the minimum beat.
  const profileShownAt = useRef(0);

  useEffect(() => {
    // §18.3: a synthetic demo résumé is declared on screen via ?synthetic=1.
    const params = new URLSearchParams(window.location.search);
    setSynthetic(params.get("synthetic") === "1");
  }, []);

  async function handleFile(file: File) {
    setUploadError(null);
    setPhase("parsing");
    try {
      const data = await uploadResume(file);
      setSessionId(data.session_id);
      setProfile(data.profile);
      profileShownAt.current = Date.now();
      setPhase("profile");
    } catch (err) {
      setUploadError(
        err instanceof ApiRequestError
          ? err.message
          : "Something went wrong reading that file — try again.",
      );
      setPhase("upload");
    }
  }

  async function handleFindRoles() {
    if (!sessionId || !profile || finding) return;
    setMatchError(null);
    setFinding(true);

    // Hold the profile state on screen for the remainder of the beat.
    const elapsed = Date.now() - profileShownAt.current;
    if (elapsed < PROFILE_MIN_VISIBLE_MS) {
      await sleep(PROFILE_MIN_VISIBLE_MS - elapsed);
    }

    setPhase("matching");
    try {
      const data = await refineAndFetchResults(sessionId, profile);
      setResults(data.results);
      setMeta(data.meta);
      setPhase("results");
    } catch (err) {
      setMatchError(
        err instanceof ApiRequestError
          ? err.message
          : "Something went wrong while matching — try again.",
      );
      profileShownAt.current = Date.now();
      setPhase("profile");
    } finally {
      setFinding(false);
    }
  }

  function handleEditProfile() {
    profileShownAt.current = Date.now();
    setPhase("profile");
  }

  function handleStartOver() {
    setPhase("upload");
    setUploadError(null);
    setMatchError(null);
    setSessionId(null);
    setProfile(null);
    setResults([]);
    setMeta(null);
  }

  return (
    <div className="mx-auto flex min-h-dvh w-full max-w-3xl flex-col px-5 py-8 sm:px-8">
      <header className="mb-10 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-baseline gap-2.5">
          <span className="font-display text-lg font-bold tracking-tight">
            Résumé<span className="mx-1 text-accent">⟶</span>Roles
          </span>
          <span className="sysline text-ink-faint">Prototype</span>
        </div>
        <StateRail phase={phase} />
      </header>

      <main className="grow">
        {(phase === "upload" || phase === "parsing") && (
          <div className="anim-rise">
            <h1 className="font-display mb-3 max-w-xl text-hero font-bold text-balance">
              One résumé in.
              <br />
              Senior roles out,{" "}
              <span className="text-accent">verified open.</span>
            </h1>
            {/* §14: a drop zone and one line of explanation — no form. */}
            <p className="mb-8 max-w-lg text-[1.0625rem] text-ink-soft">
              No forms — we read the résumé, show you what we understood, and
              check every match is still live before you see it.
            </p>

            {phase === "parsing" ? (
              <ProgressPanel
                stages={PARSE_STAGES}
                caption="Reading the résumé — usually about two seconds. The file is parsed in memory and never stored."
                stepMs={900}
              />
            ) : (
              <>
                <UploadZone onFile={handleFile} onReject={setUploadError} />
                {uploadError && (
                  <div
                    role="alert"
                    className="anim-rise mt-4 rounded-xl border border-danger/30 bg-danger-wash px-5 py-4 text-[0.9rem] text-danger"
                  >
                    {uploadError}
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {phase === "profile" && profile && (
          <>
            {matchError && (
              <div
                role="alert"
                className="anim-rise mb-4 rounded-xl border border-danger/30 bg-danger-wash px-5 py-4 text-[0.9rem] text-danger"
              >
                {matchError}
              </div>
            )}
            <ProfileEditor
              profile={profile}
              onChange={setProfile}
              onSubmit={handleFindRoles}
              busy={finding}
            />
          </>
        )}

        {phase === "matching" && (
          <ProgressPanel
            stages={MATCH_STAGES}
            caption="Matching runs against an indexed corpus, then re-checks each employer's live board — usually about four seconds."
            stepMs={1100}
          />
        )}

        {phase === "results" && (
          <ResultsView
            results={results}
            meta={meta}
            onEditProfile={handleEditProfile}
            onStartOver={handleStartOver}
          />
        )}
      </main>

      <footer className="mt-14 border-t border-line pt-5 pb-2">
        {synthetic && (
          <p className="sysline mb-2 text-caution">Demo profile is synthetic</p>
        )}
        <p className="font-mono text-[0.72rem] leading-relaxed text-ink-faint">
          Every role is an external opportunity at its source company; Apply
          links go to the employer's official posting. Résumé files are parsed
          in memory and never stored.
        </p>
      </footer>
    </div>
  );
}
