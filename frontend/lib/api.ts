// Typed API client for the Trustee Matcher backend.
//
// All fetches use RELATIVE URLs (e.g. "/api/auth/me") which Next.js
// rewrites server-side to the backend (see next.config.js). This
// keeps the browser seeing same-origin requests — no CORS preflight,
// no third-party cookie restrictions, no "credentials: include" edge
// cases.

import type {
  AdvertisedMatchesResponse,
  CandidateBriefData,
  CandidatesListResponse,
  FeedbackListResponse,
  FeedbackMatchType,
  FeedbackRating,
  FeedbackRow,
  GeneralFeedbackListResponse,
  GeneralFeedbackRow,
  MatchesResponse,
  User,
} from "./types";

class ApiError extends Error {
  constructor(public status: number, public detail: string) {
    super(`API ${status}: ${detail}`);
  }
}

async function apiFetch<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  // Relative URL → Next.js rewrites it to the backend transparently.
  const response = await fetch(path, {
    ...init,
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      ...(init.headers || {}),
    },
  });

  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.json();
      // FastAPI returns 422 validation errors as
      // { detail: [{loc, msg, type}, ...] } — flatten to a readable
      // string rather than letting the consumer see "[object Object]".
      if (Array.isArray(body.detail)) {
        detail = body.detail
          .map((err: { loc?: unknown[]; msg?: string }) => {
            const loc = Array.isArray(err.loc)
              ? err.loc.filter((p) => p !== "body").join(".")
              : "";
            return loc ? `${loc}: ${err.msg ?? ""}` : (err.msg ?? "");
          })
          .filter(Boolean)
          .join("; ");
      } else if (typeof body.detail === "string") {
        detail = body.detail;
      }
    } catch {
      // Response wasn't JSON — fall back to statusText.
    }
    throw new ApiError(response.status, detail);
  }

  // 204 No Content responses have no body.
  if (response.status === 204) {
    return undefined as T;
  }

  return response.json() as Promise<T>;
}

// -----------------------------------------------------------
// Auth
// -----------------------------------------------------------

export async function requestMagicLink(email: string): Promise<void> {
  await apiFetch("/api/auth/request", {
    method: "POST",
    body: JSON.stringify({ email }),
  });
}

export async function verifyMagicLink(token: string): Promise<User> {
  return apiFetch<User>(`/api/auth/verify?token=${encodeURIComponent(token)}`);
}

export async function logout(): Promise<void> {
  await apiFetch("/api/auth/logout", { method: "POST" });
}

export async function getCurrentUser(): Promise<User> {
  return apiFetch<User>("/api/auth/me");
}

// -----------------------------------------------------------
// Matches
// -----------------------------------------------------------

export interface MatchesQuery {
  status?: "open" | "expired" | "no date" | "unparseable";
  hasEvidence?: boolean;
}

export async function getCandidateMatches(
  candidateId: string,
  query: MatchesQuery = {},
): Promise<MatchesResponse> {
  const params = new URLSearchParams();
  if (query.status) params.set("status", query.status);
  if (query.hasEvidence !== undefined) {
    params.set("has_evidence", query.hasEvidence ? "true" : "false");
  }
  const qs = params.toString();
  const path = `/api/candidates/${encodeURIComponent(candidateId)}/matches${qs ? `?${qs}` : ""}`;
  return apiFetch<MatchesResponse>(path);
}

export async function getCandidateAdvertisedMatches(
  candidateId: string,
): Promise<AdvertisedMatchesResponse> {
  // Advertised matches don't take the status / has_evidence filters —
  // those columns don't exist in the advertised CSV. The frontend
  // sorts in memory.
  return apiFetch<AdvertisedMatchesResponse>(
    `/api/candidates/${encodeURIComponent(candidateId)}/matches?type=advertised`,
  );
}

// -----------------------------------------------------------
// Candidates
// -----------------------------------------------------------

export interface ListCandidatesQuery {
  // 'active' (default) | 'archived' | undefined.
  status?: "active" | "archived";
  // When true (and `status` is unset), returns active + archived
  // together. Useful for an admin debug view.
  includeArchived?: boolean;
}

