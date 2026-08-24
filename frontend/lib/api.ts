/** Thin fetch layer. Every backend error becomes an ApiRequestError carrying
 * the API's own error.message so the UI can render it verbatim. */

import type {
  ApiErrorBody,
  ApplyResponse,
  CandidateProfile,
  MatchResult,
  ResultsResponse,
  UploadResponse,
} from "./types";

export class ApiRequestError extends Error {
  status: number;
  code: string | null;
  nextBest: MatchResult | null;

  constructor(
    message: string,
    status: number,
    code: string | null = null,
    nextBest: MatchResult | null = null,
  ) {
    super(message);
    this.name = "ApiRequestError";
    this.status = status;
    this.code = code;
    this.nextBest = nextBest;
  }
}

const UNREACHABLE_MESSAGE =
  "Couldn't reach the matching service. Check that the backend is running on port 8000, then try again.";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch {
    throw new ApiRequestError(UNREACHABLE_MESSAGE, 0);
  }

  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    // Non-JSON body (proxy error page etc.) — handled below.
  }

  if (!res.ok) {
    const errBody = body as ApiErrorBody | null;
    const message =
      errBody?.error?.message ??
      `The matching service returned an unexpected error (HTTP ${res.status}).`;
    throw new ApiRequestError(
      message,
      res.status,
      errBody?.error?.code ?? null,
      errBody?.next_best ?? null,
    );
  }

  if (body === null) {
    throw new ApiRequestError(UNREACHABLE_MESSAGE, res.status);
  }
  return body as T;
}

export function uploadResume(file: File): Promise<UploadResponse> {
  const form = new FormData();
  form.append("file", file, file.name);
  return request<UploadResponse>("/api/match", { method: "POST", body: form });
}

export async function refineAndFetchResults(
  sessionId: string,
  profile: CandidateProfile,
): Promise<ResultsResponse> {
  await request<{ session_id: string }>(
    `/api/match/${encodeURIComponent(sessionId)}/refine`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(profile),
    },
  );
  return request<ResultsResponse>(
    `/api/match/${encodeURIComponent(sessionId)}/results`,
  );
}

export function applyToJob(jobId: string): Promise<ApplyResponse> {
  return request<ApplyResponse>(`/api/jobs/${encodeURIComponent(jobId)}/apply`, {
    method: "POST",
  });
}
