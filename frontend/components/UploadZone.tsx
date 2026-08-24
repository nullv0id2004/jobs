"use client";

import { useRef, useState } from "react";

const ACCEPTED = /\.(pdf|docx|txt)$/i;
const MAX_BYTES = 10 * 1024 * 1024; // parser rejects >10MB; catch it before the round-trip

export default function UploadZone({
  onFile,
  onReject,
  disabled = false,
}: {
  onFile: (file: File) => void;
  onReject: (message: string) => void;
  disabled?: boolean;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragOver, setDragOver] = useState(false);

  function accept(file: File) {
    if (!ACCEPTED.test(file.name)) {
      onReject(
        "That file type isn't supported — upload a PDF, DOCX or TXT résumé.",
      );
      return;
    }
    if (file.size > MAX_BYTES) {
      onReject("This file is over 10 MB — the parser accepts files up to 10 MB.");
      return;
    }
    onFile(file);
  }

  return (
    <div>
      <button
        type="button"
        disabled={disabled}
        onClick={() => inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          if (!disabled) setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragOver(false);
          if (disabled) return;
          const file = e.dataTransfer.files?.[0];
          if (file) accept(file);
        }}
        className={`block w-full cursor-pointer rounded-xl border-2 border-dashed px-8 py-14 text-center transition-colors duration-150 ${
          dragOver
            ? "border-accent bg-accent-wash"
            : "border-line-strong bg-panel hover:border-accent hover:bg-accent-wash/40"
        } ${disabled ? "pointer-events-none opacity-60" : ""}`}
        aria-label="Upload a résumé — PDF, DOCX or TXT"
      >
        <span
          aria-hidden
          className={`font-display mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-full border text-xl font-semibold ${
            dragOver
              ? "border-accent bg-accent text-white"
              : "border-line-strong text-ink-soft"
          }`}
        >
          ↑
        </span>
        <span className="font-display block text-xl font-semibold tracking-tight">
          {dragOver ? "Drop it here" : "Drop your résumé"}
        </span>
        <span className="mt-2 block text-[0.875rem] text-ink-soft">
          or click to browse — PDF, DOCX or TXT, up to 10 MB
        </span>
      </button>
      <input
        ref={inputRef}
        type="file"
        accept=".pdf,.docx,.txt"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          // Reset so choosing the same file again re-triggers change.
          e.target.value = "";
          if (file) accept(file);
        }}
      />
    </div>
  );
}