export async function getCandidates(
  query: ListCandidatesQuery = {},
): Promise<CandidatesListResponse> {
  const params = new URLSearchParams();
  if (query.status) params.set("status", query.status);
  if (query.includeArchived) params.set("include_archived", "true");
  const qs = params.toString();
  return apiFetch<CandidatesListResponse>(
    `/api/candidates${qs ? `?${qs}` : ""}`,
  );
}

// Update an existing candidate. Same payload shape as create — the
// backend ignores any `id` field in the body and treats the URL slug
// as authoritative.
export async function updateCandidate(
  candidateId: string,
  payload: CreateCandidatePayload,
): Promise<{ id: string; name: string; headline: string; updated_at: string }> {
  return apiFetch(
    `/api/candidates/${encodeURIComponent(candidateId)}`,
    { method: "PUT", body: JSON.stringify(payload) },
  );
}

export async function archiveCandidate(
  candidateId: string,
): Promise<{ id: string; archived_at: string }> {
  return apiFetch(
    `/api/candidates/${encodeURIComponent(candidateId)}/archive`,
    { method: "POST" },
  );
}

export async function unarchiveCandidate(
  candidateId: string,
): Promise<{ id: string; archived_at: null }> {
  return apiFetch(
    `/api/candidates/${encodeURIComponent(candidateId)}/unarchive`,
    { method: "POST" },
  );
}

// Hard delete — admin allow-list only on the backend; researcher
// callers will get a 403 surfaced as ApiError.
export async function deleteCandidate(
  candidateId: string,
): Promise<{
  id: string;
  deleted: boolean;
  cascaded: {
    matches: number;
    match_runs: number;
    match_feedback: number;
    csvs_removed: number;
  };
}> {
  return apiFetch(
    `/api/candidates/${encodeURIComponent(candidateId)}`,
    { method: "DELETE" },
  );
}

// Form payload for creating a new candidate. Mirrors the Pydantic
// _CreatePayload model on the backend — keyword fields are plain
// arrays of strings; the server compiles them into regex.
export interface CreateCandidatePayload {
  id?: string;
  name: string;
  headline: string;
  facts: { label: string; value: string }[];
  sections: { heading: string; body: string }[];

  // Task #138 — which organisation (cohort) this candidate belongs
  // to. Omit -> backend defaults to "unassigned".
  organisation_id?: string;

  filter_name_keywords: string[];
  filter_geo_keywords: string[];
  filter_classifications?: { type: string; code: number }[];

  reachable_keywords: string[];
  near_home_keywords: string[];
  travel_city_keywords: string[];

  // Causes + skills are the only researcher-facing keyword fields.
  // Everything else (label / score / secondary / focus / skill cap)
  // is optional on the wire — the backend fills defaults from
  // `_CreatePayload` (cause +5, focus +3, skill cap +3 etc). The
  // simplified candidate form doesn't expose those primitives now
  // that Sonnet semantic scoring is the direction of travel.
  primary_cause_keywords: string[];
  primary_cause_label?: string;
  primary_cause_score?: number;
  secondary_cause_keywords?: string[];
  secondary_cause_label?: string;
  secondary_cause_score?: number;
  focus_keywords?: string[];
  focus_label?: string;
  focus_score?: number;
  skill_keywords: string[];
  skill_max_bonus?: number;

  avoid_role_titles: string[];
}

export interface CreatedCandidateResponse {
  id: string;
  name: string;
  headline: string;
}

