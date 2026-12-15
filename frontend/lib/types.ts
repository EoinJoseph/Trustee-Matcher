// Shared TypeScript types — keep in sync with the backend's response shapes.
// Source of truth is the backend's pydantic / dict response, but we re-declare
// here so frontend code is statically checked.

export type ClosingStatus = "open" | "expired" | "no date" | "unparseable";

// Strength of vacancy evidence Sonnet found on the charity's site.
// Task #169 — surfaced on the unadvertised match card so the
// researcher can spot "perfect fit but no current opening"
// (vacancy_evidence: "implied") at a glance.
//   "live"    — specific current vacancy ad / posting / campaign
//   "implied" — general invitation to apply, AGM-elected, etc.
//   "none"    — no trustee / vacancy info found
// Older cached matches predate this field and leave it undefined;
// the chip then renders nothing (backwards-compat).
export type VacancyEvidence = "live" | "implied" | "none";

export interface MatchRow {
  charity_name: string;
  has_evidence: string; // serialised "True" / "False" from the CSV
  evidence_quote?: string;
  evidence_url?: string;
  closing_date?: string;
  closing_status?: ClosingStatus;
  role_summary?: string;
  match_score?: string; // CSV field — string in the JSON
  match_rationale?: string;
  vacancy_evidence?: VacancyEvidence | string;
  registered_charity_number?: string;
  charity_commission_url?: string;
  latest_income?: string;
  website?: string;
  reason_no_evidence?: string;
  scan_error?: string;
  mode?: string;
  register_source?: string;
}

export interface MatchesResponse {
  candidate: string;
  user: string;
  type: "unadvertised";
  summary: {
    total: number;
    evidence: number;
    no_evidence: number;
    // ISO 8601 UTC timestamp of the matches CSV's mtime. Null when
    // the file isn't present (test harness with mocked _load_matches).
    last_updated: string | null;
    // When the matcher last successfully completed a scoring run for
    // this candidate (max MatchRun.completed_at). Null if no
    // run has ever finished. The frontend renders this prominently
    // alongside the "Sources updated" timestamp so the researcher
    // can answer "are my matches up to date with the source data?"
    last_scored_at: string | null;
  };
  matches: MatchRow[];
}

// Advertised matches — pulled from public job boards (Reach / NCVO /
// Third Sector / ArtsJobs). Different schema from unadvertised:
// role_title, time_commitment, source, match_reasons rather than
// charity_name + evidence_quote.
export interface AdvertisedMatchRow {
  role_title?: string;
  charity_name?: string;
  location?: string;
  time_commitment?: string;
  closing_date?: string;
  description?: string;
  role_url?: string;
  charity_url?: string;
  source?: string; // "reach" | "ncvo" | "thirdsector" | "artsjobs"
  match_score?: string;
  match_reasons?: string;
  closing_check?: string;
  scraped_at?: string;
  posted_date?: string;
  is_premium?: string;
  // A role scoring 80%+ found since the researcher's previous visit (27 Nov 2026).
  is_new?: boolean;
}

export interface AdvertisedMatchesResponse {
  candidate: string;
  user: string;
  type: "advertised";
  summary: {
    total: number;
    last_updated: string | null;
    // When this candidate was last successfully scored by the
    // matcher (max MatchRun.completed_at for advertised mode).
    last_scored_at: string | null;
    // Latest mtime across every *_trustee_roles.csv source file.
    // Tells the researcher how fresh the underlying job-board data
    // is — separate from when their candidate was scored against
    // it. Pair of timestamps lets them answer "do I need to refresh
    // sources?" and "do I need to re-score?" independently.
    source_refreshed_at: string | null;
  };
  matches: AdvertisedMatchRow[];
}

export interface User {
  email: string;
  // Server-derived from the ADMIN_EMAILS allow-list. Frontend uses
  // this only to show / hide admin-only affordances (header badge,
  // /admin routes). Not a security boundary — every admin endpoint
  // is independently re-checked with `current_admin` on the server.
  // Optional for backwards compatibility with older API responses.
  is_admin?: boolean;
}

// One general-feedback row, mirroring the backend response shape
// from /api/feedback/general endpoints. Used in the admin inbox.
export interface GeneralFeedbackRow {
  id: number;
  user_email: string;
  text: string;
  page_url: string | null;
  candidate_id: string | null;
  // Display name of the linked candidate, joined in server-side
  // for admin convenience. Null if no candidate_id was captured or
  // the candidate has since been deleted.
  candidate_name: string | null;
  status: "new" | "actioned";
  admin_notes: string | null;
  created_at: string;
  updated_at: string;
}

export interface GeneralFeedbackListResponse {
  count: number;
  feedback: GeneralFeedbackRow[];
}

// Candidate brief — matches GET /api/candidates/{id}.
// In M1.0 the brief was hardcoded into the React component; M1.1
// moves it to the database so adding a new candidate is a row
// insert rather than a frontend deploy.
export interface CandidateBriefData {
  id: string;
  name: string;
  // Researcher who owns this candidate (4 Nov 2026). Admins see a label.
  owner_email?: string | null;
  headline: string;
  facts: { label: string; value: string }[];
  sections: { heading: string; body: string }[];
  // ISO 8601 timestamp when archived; null on active candidates.
  // Frontend uses this to render "Archived" banners and swap the
  // action buttons (Edit/Archive vs Restore/Delete).
  archived_at?: string | null;
  // The full matcher-profile JSON. Returned on detail so the edit
  // form can be pre-populated. Null/missing for legacy seeded
  // candidates that don't have one yet.
  matcher_profile?: Record<string, unknown> | null;
  // Activity (27 Nov 2026). Not opened for pause_days: the daily refresh
  // skips it; archive_days: auto-archived with archived_reason "inactive".
  last_opened_at?: string | null;
  archived_reason?: string | null;
  paused?: boolean;
  pause_days?: number;
  archive_days?: number;
  days_until_archive?: number | null;
  // True when this open woke a paused candidate (a catch-up run started).
  was_paused?: boolean;
}

// Candidate list item — matches each entry in GET /api/candidates.
// A subset of the full brief; just enough for the list page to render
// a row without fetching every brief in full.
export interface CandidateListItem {
  id: string;
  name: string;
  headline: string;
  // ISO 8601 timestamp when archived; null on active candidates.
  archived_at?: string | null;
  organisation_id?: string;
  updated_at?: string | null;
  owner_email?: string | null;
  // Activity (27 Nov 2026). Not opened for pause_days: the daily refresh
  // skips it; archive_days: auto-archived with archived_reason "inactive".
  last_opened_at?: string | null;
  archived_reason?: string | null;
  paused?: boolean;
  pause_days?: number;
  archive_days?: number;
  days_until_archive?: number | null;
  // Roles scoring 80%+ found since this candidate was last opened.
  new_close_matches?: { role_title: string; charity_name: string; match_score: number; role_url?: string | null }[];
}

export interface CandidatesListResponse {
  candidates: CandidateListItem[];
}

// One researcher's rating on one match. Returned from the feedback
// API and rendered as the filled / outlined thumbs-up / thumbs-down
// state on the corresponding match card.
export type FeedbackRating = "up" | "down";
export type FeedbackMatchType = "advertised" | "unadvertised";

export interface FeedbackRow {
  charity_number: string;
  match_type: FeedbackMatchType;
  rating: FeedbackRating;
  comment: string | null;
  user_email: string;
  created_at: string;
  updated_at: string;
}

export interface FeedbackListResponse {
  candidate: string;
  feedback: FeedbackRow[];
}
