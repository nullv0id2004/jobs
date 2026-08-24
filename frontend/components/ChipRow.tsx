"use client";

import { useState } from "react";

/** Editable chip list: shows current values as removable chips plus an
 * inline input for adding (Enter or the add button). */
export default function ChipRow({
  label,
  items,
  onChange,
  placeholder,
}: {
  label: string;
  items: string[];
  onChange: (next: string[]) => void;
  placeholder: string;
}) {
  const [draft, setDraft] = useState("");

  function add() {
    const value = draft.trim();
    setDraft("");
    if (!value) return;
    if (items.some((i) => i.toLowerCase() === value.toLowerCase())) return;
    onChange([...items, value]);
  }

  return (
    <div>
      <div className="sysline mb-2 text-ink-soft">{label}</div>
      <div className="flex flex-wrap items-center gap-2">
        {items.map((item) => (
          <span
            key={item}
            className="inline-flex items-center gap-1.5 rounded-full border border-line bg-ground py-1 pr-1.5 pl-3 text-[0.85rem]"
          >
            {item}
            <button
              type="button"
              onClick={() => onChange(items.filter((i) => i !== item))}
              className="flex h-5 w-5 items-center justify-center rounded-full text-ink-faint transition-colors hover:bg-danger-wash hover:text-danger"
              aria-label={`Remove ${item}`}
            >
              ×
            </button>
          </span>
        ))}
        <span className="inline-flex items-center gap-1">
          <input
            type="text"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                add();
              }
            }}
            onBlur={() => {
              if (draft.trim()) add();
            }}
            placeholder={placeholder}
            className="w-32 rounded-full border border-transparent bg-transparent px-2 py-1 text-[0.85rem] placeholder:text-ink-faint focus:border-line focus:bg-panel"
            aria-label={`Add ${label.toLowerCase()}`}
          />
          {draft.trim() && (
            <button
              type="button"
              onClick={add}
              className="sysline rounded-full border border-accent px-2 py-1 text-accent transition-colors hover:bg-accent hover:text-white"
            >
              Add
            </button>
          )}
        </span>
      </div>
    </div>
  );
}
