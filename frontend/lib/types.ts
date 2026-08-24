/** API shapes, mirrored from backend/app/models.py (CONTRACTS.md is authoritative). */

export const FUNCTION_FAMILIES = [
  "engineering",
  "data",
  "product",
  "sales",
  "marketing",
  "finance",
  "operations",
  "hr",
  "legal",
] as const;

export type FunctionFamily = (typeof FUNCTION_FAMILIES)[number];

export const FUNCTION_FAMILY_LABELS: Record<FunctionFamily, string> = {
  engineering: "Engineering",
  data: "Data",
  product: "Product",
  sales: "Sales",
  marketing: "Marketing",
  finance: "Finance",
  operations: "Operations",
  hr: "HR / People",
  legal: "Legal",
};

export const SENIORITY_BANDS = [
  "senior_ic",
  "lead",
  "manager",
  "director",
  "executive",
] as const;

export type SeniorityBand = (typeof SENIORITY_BANDS)[number];

export const SENIORITY_BAND_LABELS: Record<SeniorityBand, string> = {
  senior_ic: "Senior IC",
  lead: "Lead",
  manager: "Manager",
  director: "Director",
  executive: "Executive",
};

export interface CandidateProfile {
  years_experience: number | null;
  seniority_band: SeniorityBand | null;
  function_family: FunctionFamily | null;
  specialisations: string[];
  skills: string[];
  current_title: string | null;
  locations_of_interest: string[];
  country: string | null; // ISO-3166 alpha-2
  open_to_remote: boolean;
  industries: string[];
}

export type PostedAtPrecision = "exact" | "relative_derived" | "unknown";

export interface MatchResult {
  job_id: string;
  rank: number;
  match_score: number;
  reasoning: string;
  title: string;
  company: string;
  location: string | null;
  is_remote: boolean;
  remote_region: string | null;
  eligibility_unconfirmed: boolean;
  seniority_outcome: string;
  posted_at: string | null;
  posted_at_precision: PostedAtPrecision | null;
  last_verified_at: string | null;
  apply_url: string;
}

export interface ResultsMeta {
  counts?: Record<string, number>;
  latency_ms?: number;
  // CONTRACTS.md names this thin_corpus; accept a shorter `thin` too.
  thin_corpus?: boolean;
  thin?: boolean;
}

export interface UploadResponse {
  session_id: string;
  profile: CandidateProfile;
}

export interface ResultsResponse {
  results: MatchResult[];
  meta: ResultsMeta;
}

export interface ApplyResponse {
  redirect_url: string;
}

export interface ApiErrorBody {
  error: { code?: string; message: string };
  next_best?: MatchResult | null;
}