export async function createCandidate(
  payload: CreateCandidatePayload,
): Promise<CreatedCandidateResponse> {
  return apiFetch<CreatedCandidateResponse>("/api/candidates", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function triggerMatchRun(
  candidateId: string,
  runType: "advertised" | "unadvertised",
): Promise<{ status: string; type: string; note?: string }> {
  return apiFetch(
    `/api/candidates/${encodeURIComponent(candidateId)}/match-runs/${runType}`,
    { method: "POST" },
  );
}

// Task #134 — preview the unadvertised pipeline shortlist size
// BEFORE actually triggering the (potentially-expensive) run. The
// preview re-uses the same SQL filter as a real run, so the count
// is exact. ~5s response, no Sonnet calls, no CSV writes.
//
// `null` fields mean the candidate's matcher profile isn't fully
// configured yet (mid-onboarding) — frontend should render an
// explanatory state instead of pretending to know a count.
export interface UnadvertisedPreview {
  shortlist_size_before_truncation: number | null;
  shortlist_size_after_truncation: number | null;
  max_size: number | null;
  would_truncate: boolean;
  reason?: string;
}

export async function previewUnadvertisedRun(
  candidateId: string,
): Promise<UnadvertisedPreview> {
  return apiFetch(
    `/api/candidates/${encodeURIComponent(candidateId)}/match-runs/unadvertised/preview`,
  );
}

// Cancel an in-flight matcher subprocess for this candidate. Always
// resolves (even when no run is in flight) — the backend's cancel
// endpoint is tolerant of "nothing to kill" and just marks the
// status as "cancelled" either way. Researchers use this to verify
// the button wiring works without paying for a full Sonnet run.
export async function cancelMatchRun(
  candidateId: string,
  runType: "advertised" | "unadvertised",
): Promise<{ status: string; type: string; pid?: number | null }> {
  return apiFetch(
    `/api/candidates/${encodeURIComponent(candidateId)}/match-runs/${runType}/cancel`,
    { method: "POST" },
  );
}

// Status of the in-flight unadvertised matcher run for a candidate.
// `status` lifecycle:
//   queued → filtering → scanning → completed | failed
// Plus "stale" — the API returns this if a "running"-like status's
// updated_at is more than 30 minutes old (matcher process probably
// died). Treat the same as failed in the UI.
export interface UnadvertisedRunStatus {
  candidate_id: string;
  status:
    | "queued"
    | "filtering"
    | "scanning"
    | "completed"
    | "failed"
    | "stale"
    | "cancelled";
  stage_label?: string;
  progress?: { current: number; total: number };
  current_charity?: string;
  started_at?: string;
  updated_at?: string;
  completed_at?: string;
  error?: string | null;
  stale_after_seconds?: number;
  // Per-run cost summary, written by match_charities when a live
  // run finishes. The unadvertised view renders a banner from these
  // so the researcher sees what each Re-run actually cost. Mirrors
  // the advertised side (AdvertisedRunStatus.last_run_cost_*).
  last_run_cost_usd?: number;
  last_run_cost_gbp?: number;
  last_run_api_calls?: number;
  last_run_cache_hits?: number;
  last_run_cache_misses?: number;
  last_run_started_at?: string;
}

export async function getUnadvertisedRunStatus(
  candidateId: string,
): Promise<UnadvertisedRunStatus> {
  return apiFetch<UnadvertisedRunStatus>(
    `/api/candidates/${encodeURIComponent(candidateId)}/match-runs/unadvertised/status`,
  );
}

// Status of the in-flight advertised matcher run for a candidate.
// `status` lifecycle:
//   queued → refreshing → matching → completed | failed
// Plus "stale" — a running-like status whose updated_at is more than
// ~5 minutes old; treat as failed. Schema mirrors UnadvertisedRunStatus
// but with advertised-specific values.
export interface AdvertisedRunStatus {
  candidate_id: string;
  status:
    | "queued"
    | "refreshing"
    | "matching"
    | "completed"
    | "failed"
    | "stale"
    | "cancelled";
  stage_label?: string;
  progress?: { current: number; total: number };
  current_source?: string;
  started_at?: string;
  updated_at?: string;
  completed_at?: string;
  error?: string | null;
  stale_after_seconds?: number;
  // Per-run cost summary, written by match_advertised when the run
  // finishes (semantic+live runs only). The matches view renders a
  // banner from these so the researcher sees what each refresh
  // actually cost.
  last_run_cost_usd?: number;
  last_run_cost_gbp?: number;
  last_run_api_calls?: number;
  last_run_cache_hits?: number;
  last_run_cache_misses?: number;
  last_run_started_at?: string;
}

// Today's + cumulative API spend. Read by the header chip and any
// admin dashboards that surface cost. Backed by /api/admin/cost/summary
// which reads outputs/api_cost_log.csv.
export interface CostBucket {
  calls: number;
  usd: number;
  gbp: number;
  by_operation?: Record<string, { calls: number; usd: number }>;
  by_model?: Record<string, { calls: number; usd: number }>;
}

export interface CostSummary {
  today: CostBucket;
  all_time: CostBucket;
  // Admins only: spend split by researcher (4 Nov 2026).
  by_owner?: {
    today: Record<string, { usd: number; gbp: number }>;
    all_time: Record<string, { usd: number; gbp: number }>;
  };
}

// Pre-flight cache-fill stats for the Re-run confirm dialog. Lets
// the dialog tell the researcher "847 cached, ~£0.50 estimated"
// vs "0 cached, ~£12 estimated" BEFORE they commit — the safety
// net we added after Eoin nearly spent £15 on a Re-run he thought
// would be cheap. Cached count is an UPPER BOUND on hits; real
// hit rate depends on how much charity-website content has
// changed since each entry was cached.
export interface CacheStats {
  cached_count: number;
  estimated_total: number | null;
  estimated_misses: number | null;
  estimated_cost_gbp: number | null;
  // Median real cost of recent charity-website runs, incl. VAT (11 Nov 2026).
  typical_run_cost_gbp?: number | null;
  note?: string;
}

export async function getCacheStats(
  candidateId: string,
  type: "unadvertised" | "advertised" = "unadvertised",
): Promise<CacheStats> {
  return apiFetch<CacheStats>(
    `/api/candidates/${encodeURIComponent(candidateId)}/cache-stats?type=${type}`,
  );
}

export async function getCostSummary(): Promise<CostSummary> {
  return apiFetch<CostSummary>("/api/admin/cost/summary");
}

export async function getAdvertisedRunStatus(
  candidateId: string,
): Promise<AdvertisedRunStatus> {
  return apiFetch<AdvertisedRunStatus>(
    `/api/candidates/${encodeURIComponent(candidateId)}/match-runs/advertised/status`,
  );
}

// Global / cross-candidate version. An advertised run is a single
// pipeline event (one scrape, then re-score every candidate), so
// every candidate's page and the candidates list page should render
// the same in-flight state from this single source of truth. The
// per-candidate endpoint above is kept for backwards compatibility
// but new readers should use this one.
//
// `status: null` means no run has ever happened (the API returns
// {status: null} rather than 404 to make the no-banner branch
// trivial — no error-handling needed).
export interface AdvertisedGlobalRunStatus {
  status:
    | "queued"
    | "refreshing"
    | "matching"
    | "completed"
    | "failed"
    | "stale"
    | "cancelled"
    | null;
  stage_label?: string;
  progress?: { current: number; total: number };
  current_source?: string;
  current_candidate?: string;
  started_at?: string;
  updated_at?: string;
  completed_at?: string;
  error?: string | null;
  stale_after_seconds?: number;
}

export async function getAdvertisedGlobalRunStatus():
  Promise<AdvertisedGlobalRunStatus> {
  return apiFetch<AdvertisedGlobalRunStatus>(
    "/api/match-runs/advertised/global-status",
  );
}

// Triggers the global refresh-everything path (re-scrape every
// source, then re-score every candidate). Used by the "Refresh
// source data" button on the candidates list page. Per-candidate
// refresh (triggerMatchRun(id, "advertised")) does NOT call this
// — it's score-only.
export async function triggerAdvertisedRefreshAll():
  Promise<{ status: string; mode: string; note?: string }> {
  return apiFetch("/api/match-runs/advertised/refresh-all", {
    method: "POST",
  });
}

// Cancel an in-flight global refresh-all. Kills the wrapper process
// tree (sources scraper + per-candidate match runs in progress) and
// marks the global status as "cancelled" so the banner clears. The
// big one: an accidental refresh-all runs match_advertised across
// EVERY candidate sequentially — without this, the only escape is
// `taskkill` from PowerShell.
export async function cancelAdvertisedRefreshAll():
  Promise<{ status: string; mode: string; pid?: number | null }> {
  return apiFetch("/api/match-runs/advertised/refresh-all/cancel", {
    method: "POST",
  });
}

// How stale are the advertised source CSVs? Returned as the latest
// mtime across every *_trustee_roles.csv in outputs/. Frontend
// renders this as "Source data last refreshed: 2 hours ago" so
// researchers know whether they need to hit Refresh source data.
export interface SourcesFreshness {
  // ISO 8601 timestamp, or null if no source CSVs exist yet.
  last_refreshed: string | null;
  // Outcome of the most recent terminal refresh-all run. The frontend
  // uses this to qualify the freshness label: "Sources refreshed X
  // ago" for a clean completion vs "Sources partially refreshed X ago
  // (last refresh cancelled)" for a partial one.
  // null = no terminal run has been recorded yet (fresh install, or
  // pre-this-field migrations).
  last_outcome?: "completed" | "cancelled" | "failed" | "stale" | null;
}

export async function getAdvertisedSourcesFreshness():
  Promise<SourcesFreshness> {
  return apiFetch<SourcesFreshness>(
    "/api/match-runs/advertised/sources-freshness",
  );
}

// `track`: only the candidate page itself passes it. That counts as
// opening the candidate, which keeps daily matching on (27 Nov 2026).
export async function getCandidateBrief(
  candidateId: string,
  opts: { track?: boolean } = {},
): Promise<CandidateBriefData> {
  return apiFetch<CandidateBriefData>(
    `/api/candidates/${encodeURIComponent(candidateId)}${opts.track ? "?track=true" : ""}`,
  );
}

// -----------------------------------------------------------
// Feedback (researcher thumbs-up / thumbs-down on individual matches)
// -----------------------------------------------------------

export async function getCandidateFeedback(
  candidateId: string,
): Promise<FeedbackListResponse> {
  return apiFetch<FeedbackListResponse>(
    `/api/candidates/${encodeURIComponent(candidateId)}/feedback`,
  );
}

// Upsert one rating. Idempotent on
// (user, candidate, charity_number, match_type) — calling twice with
// different ratings updates in place.
export async function putCandidateFeedback(
  candidateId: string,
  body: {
    charity_number: string;
    match_type: FeedbackMatchType;
    rating: FeedbackRating;
    comment?: string | null;
  },
): Promise<FeedbackRow> {
  return apiFetch<FeedbackRow>(
    `/api/candidates/${encodeURIComponent(candidateId)}/feedback`,
    {
      method: "PUT",
      body: JSON.stringify(body),
    },
  );
}

export async function deleteCandidateFeedback(
  candidateId: string,
  matchType: FeedbackMatchType,
  charityNumber: string,
): Promise<{ deleted: boolean }> {
  // charity_number goes on the query string rather than as a path
  // segment because for advertised matches it's a URL, and Starlette
  // decodes %2F in path params back to / before route matching —
  // which then splits the path into too many segments and the route
  // 404s. Query string is path-safe regardless of value.
  const params = new URLSearchParams({
    match_type: matchType,
    charity_number: charityNumber,
  });
  return apiFetch<{ deleted: boolean }>(
    `/api/candidates/${encodeURIComponent(candidateId)}/feedback?${params}`,
    { method: "DELETE" },
  );
}


// -----------------------------------------------------------
// Sources panel + recommendations
// -----------------------------------------------------------

export interface AdvertisedSource {
  name: string;
  script: string;
  csv_path: string;
  role_count: number;
  last_refreshed_at: string | null;
  // Health of the last scrape attempt (added 3 Nov 2026). Optional so
  // an older backend without these fields still renders.
  last_attempt_at?: string | null;
  last_attempt_ok?: boolean | null;
  last_error?: string | null;
  consecutive_failures?: number;
  // CSV older than MAX_SOURCE_AGE_DAYS: the matcher is ignoring it.
  is_stale?: boolean;
}

export async function getAdvertisedSources(): Promise<AdvertisedSource[]> {
  return apiFetch<AdvertisedSource[]>("/api/sources/advertised");
}

// Per-source operational status (task #175). Only sources flagged as
// blocked / deprecated / investigating appear in this map; sources
// not present default to "active". `name` is populated for deprecated
// sources that are no longer in the orchestrator's _SCRAPERS list —
// the panel needs SOMETHING to render as the display name on the
// "Not working" tab. For sources still in _SCRAPERS the panel uses
// the name from getAdvertisedSources() instead.
export type SourceOperationalStatus =
  | "blocked"
  | "deprecated"
  | "investigating";

export interface SourceStatusEntry {
  status: SourceOperationalStatus;
  reason: string;
  name?: string | null;
}

export async function getAdvertisedSourceStatuses():
  Promise<Record<string, SourceStatusEntry>> {
  return apiFetch<Record<string, SourceStatusEntry>>(
    "/api/sources/advertised/statuses",
  );
}

// Per-source refresh (task #173). Synchronous on the backend — runs
// one scraper end to end (mostly <5s; Reach is the outlier at ~150s)
// and returns the new role count + timestamp. The frontend disables
// every refresh button (per-source and global) while the request is
// in flight to avoid races between them.
//
// Errors:
//   404 — source_key unknown
//   409 — a global refresh-all is already running; per-source refresh
//         would race the orchestrator over the same CSV.
//   500 — scraper crashed / timed out / non-zero exit.
export interface SingleSourceRefreshResult {
  source_key: string;
  name: string;
  role_count: number;
  last_refreshed_at: string | null;
  duration_seconds: number;
}

export async function triggerSingleSourceRefresh(
  sourceKey: string,
): Promise<SingleSourceRefreshResult> {
  return apiFetch<SingleSourceRefreshResult>(
    `/api/sources/advertised/${encodeURIComponent(sourceKey)}/refresh`,
    { method: "POST" },
  );
}

export type RecommendationPipeline = "advertised" | "unadvertised";

export interface RecommendationCreate {
  pipeline_type: RecommendationPipeline;
  source_name?: string;
  source_url?: string;
  comment: string;
}

export interface RecommendationResponse {
  id: number;
  created_at: string;
}

export async function submitSourceRecommendation(
  body: RecommendationCreate,
): Promise<RecommendationResponse> {
  return apiFetch<RecommendationResponse>("/api/recommendations", {
    method: "POST",
    body: JSON.stringify(body),
  });
}


// ===========================================================
// Organisations / cohorts (task #138)
// ===========================================================

export interface OrganisationSummary {
  id: string;
  name: string;
  logo_color: string | null;
  // Optional base64 data URL ("data:image/png;base64,..."). When set,
  // replaces the coloured chip on org cards.
  logo_image?: string | null;
  candidate_count: number;
  owner_email?: string | null;
}

export interface OrganisationDetail {
  id: string;
  name: string;
  logo_color: string | null;
  // Optional base64 data URL. When set, replaces the coloured chip
  // on the org detail header.
  logo_image?: string | null;
  candidates: Array<{
    id: string;
    name: string;
    headline: string;
    archived_at: string | null;
    updated_at?: string | null;
    owner_email?: string | null;
  }>;
}

export interface OrganisationCreate {
  name: string;
  logo_color?: string | null;
  // Optional base64 data URL ("data:image/png;base64,..."). Server
  // caps at ~280KB and validates the MIME type.
  logo_image?: string | null;
  id?: string;
}

export interface OrganisationUpdate {
  name?: string;
  logo_color?: string | null;
  // PATCH semantics: omit -> leave unchanged. Send "" or null to
  // clear an existing logo. Send a data URL to set/replace.
  logo_image?: string | null;
}

export async function listOrganisations(): Promise<{
  organisations: OrganisationSummary[];
}> {
  return apiFetch("/api/organisations");
}

export async function getOrganisation(
  orgId: string,
): Promise<OrganisationDetail> {
  return apiFetch(`/api/organisations/${encodeURIComponent(orgId)}`);
}

export async function createOrganisation(
  body: OrganisationCreate,
): Promise<OrganisationSummary> {
  return apiFetch("/api/organisations", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function updateOrganisation(
  orgId: string,
  body: OrganisationUpdate,
): Promise<OrganisationSummary> {
  return apiFetch(`/api/organisations/${encodeURIComponent(orgId)}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export async function deleteOrganisation(
  orgId: string,
): Promise<{ deleted: boolean; id: string; candidates_reassigned: number }> {
  return apiFetch(`/api/organisations/${encodeURIComponent(orgId)}`, {
    method: "DELETE",
  });
}

// -----------------------------------------------------------
// General feedback inbox (task #167)
// -----------------------------------------------------------
//
// Distinct from the per-match feedback API (`getCandidateFeedback`,
// `upsertCandidateFeedback`, etc.) and from the source recommendation
// API. This is the catch-all free-text feedback channel powered by
// the floating "Send feedback" FAB on every authed page and the
// /admin/feedback inbox.

export interface GeneralFeedbackCreate {
  text: string;
  page_url?: string | null;
  candidate_id?: string | null;
}

export async function submitGeneralFeedback(
  body: GeneralFeedbackCreate,
): Promise<GeneralFeedbackRow> {
  return apiFetch<GeneralFeedbackRow>("/api/feedback/general", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export type GeneralFeedbackFilter = "new" | "actioned" | "all" | "open";

export async function listGeneralFeedback(
  statusFilter: GeneralFeedbackFilter = "open",
): Promise<GeneralFeedbackListResponse> {
  return apiFetch<GeneralFeedbackListResponse>(
    `/api/feedback/general?status=${encodeURIComponent(statusFilter)}`,
  );
}

export async function getGeneralFeedbackUnreadCount(): Promise<{
  count: number;
}> {
  return apiFetch<{ count: number }>("/api/feedback/general/unread_count");
}

export interface GeneralFeedbackUpdate {
  status?: "new" | "actioned";
  admin_notes?: string | null;
}

export async function updateGeneralFeedback(
  id: number,
  body: GeneralFeedbackUpdate,
): Promise<GeneralFeedbackRow> {
  return apiFetch<GeneralFeedbackRow>(
    `/api/feedback/general/${id}`,
    {
      method: "PATCH",
      body: JSON.stringify(body),
    },
  );
}

export async function deleteGeneralFeedback(
  id: number,
): Promise<{ deleted: boolean; id?: number }> {
  return apiFetch<{ deleted: boolean; id?: number }>(
    `/api/feedback/general/${id}`,
    { method: "DELETE" },
  );
}


export { ApiError };

// -----------------------------------------------------------
// Shortlist (redesign, 3 Nov 2026)
// -----------------------------------------------------------

export interface ShortlistItem {
  match_key: string;
  match_type: "advertised" | "unadvertised";
  title: string;
  organisation: string | null;
  url: string | null;
  score: number | null;
  closing_date: string | null;
  note: string | null;
  added_by: string;
  created_at: string;
}

export type ShortlistInput = Omit<ShortlistItem, "added_by" | "created_at" | "note"> & {
  note?: string | null;
};

export async function getShortlist(candidateId: string): Promise<ShortlistItem[]> {
  return apiFetch<ShortlistItem[]>(
    `/api/candidates/${encodeURIComponent(candidateId)}/shortlist`,
  );
}

export async function putShortlistItem(
  candidateId: string,
  item: ShortlistInput,
): Promise<ShortlistItem> {
  return apiFetch<ShortlistItem>(
    `/api/candidates/${encodeURIComponent(candidateId)}/shortlist`,
    { method: "PUT", body: JSON.stringify(item) },
  );
}

export async function deleteShortlistItem(
  candidateId: string,
  matchKey: string,
  matchType: "advertised" | "unadvertised",
): Promise<void> {
  const params = new URLSearchParams({ match_key: matchKey, match_type: matchType });
  return apiFetch<void>(
    `/api/candidates/${encodeURIComponent(candidateId)}/shortlist?${params}`,
    { method: "DELETE" },
  );
}


// Browse every collected recruiter-website role (11 Nov 2026).
export interface BrowseRole {
  salary?: string | null;
  role_type?: string | null;
  causes?: string[];
  skills?: string[];
  regions?: string[];
  pay?: "paid" | "unpaid" | null;
  first_seen?: string | null;
  // Map point (11 Dec 2026); null = remote, UK-wide or not placed.
  place?: string | null;
  lat?: number | null;
  lng?: number | null;
  place_precision?: "town" | "area" | null;
  source_key: string;
  source_name: string;
  role_title: string;
  charity_name?: string | null;
  location?: string | null;
  closing_date?: string | null;
  time_commitment?: string | null;
  role_url?: string | null;
  summary?: string | null;
}
export interface BrowseSource {
  source_key: string;
  source_name: string;
  count: number;
  is_stale: boolean;
}
export interface BrowseResponse {
  sources: BrowseSource[];
  roles: BrowseRole[];
  total: number;
}
export async function browseRoles(params: { source?: string; q?: string; limit?: number } = {}): Promise<BrowseResponse> {
  const qs = new URLSearchParams();
  if (params.source) qs.set("source", params.source);
  if (params.q) qs.set("q", params.q);
  qs.set("limit", String(params.limit ?? 5000));
  return apiFetch<BrowseResponse>(`/api/roles?${qs.toString()}`);
}
