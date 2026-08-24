/**
 * Typed date-line wrapper (blueprint §12.4). This is the ONLY way a card gets a
 * date string, which enforces the display rules structurally:
 *   - posted_at present  -> "Posted {date} · Verified {relative}"
 *   - posted_at null     -> "Verified {relative}" only
 *   - relative-derived posted dates render as relative, never as a calendar date
 *   - first_seen_at does not exist in the API shape, so it can never render.
 */

import type { PostedAtPrecision } from "./types";

interface DatedResult {
  posted_at: string | null;
  posted_at_precision: PostedAtPrecision | null;
  last_verified_at: string | null;
}

const MEDIUM_DATE = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
});

export function relativeTime(iso: string, now: Date = new Date()): string {
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return "recently";
  const seconds = Math.max(0, (now.getTime() - then.getTime()) / 1000);
  if (seconds < 90) return "just now";
  const minutes = seconds / 60;
  if (minutes < 60) return `${Math.round(minutes)} min ago`;
  const hours = minutes / 60;
  if (hours < 24) return `${Math.round(hours)} h ago`;
  const days = hours / 24;
  if (days < 2) return "yesterday";
  if (days < 14) return `${Math.round(days)} days ago`;
  const weeks = days / 7;
  if (weeks < 9) return `${Math.round(weeks)} weeks ago`;
  const months = days / 30.4;
  if (months < 12) return `${Math.round(months)} months ago`;
  const years = days / 365.25;
  return years < 1.5 ? "a year ago" : `${Math.round(years)} years ago`;
}

function mediumDate(iso: string): string | null {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return MEDIUM_DATE.format(d);
}

export function jobDateLine(result: DatedResult): string {
  const parts: string[] = [];

  if (result.posted_at) {
    if (result.posted_at_precision === "relative_derived") {
      // The source only gave "posted 3 weeks ago"-style data; presenting a
      // calendar date would overstate its precision.
      parts.push(`Posted ${relativeTime(result.posted_at)}`);
    } else {
      const formatted = mediumDate(result.posted_at);
      if (formatted) parts.push(`Posted ${formatted}`);
    }
  }

  // Results are board-verified immediately before display (§12.2), so a
  // missing timestamp still truthfully reads as freshly verified.
  parts.push(
    result.last_verified_at
      ? `Verified ${relativeTime(result.last_verified_at)}`
      : "Verified just now",
  );

  return parts.join(" · ");
}
