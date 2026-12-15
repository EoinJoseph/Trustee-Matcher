// Per-candidate matches view — works for any candidate ID.
//
// Two parallel result sets the researcher toggles between:
//
//   - Unadvertised — small UK charities with vacancy evidence on
//     their own websites. Filterable by closing-status pills, sortable
//     by score / name. The flagship deliverable for the M0/M1
//     work.
//
//   - Advertised — open trustee roles aggregated from public job
//     boards (Reach / NCVO / Third Sector / ArtsJobs). Different
//     schema (role_title-led, includes time commitment + source),
//     so it gets its own card component.
//
// Both views share: page header, back link, About panel. Distinct
// empty states for "candidate not found", "matcher hasn't run for
// this view yet", "filter shows nothing".

"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useParams, useRouter } from "next/navigation";

import AdvertisedMatchCard from "@/components/AdvertisedMatchCard";
import CandidateBrief from "@/components/CandidateBrief";
import ShortlistPanel from "@/components/ShortlistPanel";
import { ownerName } from "@/lib/format";
import { ShortlistProvider, useShortlist } from "@/lib/shortlist";
import Header from "@/components/Header";
import MatchCard from "@/components/MatchCard";
import {
  MatchSearchBar,
  PAGE_SIZE,
  Pagination,
} from "@/components/MatchListControls";
import { LoadingDots } from "@/lib/loadingDots";
import { daysUntilClosing as computeDaysUntilClosing } from "@/lib/closingDate";
import {
  ApiError,
  archiveCandidate,
  cancelMatchRun,
  deleteCandidate,
  deleteCandidateFeedback,
  getAdvertisedGlobalRunStatus,
  getAdvertisedRunStatus,
  getCacheStats,
  getCandidateAdvertisedMatches,
  getCandidateBrief,
  getCandidateFeedback,
  getCandidateMatches,
  getCurrentUser,
  getUnadvertisedRunStatus,
  putCandidateFeedback,
  previewUnadvertisedRun,
  triggerMatchRun,
  unarchiveCandidate,
} from "@/lib/api";
import type {
  AdvertisedRunStatus,
  CacheStats,
  UnadvertisedRunStatus,
} from "@/lib/api";
import type {
  AdvertisedMatchesResponse,
  AdvertisedMatchRow,
  CandidateBriefData,
  FeedbackMatchType,
  FeedbackRating,
  FeedbackRow,
  MatchesResponse,
  MatchRow,
} from "@/lib/types";

type ViewType = "unadvertised" | "advertised";
type StatusFilter = "all" | "open" | "expired" | "no date" | "unparseable";

type ViewState<T> =
  | { kind: "loading" }
  | { kind: "ready"; data: T }
  | { kind: "no-csv" }
  // partialData is whatever's already in the matches CSV when the
  // matcher's still writing to it. Lets the running view show the
  // top results so far below the progress bar so a refresh
  // mid-run keeps the live feel rather than jumping back to a
  // generic spinner. Only the unadvertised flow uses partialData;
  // the advertised flow is fast enough that there's no in-flight
  // CSV to display.
  | { kind: "running"; note: string; partialData?: T }
  | { kind: "error"; message: string };

function formatTimestamp(iso: string): string {
  return new Date(iso).toLocaleString("en-GB", {
    day: "numeric",
    month: "long",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

// Cross-component cancel-stamp helpers. Module-scope so both
// CandidatePage's fetchUnadvertised AND AdvertisedView can use the
// same persistence layer without having to pass functions around.
//
// PERSISTED IN sessionStorage so it survives navigation (back to
// /candidates and re-into the candidate page remounts every
// component, losing in-memory refs). Keyed by (candidate id, pipeline
// type) so cancelling Fiona doesn't suppress the running view for
// Casey, and cancelling advertised doesn't suppress unadvertised.
// Per-tab scope is exactly what we want: a fresh tab starts believing
// the status file again, which is correct because backend state may
// have legitimately changed between sessions.
type CancelPipeline = "unadv" | "adv";
const _cancelStorageKey = (cid: string, type: CancelPipeline) =>
  `tm:cancelledAt:${type}:${cid}`;
function readCancelStamp(cid: string, type: CancelPipeline): string | null {
  if (typeof window === "undefined" || !cid) return null;
  try {
    return window.sessionStorage.getItem(_cancelStorageKey(cid, type));
  } catch {
    return null;
  }
}
function writeCancelStamp(
  cid: string,
  type: CancelPipeline,
  value: string | null,
): void {
  if (typeof window === "undefined" || !cid) return;
  try {
    const k = _cancelStorageKey(cid, type);
    if (value === null) {
      window.sessionStorage.removeItem(k);
    } else {
      window.sessionStorage.setItem(k, value);
    }
  } catch {
    // sessionStorage can throw in private mode / quota — silent
    // fall-through is fine; alt-tab still works on the in-memory state
    // we just lose cross-navigation persistence in that one tab.
  }
}

// Friendly relative time — "just now", "2 hours ago", "3 days ago".
// Used for the "Sources updated X ago" + "Last scored X ago" lines
// where freshness-relative-to-now is what the researcher actually
// cares about. Anything >7 days old falls back to a short date.
function formatRelativeTime(iso: string): string {
  try {
    const then = new Date(iso).getTime();
    const now = Date.now();
    const seconds = Math.max(0, Math.round((now - then) / 1000));
    if (seconds < 60) return "just now";
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return `${minutes} min${minutes === 1 ? "" : "s"} ago`;
    const hours = Math.round(minutes / 60);
    if (hours < 24) return `${hours} hour${hours === 1 ? "" : "s"} ago`;
    const days = Math.round(hours / 24);
    if (days < 7) return `${days} day${days === 1 ? "" : "s"} ago`;
    return new Date(iso).toLocaleDateString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  } catch {
    return iso;
  }
}

// Task #134 - wrap a Charity Websites trigger with a preview-first
// flow. Before firing the (potentially expensive) matcher, fire the
// cheap preview SQL (~5s, no API spend) to get the shortlist size,
// then show a confirm with the count. Returns null if the
// researcher cancels at the preview.
//
// Falls back to direct trigger if the preview itself errors -
// better to let Jane Doe score than block her on a preview hiccup.
async function triggerUnadvertisedWithPreview(
  candidateId: string,
  onCheckingStart?: () => void,
  onCheckingEnd?: () => void,
): Promise<{ status: string; type: string; note?: string } | null> {
  // Surface the ~5s SQL latency to the researcher so the button
  // doesn't look frozen (see Jane Doe's feedback 21 May evening).
  onCheckingStart?.();
  let preview;
  try {
    preview = await previewUnadvertisedRun(candidateId);
  } catch {
    onCheckingEnd?.();
    return triggerMatchRun(candidateId, "unadvertised");
  }
  onCheckingEnd?.();

  const {
    shortlist_size_before_truncation: rawSize,
    shortlist_size_after_truncation: capSize,
    max_size: maxSize,
    would_truncate: wouldTruncate,
    reason,
  } = preview;

  let message: string;
  if (reason === "incomplete_matcher_profile") {
    message =
      "This candidate's brief isn't fully configured yet — " +
      "scoring will run but may return empty. Continue anyway?";
  } else if (capSize === null) {
    message =
      "Could not preview the shortlist size — backend hiccup. " +
      "Run anyway?";
  } else if (wouldTruncate) {
    const before = (rawSize ?? 0).toLocaleString();
    message =
      `Your brief matches ${before} charities.\n\n` +
      `We'll scan the top ${maxSize} by relevance.\n\n` +
      `Tip: tighten the brief (narrower keywords, tighter location, ` +
      `stricter exclusions) for higher-quality results.\n\n` +
      `Proceed with the top ${maxSize}, or cancel to edit the brief?`;
  } else {
    const n = capSize ?? 0;
    message =
      `This will scan ${n.toLocaleString()} ` +
      `${n === 1 ? "charity" : "charities"}.\n\nProceed?`;
  }

  if (!window.confirm(message)) {
    return null;
  }
  return triggerMatchRun(candidateId, "unadvertised");
}


export default function CandidateMatchesPage() {
  const router = useRouter();
  const params = useParams<{ candidateId: string }>();
  const candidateId = params?.candidateId ?? "";

  const [email, setEmail] = useState<string | null>(null);
  const [isAdmin, setIsAdmin] = useState<boolean>(false);
  const [brief, setBrief] = useState<CandidateBriefData | null>(null);
  const [unknownCandidate, setUnknownCandidate] = useState(false);

  // Separate state per view so each loads / errors independently.
  const [unadvertisedState, setUnadvertisedState] = useState<
    ViewState<MatchesResponse>
  >({ kind: "loading" });
  const [advertisedState, setAdvertisedState] = useState<
    ViewState<AdvertisedMatchesResponse>
  >({ kind: "loading" });

  // Soft notice rendered above the unadvertised tab when the status
  // file is "stale" — i.e. the matcher's status file says in-flight
  // but its updated_at is more than 30 minutes old. Most common cause
  // is a uvicorn restart, OOM kill, or Ctrl+C during development.
  // Surfacing this as a red error banner (the original behaviour) was
  // too scary; a researcher just needs to know to click Run again.
  // Auto-driven from fetchUnadvertised — clears the moment the status
  // file shows anything other than "stale".
  const [unadvStaleNotice, setUnadvStaleNotice] = useState(false);

  // Cancel-stamp persistence is in module-scope helpers above —
  // readCancelStamp(candidateId, "unadv"|"adv") + writeCancelStamp.
  // After Cancel returns 200, a timestamp is stamped in sessionStorage.
  // On every subsequent fetch (visibility change, refresh, navigation,
  // polling), if the status file says in-flight BUT its updated_at is
  // older than the stamp, we ignore the file and treat the run as
  // cancelled. Belt-and-braces for the Windows-kill-is-async race
  // that lets a dying subprocess write "filtering" to the file AFTER
  // our cancel endpoint's mark_cancelled call returns.

  // Default to Advertised (the fast, always-available list). When
  // a researcher arrives on a candidate page their first question
  // is "what's open for this person right now?" — that's the
  // advertised pipeline. Unadvertised is heavier and may not have
  // run yet, so it should be a deliberate click rather than the
  // landing view.
  //
  // The redirect URL after a rescore / new-candidate save can also
  // override this via the `?tab=` query string, so a researcher
  // who just clicked "Yes, re-score now" lands on the tab whose
  // run they just kicked off — not the other one.
  // Read ?tab= after mount: reading it in the useState initialiser
  // lost to hydration (the server render always said "advertised"), so
  // links to the charity tab opened on the recruiter tab (3 Nov 2026).
  const [viewType, setViewType] = useState<ViewType>("advertised");
  useEffect(() => {
    const requested = new URLSearchParams(window.location.search).get("tab");
    if (requested === "unadvertised") setViewType("unadvertised");
  }, []);

  // Wrap setViewType so a tab click also writes `?tab=...` into the
  // URL. Without this, refreshing on Charity Websites silently snaps
  // back to Recruiter websites because the initial-state reader sees
  // no `?tab=` param and defaults to "advertised". Uses
  // history.replaceState (not push) so the tab change isn't a
  // separate browser-history step the researcher has to back out of.
  const setViewTypeAndUrl = (next: ViewType) => {
    setViewType(next);
    if (typeof window !== "undefined") {
      const url = new URL(window.location.href);
      url.searchParams.set("tab", next);
      window.history.replaceState({}, "", url.toString());
    }
  };

  // Filters/sort apply to unadvertised only — advertised gets its own
  // simpler sort below.
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [sortBy, setSortBy] = useState<"score" | "name">("score");

  // Feedback state. Loaded once per candidate via a single GET on
  // mount, mutated optimistically as the researcher clicks thumbs.
  // Indexed by the composite "{matchType}::{charityNumber}" so
  // advertised + unadvertised ratings on the same charity number
  // (rare, but possible) don't collide.
  const [feedback, setFeedback] = useState<Map<string, FeedbackRow>>(
    () => new Map(),
  );

  const feedbackKey = (
    matchType: FeedbackMatchType,
    charityNumber: string,
  ) => `${matchType}::${charityNumber}`;

  const handleFeedbackChange = useCallback(
    async (args: {
      charityNumber: string;
      matchType: FeedbackMatchType;
      rating: FeedbackRating | null;
      comment: string | null;
    }) => {
      const key = feedbackKey(args.matchType, args.charityNumber);

      // Snapshot the current value so we can roll back on a server
      // error without a full re-fetch.
      const previous = feedback.get(key);

      try {
        if (args.rating === null) {
          await deleteCandidateFeedback(
            candidateId,
            args.matchType,
            args.charityNumber,
          );
          setFeedback((m) => {
            const next = new Map(m);
            next.delete(key);
            return next;
          });
        } else {
          const row = await putCandidateFeedback(candidateId, {
            charity_number: args.charityNumber,
            match_type: args.matchType,
            rating: args.rating,
            comment: args.comment,
          });
          setFeedback((m) => {
            const next = new Map(m);
            next.set(key, row);
            return next;
          });
        }
      } catch (err) {
        // Roll back UI on failure so the user sees their actual
        // server-side state, not an optimistic lie.
        setFeedback((m) => {
          const next = new Map(m);
          if (previous) {
            next.set(key, previous);
          } else {
            next.delete(key);
          }
          return next;
        });
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        // Best-effort surfacing: console for now. The UI swallows the
        // error gracefully — research workflow shouldn't be blocked
        // by transient feedback-API blips.
        console.error("Feedback save failed:", err);
      }
    },
    [candidateId, feedback, router],
  );

  // Fetch helpers exposed via useCallback so the run-match buttons
  // can re-trigger them after a matcher subprocess finishes.
  //
  // The unadvertised flow fetches BOTH the matches CSV and the
  // matcher's run-status file in parallel, then composes the view
  // state from the combined result. The point: a refresh mid-run
  // (matches CSV exists with partial rows, status file says
  // "scanning") keeps the running progress UI visible WITH the
  // partial matches below — instead of swapping back to a
  // misleading "ready" view that hides the fact a run's still
  // in flight.
  const fetchUnadvertised = useCallback(async () => {
    if (!candidateId) return;
    setUnadvertisedState({ kind: "loading" });

    const [matchesResult, statusResult] = await Promise.allSettled([
      getCandidateMatches(candidateId, { hasEvidence: true }),
      getUnadvertisedRunStatus(candidateId),
    ]);

    const matchesData =
      matchesResult.status === "fulfilled" ? matchesResult.value : null;
    const matchesError =
      matchesResult.status === "rejected" ? matchesResult.reason : null;
    const runStatus =
      statusResult.status === "fulfilled" ? statusResult.value : null;

    // Auth is the same for both — handle once.
    if (matchesError instanceof ApiError && matchesError.status === 401) {
      router.replace("/login");
      return;
    }

    // 1) An in-flight run wins: show the progress UI with whatever
    //    partial matches we've got (even if matches endpoint 404'd
    //    because the matcher hasn't written its first row yet).
    //
    // CANCEL OVERRIDE: if we've just clicked Cancel on this page,
    // ignore in-flight status from the file whose updated_at is
    // older than our cancel timestamp. This sidesteps a Windows
    // race where a dying matcher subprocess writes "filtering"
    // AFTER our backend's mark_cancelled landed, leaving the file
    // in an in-flight state even though everything is genuinely
    // dead. Without this guard, alt-tab → fetchUnadvertised reads
    // the stale "filtering" → UI bounces back to running view even
    // though the user cancelled seconds ago. We trust the local
    // cancel-timestamp over the file when the timestamps say the
    // file is stale relative to our click.
    const inFlightStates = new Set([
      "queued",
      "filtering",
      "scanning",
    ]);
    const cancelledAt = readCancelStamp(candidateId, "unadv");
    const fileIsStaleRelativeToCancel =
      cancelledAt &&
      runStatus?.updated_at &&
      new Date(runStatus.updated_at).getTime() < new Date(cancelledAt).getTime();
    if (
      runStatus &&
      inFlightStates.has(runStatus.status) &&
      !fileIsStaleRelativeToCancel
    ) {
      // Legitimate new in-flight run — file is newer than our last
      // cancel click, so this is a fresh trigger. Clear the cancel
      // guard so future fetches trust the file again.
      writeCancelStamp(candidateId, "unadv", null);
      setUnadvertisedState({
        kind: "running",
        note: runStatus.stage_label || "Matcher running",
        partialData: matchesData ?? undefined,
      });
      return;
    }

    // 2a) Stale notice — derived from this fetch's status read. Set
    //     ONCE here so every code path below clears it correctly: if
    //     status is anything other than "stale" the notice goes away.
    //     A genuine "failed" state is handled separately below as a
    //     hard error — only "stale" (uvicorn restart / OOM / Ctrl+C
    //     interruption) gets the softer banner treatment.
    setUnadvStaleNotice(runStatus?.status === "stale");

    // 2b) Failed → red error state with the matcher's reason. Genuine
    //     crash mid-run that needs the researcher's attention.
    if (runStatus && runStatus.status === "failed") {
      setUnadvertisedState({
        kind: "error",
        message: runStatus.error || "Matcher run failed.",
      });
      return;
    }
    // 2c) Stale → fall through to the matches-CSV-based logic below
    //     so any matches that DID get written before the interruption
    //     still render. The amber notice set in 2a tells the
    //     researcher to click Run when they're ready.

    // 3) No run ever started OR the run has completed cleanly →
    //    fall through to the matches-CSV-based logic.
    if (matchesError instanceof ApiError && matchesError.status === 404) {
      setUnadvertisedState({ kind: "no-csv" });
      return;
    }
    if (matchesError) {
      setUnadvertisedState({
        kind: "error",
        message:
          matchesError instanceof Error
            ? matchesError.message
            : "Could not load matches.",
      });
      return;
    }
    if (matchesData) {
      setUnadvertisedState({ kind: "ready", data: matchesData });
    }
  }, [candidateId, router]);

  const fetchAdvertised = useCallback(() => {
    if (!candidateId) return;
    setAdvertisedState({ kind: "loading" });
    getCandidateAdvertisedMatches(candidateId)
      .then((data) => setAdvertisedState({ kind: "ready", data }))
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) {
          // Auth handled in fetchUnadvertised; ignore here.
          return;
        }
        if (err instanceof ApiError && err.status === 404) {
          setAdvertisedState({ kind: "no-csv" });
          return;
        }
        setAdvertisedState({
          kind: "error",
          message: err instanceof Error ? err.message : "Could not load matches.",
        });
      });
  }, [candidateId]);

  useEffect(() => {
    if (!candidateId) return;

    getCurrentUser()
      .then((u) => { setEmail(u.email); setIsAdmin(Boolean(u.is_admin)); })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
        }
      });

    getCandidateBrief(candidateId, { track: true })
      .then(setBrief)
      .catch((err) => {
        if (err instanceof ApiError && err.status === 404) {
          setUnknownCandidate(true);
        }
      });

    fetchUnadvertised();
    fetchAdvertised();

    // Load any existing feedback for this candidate. Failure here is
    // non-fatal — researchers can still browse and rate matches; we'd
    // just start them with a clean slate if the GET fails.
    getCandidateFeedback(candidateId)
      .then((response) => {
        const next = new Map<string, FeedbackRow>();
        for (const row of response.feedback) {
          next.set(`${row.match_type}::${row.charity_number}`, row);
        }
        setFeedback(next);
      })
      .catch(() => {
        // Silently fall back to empty feedback. The thumbs UI still
        // works; first click will hit PUT and create a fresh row.
      });

    // Refetch matches when the tab regains focus. Covers the case
    // Eoin caught last night: researcher kicks off Refresh Sources
    // on the home page, tabs away to do something else, comes back
    // to a candidate's detail page expecting fresh data. Without
    // this listener the page shows whatever was loaded at mount-time
    // — stale data even though the backend has new matches written.
    //
    // Cheap: the matches API just reads from the DB. No API spend.
    // Triggered only on tab visibility changes, so it doesn't poll
    // when the user can't see the page anyway.
    const onVisible = () => {
      if (document.visibilityState === "visible") {
        fetchUnadvertised();
        fetchAdvertised();
      }
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [candidateId, router, fetchUnadvertised, fetchAdvertised]);

  // Filtered + sorted unadvertised rows.
  const visibleUnadvertised: MatchRow[] = useMemo(() => {
    if (unadvertisedState.kind !== "ready") return [];
    let rows = unadvertisedState.data.matches;
    if (statusFilter !== "all") {
      rows = rows.filter(
        (r) => (r.closing_status || "no date") === statusFilter,
      );
    }
    rows = [...rows].sort((a, b) => {
      if (sortBy === "score") {
        const sa = parseInt(a.match_score || "0", 10);
        const sb = parseInt(b.match_score || "0", 10);
        return sb - sa;
      }
      return (a.charity_name || "").localeCompare(b.charity_name || "");
    });
    return rows;
  }, [unadvertisedState, statusFilter, sortBy]);

  // Advertised rows: just sort by score descending. No filter pills
  // because the advertised CSV doesn't carry a status column —
  // every row was open at scrape time.
  const visibleAdvertised: AdvertisedMatchRow[] = useMemo(() => {
    if (advertisedState.kind !== "ready") return [];
    return [...advertisedState.data.matches].sort((a, b) => {
      const sa = parseInt(a.match_score || "0", 10);
      const sb = parseInt(b.match_score || "0", 10);
      return sb - sa;
    });
  }, [advertisedState]);

  const candidateName = brief?.name ?? candidateId;

  // Counts for the toggle pill labels — show what the researcher
  // would land on before they click.
  const unadvertisedCount =
    unadvertisedState.kind === "ready"
      ? unadvertisedState.data.summary.evidence
      : null;
  const advertisedCount =
    advertisedState.kind === "ready"
      ? advertisedState.data.summary.total
      : null;

  // Summary strip (3 Nov 2026 redesign). Counts only what clears the
  // 60% quality bar, so the numbers match what the researcher sees.
  const scoreOf = (m: { match_score?: string }) => parseInt(m.match_score || "0", 10) || 0;
  const advRows = advertisedState.kind === "ready" ? advertisedState.data.matches : null;
  const unadvRows = unadvertisedState.kind === "ready" ? unadvertisedState.data.matches : null;
  const summaryStats = {
    strong: [...(advRows || []), ...(unadvRows || [])].filter((m) => scoreOf(m) >= 8).length,
    recruiter: advRows ? advRows.filter((m) => scoreOf(m) >= 6).length : null,
    charity: unadvRows ? unadvRows.filter((m) => scoreOf(m) >= 6).length : null,
    best: Math.max(0, ...[...(advRows || []), ...(unadvRows || [])].map(scoreOf)),
  };

  // ---- Render: top-level error / unknown branches ----

  if (unknownCandidate) {
    return (
      <>
        <Header email={email || undefined} isAdmin={isAdmin} />
        <main className="mx-auto max-w-6xl px-4 py-8">
          <a
            href="/candidates"
            className="text-sm text-tu-slate hover:text-tu-ink"
          >
            ← All candidates
          </a>
          <div className="mt-4 card p-8 text-center text-tu-slate">
            <p className="font-medium text-tu-ink">Candidate not found</p>
            <p className="mt-1 text-sm">
              No candidate with ID <code>{candidateId}</code>. Check the URL
              or go back to the candidates list.
            </p>
          </div>
        </main>
      </>
    );
  }

  // While both views are still loading, show a single spinner (no
  // header chrome yet) — closer to a static empty page than a
  // half-rendered tabbed view.
  if (
    unadvertisedState.kind === "loading" &&
    advertisedState.kind === "loading"
  ) {
    return (
      <main className="flex min-h-screen items-center justify-center">
        <p className="text-tu-slate">Loading matches…</p>
      </main>
    );
  }

  // ---- Render: page chrome + toggle + per-view content ----

  return (
    <>
      <Header email={email || undefined} isAdmin={isAdmin} />
      <ShortlistProvider candidateId={candidateId}>
      <main className="mx-auto max-w-[1320px] px-4 pb-16 pt-8 sm:px-6 lg:px-10">
        {/* Page header */}
        <div className="mb-6 flex flex-col gap-4">
          <nav aria-label="Breadcrumb" className="flex items-center gap-2 text-[13px] text-tu-slate">
            <a href="/organisations" className="hover:text-tu-ink">Home</a>
            <span aria-hidden="true">/</span>
            <span className="font-semibold text-tu-ink">{candidateName}</span>
          </nav>
          <div className="flex flex-wrap items-end justify-between gap-4">
            <div className="flex min-w-0 animate-fade-up flex-col gap-2">
              <p className="eyebrow m-0">
                Candidate
                {isAdmin && brief?.owner_email && brief.owner_email !== email?.toLowerCase() ? (
                  <span className="ml-2 rounded-full bg-tu-wash px-2 py-0.5 normal-case tracking-normal text-tu-onWash" title={brief.owner_email}>
                    {ownerName(brief.owner_email)}&rsquo;s candidate
                  </span>
                ) : null}
              </p>
              <h1 className="m-0">{candidateName}</h1>
            </div>
            <CandidateActions
              candidateId={candidateId}
              candidateName={candidateName}
              archivedAt={brief?.archived_at ?? null}
              onArchiveStateChanged={(newArchivedAt) =>
                setBrief((prev) =>
                  prev ? { ...prev, archived_at: newArchivedAt } : prev,
                )
              }
              router={router}
            />
          </div>
          {brief?.archived_at && brief.archived_reason === "inactive" ? (
            <div role="alert" className="flex items-start gap-3 rounded-[10px] border border-tu-warning/30 bg-tu-warningWash px-4 py-3 text-sm text-tu-warning">
              <svg viewBox="0 0 24 24" aria-hidden="true" className="mt-0.5 h-5 w-5 shrink-0 fill-none stroke-current stroke-2"><path d="M12 8v5m0 3h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z" strokeLinecap="round" strokeLinejoin="round" /></svg>
              <div>
                <strong>Auto-archived due to inactivity</strong> on{" "}
                {new Date(brief.archived_at).toLocaleDateString("en-GB", { day: "numeric", month: "long" })}.
                {" "}Nobody opened this candidate for {brief.archive_days ?? 14} days, so matching stopped to save
                costs. Their matches are still here. Click <strong>Restore</strong> to start matching again; it
                catches up on new roles straight away.
              </div>
            </div>
          ) : brief?.archived_at ? (
            <div className="rounded-[10px] bg-tu-warningWash px-4 py-3 text-sm text-tu-warning">
              <strong>Archived</strong> on{" "}
              {new Date(brief.archived_at).toLocaleString("en-GB", {
                day: "numeric",
                month: "long",
                year: "numeric",
              })}
              . This candidate is hidden from the active list. Use{" "}
              <strong>Restore</strong> to put them back.
            </div>
          ) : brief?.was_paused ? (
            <div className="rounded-[10px] bg-tu-wash px-4 py-3 text-sm text-tu-onWash">
              <strong>Welcome back.</strong> This candidate wasn&rsquo;t opened for {brief.pause_days ?? 7} days or more, so
              daily matching was paused. It&rsquo;s catching up on new recruiter-website roles now.
            </div>
          ) : brief ? (
            <p className="m-0 flex items-start gap-2 text-[13px] leading-5 text-tu-subtle">
              <svg viewBox="0 0 24 24" aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 fill-none stroke-current stroke-2"><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" strokeLinecap="round" /></svg>
              <span>
                Matching updates every morning while you keep opening this candidate. Not opened for{" "}
                {brief.pause_days ?? 7} days: daily matching pauses (it catches up when you come back). Not opened
                for {brief.archive_days ?? 14} days: it&rsquo;s archived automatically.
              </span>
            </p>
          ) : null}
        </div>

        {(advRows && advRows.length > 0) || (unadvRows && unadvRows.length > 0) ? (
          <CandidateSummaryStrip stats={summaryStats} />
        ) : null}

        <div className="flex flex-wrap items-start gap-8">
          {/* Brief + shortlist rail. Stacks above the matches below ~900px. */}
          <div className="flex w-full flex-col gap-4 lg:sticky lg:top-[84px] lg:w-[340px] lg:shrink-0">
            <CandidateBrief candidateId={candidateId} />
            <ShortlistPanel candidateName={candidateName} />
          </div>

          <div className="min-w-0 flex-1 basis-[560px]">
        {/* Recruiter websites first (the fast, always-available list),
            charity websites second. Internal values stay
            "advertised"/"unadvertised" for the DB enum + API paths. */}
        <div className="mb-6 flex gap-6 border-b border-tu-line" role="tablist">
          {(
            [
              ["advertised", "Recruiter websites", advertisedCount],
              ["unadvertised", "Charity websites", unadvertisedCount],
            ] as const
          ).map(([value, label, count]) => (
            <button
              key={value}
              type="button"
              role="tab"
              aria-selected={viewType === value}
              onClick={() => setViewTypeAndUrl(value)}
              className={`relative -mb-px inline-flex items-center gap-2 whitespace-nowrap pb-3 text-[15px] font-semibold transition-colors ${
                viewType === value
                  ? "text-tu-ink after:absolute after:inset-x-0 after:bottom-0 after:h-[3px] after:rounded-t after:bg-tu-yellow"
                  : "text-tu-slate hover:text-tu-ink"
              }`}
            >
              {label}
              {count !== null ? (
                <span className="rounded-full bg-tu-sunken px-1.5 text-xs font-semibold leading-[18px] text-tu-slate">
                  {count}
                </span>
              ) : null}
            </button>
          ))}
        </div>

        {viewType === "unadvertised" ? (
          <>
            {unadvStaleNotice ? (
              <div className="mb-4 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
                <span className="font-semibold">Last run was interrupted.</span>{" "}
                The matcher didn&rsquo;t finish (most likely the server
                restarted mid-run). Any matches that were already
                written are shown below. Click{" "}
                <span className="font-semibold">Run charity websites match</span>{" "}
                when you&rsquo;re ready to start a fresh run.
              </div>
            ) : null}
          <UnadvertisedView
            state={unadvertisedState}
            setState={setUnadvertisedState}
            candidateId={candidateId}
            visible={visibleUnadvertised}
            statusFilter={statusFilter}
            setStatusFilter={setStatusFilter}
            sortBy={sortBy}
            setSortBy={setSortBy}
            onRefresh={fetchUnadvertised}
            onCancelStamped={() => {
              writeCancelStamp(candidateId, "unadv", new Date().toISOString());
            }}
            feedback={feedback}
            onFeedbackChange={handleFeedbackChange}
          />
          </>
        ) : (
          <AdvertisedView
            state={advertisedState}
            setState={setAdvertisedState}
            candidateId={candidateId}
            visible={visibleAdvertised}
            candidateName={candidateName}
            onRefresh={fetchAdvertised}
            feedback={feedback}
            onFeedbackChange={handleFeedbackChange}
          />
        )}
          </div>
        </div>
      </main>
      </ShortlistProvider>
    </>
  );
}

// ---- Unadvertised sub-view ----

interface UnadvertisedViewProps {
  state: ViewState<MatchesResponse>;
  setState: (s: ViewState<MatchesResponse>) => void;
  // Called when the user clicks Cancel and the API returns 200.
  // Lets the parent stamp the cancel time so subsequent fetches
  // can ignore stale "filtering" file writes from dying subprocesses.
  onCancelStamped: () => void;
  candidateId: string;
  visible: MatchRow[];
  statusFilter: StatusFilter;
  setStatusFilter: (s: StatusFilter) => void;
  sortBy: "score" | "name";
  setSortBy: (s: "score" | "name") => void;
  onRefresh: () => void;
  feedback: Map<string, FeedbackRow>;
  onFeedbackChange: (args: {
    charityNumber: string;
    matchType: FeedbackMatchType;
    rating: FeedbackRating | null;
    comment: string | null;
  }) => Promise<void>;
}

function UnadvertisedView({
  state,
  setState,
  candidateId,
  visible,
  statusFilter,
  setStatusFilter,
  sortBy,
  setSortBy,
  onRefresh,
  onCancelStamped,
  feedback,
  onFeedbackChange,
}: UnadvertisedViewProps) {
  // Search + pagination, mirrors the advertised view. Researcher
  // pastes a charity name they found manually and confirms our
  // matcher caught it; pagination keeps the page navigable when
  // the matcher returns 50+ rows.
  const [searchQuery, setSearchQuery] = useState("");
  const [currentPage, setCurrentPage] = useState(1);
  // Hide weak charity matches (< 6/10) by default, same bar as the
  // recruiter-websites tab. Added 3 Nov 2026 with the strict skills
  // rule: a skills mismatch now caps at 4, so it drops out of view.
  const [showWeakCharity, setShowWeakCharity] = useState(false);

  // Task #134 follow-up — visible loading state while the preview
  // SQL runs (~5s). Without this the trigger buttons look frozen
  // between click and the confirm modal popping. All three buttons
  // in this view read this and disable + change text while true.
  const [isCheckingBrief, setIsCheckingBrief] = useState(false);

  // Pre-flight cache stats for the Re-run confirm dialog. Fetched
  // once on mount when the matches view is in its "ok" state so
  // the dialog can tell the researcher EXACTLY what their click
  // will cost. Added after the £15-near-miss; see task #59.
  const [cacheStats, setCacheStats] = useState<CacheStats | null>(null);
  // Transient "just cancelled" flag — set when the running view
  // signals onComplete(true), shown as a small banner above the
  // matches list / empty state for visual confirmation.
  const [justCancelled, setJustCancelled] = useState(false);
  // Per-run cost banner — surfaces last_run_cost_* from the status
  // file so the researcher sees what each Re-run actually cost.
  // Same shape as the advertised banner; see task #61.
  const [lastUnadvRunCost, setLastUnadvRunCost] = useState<{
    gbp: number;
    api_calls: number;
    cache_hits: number;
    cache_misses: number;
  } | null>(null);
  useEffect(() => {
    if (state.kind !== "ready") return;
    let cancelled = false;
    getCacheStats(candidateId, "unadvertised")
      .then((s) => {
        if (!cancelled) setCacheStats(s);
      })
      .catch(() => {
        // Endpoint failure is non-blocking — the dialog will fall
        // back to a generic warning if we don't have numbers.
      });
    // Also fetch the latest unadvertised run status — even when not
    // in flight, the file still carries last_run_cost_* from the
    // most recent live run, which we surface as a persistent banner.
    getUnadvertisedRunStatus(candidateId)
      .then((s) => {
        if (cancelled) return;
        if (s.last_run_cost_gbp !== undefined) {
          setLastUnadvRunCost({
            gbp: s.last_run_cost_gbp ?? 0,
            api_calls: s.last_run_api_calls ?? 0,
            cache_hits: s.last_run_cache_hits ?? 0,
            cache_misses: s.last_run_cache_misses ?? 0,
          });
        }
      })
      .catch(() => {
        // 404 = no status file yet; that's fine, no banner.
      });
    return () => {
      cancelled = true;
    };
  }, [state.kind, candidateId]);

  // Task #149 — discourage tab close while preview is in flight.
  // CRITICAL placement: this useEffect MUST be above the conditional
  // early-return branches below (state.kind === "loading" / "error" /
  // "running" / "no-csv" / etc.), otherwise React skips this hook on
  // some renders and triggers the "Rules of Hooks" violation
  // (React error #300, app-error crash on /candidates/[id]).
  useEffect(() => {
    if (!isCheckingBrief) return;
    const handler = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [isCheckingBrief]);

  if (state.kind === "loading") {
    return <p className="text-sm text-tu-slate">Loading charity website matches…</p>;
  }
  if (state.kind === "error") {
    return (
      <div className="rounded-lg border border-red-200 bg-red-50 p-4 text-red-800">
        <p className="font-medium">Could not load matches</p>
        <p className="mt-1 text-sm">{state.message}</p>
      </div>
    );
  }
  if (state.kind === "running") {
    return (
      <UnadvertisedRunningView
        candidateId={candidateId}
        initialNote={state.note}
        partialData={state.partialData}
        onComplete={(cancelled) => {
          if (cancelled) {
            // Stamp the cancel time so future fetches can ignore
            // stale "filtering"/"scanning" file writes that landed
            // BEFORE this click (dying-subprocess race).
            onCancelStamped();
            // OPTIMISTIC cancel transition.
            //
            // Why this exists: the previous version called onRefresh()
            // (= fetchUnadvertised) after a successful cancel. That
            // set state to "loading" then re-read the status file. If
            // the read landed before mark_cancelled's write had fully
            // propagated (Windows file-system latency, in-flight write
            // races with the dying subprocess, etc.) the matcher's
            // last "scanning" status would still be in the file and
            // fetchUnadvertised would put us right back into the
            // "running" view — the exact symptom Eoin hit on 12 May
            // 2026 where the cancelled banner flashed for half a
            // second then bounced back to scanning.
            //
            // The cancel API returns 200 only AFTER mark_cancelled
            // has been called (and after a 250ms settle so any in-
            // flight subprocess writes have landed first). So when
            // we get here, the backend is genuinely done. Trust the
            // 200 and skip the round-trip — show the matches we
            // already have in partialData (or the empty state if
            // none) and let the next mount / visibility change re-
            // sync with the backend.
            setJustCancelled(true);
            if (state.partialData && state.partialData.matches.length > 0) {
              setState({ kind: "ready", data: state.partialData });
            } else {
              setState({ kind: "no-csv" });
            }
          } else {
            // Natural completion — fetch the final matches list.
            onRefresh();
          }
        }}
        onFailed={(message) => setState({ kind: "error", message })}
      />
    );
  }
  // Shared "just cancelled" banner — same idea as the advertised side.
  // Appears above the matches list / empty state for visual
  // confirmation that pressing Cancel actually did something.
  // Dismissible with the small ×; auto-clears on next run trigger.
  const cancelledBanner = justCancelled ? (
    <div className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
      <p>
        <span className="font-semibold">Cancelled.</span>{" "}
        Re-run whenever you&rsquo;re ready — anything scored before
        the cancel is in the cache, so a fresh run won&rsquo;t
        double-charge for those charities.
      </p>
      <button
        type="button"
        onClick={() => setJustCancelled(false)}
        aria-label="Dismiss cancellation notice"
        className="shrink-0 rounded-md p-1 text-amber-700 hover:bg-amber-100"
      >
        ×
      </button>
    </div>
  ) : null;

  // Task #149 — persistent "Checking your brief" banner. Rendered at
  // the top of EVERY state-branch return in this view, so the
  // researcher always sees the preview is in flight regardless of
  // which inner branch the status poll has switched to mid-fetch.
  // The historic bug: clicking "Re-run", alt-tabbing, returning to
  // find the inner state had transitioned (status poll fired) and
  // the "Checking…" text had vanished — looked like the matcher
  // had reset and the researcher needed to click again.
  const checkingBriefBanner = isCheckingBrief ? (
    <div
      role="status"
      aria-live="polite"
      className="mb-4 flex items-center gap-3 rounded-lg border border-tu-yellow bg-tu-yellow/10 px-4 py-3 text-sm text-tu-ink"
    >
      <svg
        className="h-4 w-4 shrink-0 animate-spin text-tu-ink"
        viewBox="0 0 24 24"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
      >
        <circle className="opacity-30" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
        <path
          d="M4 12a8 8 0 018-8"
          stroke="currentColor"
          strokeWidth="4"
          strokeLinecap="round"
        />
      </svg>
      <p>
        <span className="font-semibold">Checking your brief…</span>{" "}
        Please stay on this page — counting matching charities takes
        about 5 seconds.
      </p>
    </div>
  ) : null;

  if (state.kind === "no-csv") {
    const trigger = async () => {
      // Clear the cancelled banner — starting a new run, the banner
      // would lie about the current state if it lingered.
      setJustCancelled(false);
      try {
        const result = await triggerUnadvertisedWithPreview(
          candidateId,
          () => setIsCheckingBrief(true),
          () => setIsCheckingBrief(false),
        );
        if (result === null) {
          // Researcher cancelled at the preview confirm — bail.
          return;
        }
        setState({
          kind: "running",
          note:
            result.note ||
            "Reading charity websites in the background. " +
              "Results appear here when it's done.",
        });
      } catch (err) {
        setState({
          kind: "error",
          message:
            err instanceof ApiError
              ? `${err.detail} (${err.status})`
              : "Could not start matcher run.",
        });
      }
    };
    return (
      <>
        {checkingBriefBanner}
        {cancelledBanner}
        <div className="card p-6">
          <p className="font-semibold">No charity website matches yet</p>
          <p className="mt-2 text-sm text-tu-slate">
            Search the UK charity registers for charities that fit this brief,
            then read each one&rsquo;s own website for a trustee vacancy. These
            roles are usually never advertised.
          </p>
          <button
            onClick={trigger}
            disabled={isCheckingBrief}
            className="btn-primary mt-3"
          >
            {isCheckingBrief ? "Checking your brief\u2026" : "Run charity websites match"}
          </button>
        </div>
      </>
    );
  }

  // Task #114 — distinct "matcher ran, found 0 results" empty state.
  // Was: bouncing back to the "Run unadvertised match" CTA, which
  // looked like the matcher had silently failed to even start. Now:
  // an explicit signal that the run succeeded with no qualifying
  // charities, with a hint that a sparser brief tends to produce
  // zero matches. Surfaced 19 May 2026 from Brendan's "equestrian
  // cahrity" brief returning 0 unadvertised matches.
  if (state.data.matches.length === 0) {
    // Task #122 — empty state needs its own Re-run trigger so
    // researchers who just edited the brief have a one-click path
    // back into a fresh scoring run. Defined inline because the
    // shared `triggerRerun` further down isn't in scope here yet
    // (it depends on `data = state.data` which we haven't bound).
    const triggerEmptyRerun = async () => {
      setJustCancelled(false);
      try {
        const result = await triggerUnadvertisedWithPreview(
          candidateId,
          () => setIsCheckingBrief(true),
          () => setIsCheckingBrief(false),
        );
        if (result === null) {
          // Researcher cancelled at the preview confirm — bail.
          return;
        }
        setState({
          kind: "running",
          note:
            result.note ||
            "Filter + scan + Claude evaluation running in the background.",
        });
      } catch (err) {
        setState({
          kind: "error",
          message:
            err instanceof ApiError
              ? `${err.detail} (${err.status})`
              : "Could not start matcher run.",
        });
      }
    };
    return (
      <>
        {checkingBriefBanner}
        {cancelledBanner}
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-6 text-amber-900">
          <p className="font-semibold">0 charities found</p>
          <p className="mt-2 text-sm">
            The charity websites pipeline ran successfully but didn&rsquo;t
            find any charities that qualify against this brief. A more
            detailed brief — especially richer cause/interest keywords
            and a clearer geography — usually helps.
          </p>
          <p className="mt-2 text-sm">
            Edit the brief first, then re-run. Re-running with the
            existing brief will produce the same empty list, so
            it&rsquo;s not worth the API spend.
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <a
              href={`/candidates/${candidateId}/edit`}
              className="btn-primary"
            >
              Edit brief
            </a>
            <button
              type="button"
              onClick={triggerEmptyRerun}
              className="btn-secondary"
             disabled={isCheckingBrief}>
              {isCheckingBrief ? "Checking your brief\u2026" : "Re-run charity websites match"}
            </button>
          </div>
        </div>
      </>
    );
  }

  const data = state.data;
  const counts = data.matches.reduce<Record<string, number>>((acc, r) => {
    const s = r.closing_status || "no date";
    acc[s] = (acc[s] || 0) + 1;
    return acc;
  }, {});

  // Re-run trigger for an existing unadvertised list. Same shape as
  // the advertised Re-score button but with a confirm prompt that
  // reads ACTUAL cache state — not just "could be £0 or could be £15"
  // hedging like the previous version. Researcher sees real numbers
  // before they commit. Added after Eoin's £15-near-miss.
  const triggerRerun = async () => {
    // Build the confirm text from cache stats if we have them.
    // Falls back to a generic warning if the endpoint failed.
    let message: string;
    if (cacheStats && cacheStats.estimated_total !== null) {
      const total = cacheStats.estimated_total;
      const cached = cacheStats.cached_count;
      const cost = cacheStats.estimated_cost_gbp ?? 0;
      const costLine =
        cost < 0.50
          ? "Estimated cost: under 50p (mostly cache hits)."
          : cost < 2
            ? `Estimated cost: ~£${cost.toFixed(2)} (mostly cached, ` +
              `paying for changed websites only).`
            : `Estimated cost: ~£${cost.toFixed(2)}.`;
      message =
        `Re-run charity websites match?\n\n` +
        `Cache state: ${cached} of ~${total} charities already ` +
        `evaluated against the current brief.\n\n` +
        `${costLine}\n\n` +
        `Real cost shows in the header chip as it runs.`;
    } else {
      message =
        "Re-run charity websites match?\n\n" +
        "Real cost shows in the header chip as it runs.";
    }
    const ok = window.confirm(message);
    if (!ok) return;
    // Starting a new run — clear the "just cancelled" banner so it
    // doesn't linger and lie about current state.
    setJustCancelled(false);
    try {
      const result = await triggerUnadvertisedWithPreview(
          candidateId,
          () => setIsCheckingBrief(true),
          () => setIsCheckingBrief(false),
        );
        if (result === null) {
          // Researcher cancelled at the preview confirm — bail.
          return;
        }
      setState({
        kind: "running",
        note:
          result.note ||
          "Filter + scan + Claude evaluation running in the background.",
        partialData: data,
      });
    } catch (err) {
      setState({
        kind: "error",
        message:
          err instanceof ApiError
            ? `${err.detail} (${err.status})`
            : "Could not start matcher run.",
      });
    }
  };

  return (
    <>
      {checkingBriefBanner}
      {cancelledBanner}
      <div className="mb-1 flex items-start justify-between gap-3">
        <p className="text-sm text-tu-slate">
          {data.summary.evidence} charities with vacancy evidence (out of{" "}
          {data.summary.total} total scanned)
        </p>
        <div className="flex flex-col items-end gap-1">
          <button
            type="button"
            onClick={triggerRerun}
            title="Re-run the full charity websites pipeline — rescans every charity website + re-evaluates with Sonnet. First run is ~£12; subsequent runs are mostly cache hits and cost pennies."
            className="text-sm font-medium text-tu-slate underline-offset-2 hover:text-tu-ink hover:underline"
           disabled={isCheckingBrief}>
            {isCheckingBrief ? "Checking\u2026" : "Re-run"}
          </button>
          {/* Per-run cost banner. Same shape as advertised — surfaces
              what the last Re-run actually cost so the researcher
              (and TU finance) can see spend at a glance. VAT-inclusive
              to match the header chip and the Anthropic invoice. */}
          {lastUnadvRunCost ? (
            <p
              className="text-[11px] text-tu-slate"
              title={
                `${lastUnadvRunCost.api_calls} live Sonnet call` +
                `${lastUnadvRunCost.api_calls === 1 ? "" : "s"} + ` +
                `${lastUnadvRunCost.cache_hits} cache hit` +
                `${lastUnadvRunCost.cache_hits === 1 ? "" : "s"} on the ` +
                `last Re-run.\n\n` +
                `£${(lastUnadvRunCost.gbp * 1.20).toFixed(2)} incl. VAT ` +
                `(£${lastUnadvRunCost.gbp.toFixed(2)} ex VAT). Estimate ` +
                `only — see Anthropic Console for exact billing.`
              }
            >
              Last Re-run: £{(lastUnadvRunCost.gbp * 1.20).toFixed(2)} ·{" "}
              {lastUnadvRunCost.api_calls} call
              {lastUnadvRunCost.api_calls === 1 ? "" : "s"}
              {lastUnadvRunCost.cache_hits > 0
                ? `, ${lastUnadvRunCost.cache_hits} cached`
                : ""}
            </p>
          ) : null}
        </div>
      </div>
      <p className="mb-4 text-xs text-tu-slate">
        {data.summary.last_scored_at ? (
          <>
            This candidate scored{" "}
            <strong className="font-medium text-tu-ink">
              {formatRelativeTime(data.summary.last_scored_at)}
            </strong>
          </>
        ) : (
          "This candidate not yet scored"
        )}
      </p>

      {/* Filters */}
      <div className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex gap-1 overflow-x-auto">
          {(
            [
              ["all", `All (${data.matches.length})`],
              ["open", `Open (${counts["open"] || 0})`],
              ["no date", `Rolling (${counts["no date"] || 0})`],
              ["expired", `Expired (${counts["expired"] || 0})`],
              ["unparseable", `Unclear date (${counts["unparseable"] || 0})`],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              onClick={() => setStatusFilter(value)}
              className={`whitespace-nowrap rounded-full border px-3 py-1.5 text-sm font-medium transition-colors ${
                statusFilter === value
                  ? "border-tu-yellow bg-tu-yellow text-tu-ink"
                  : "border-tu-line bg-white text-tu-slate hover:bg-tu-mist"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2 text-sm">
          <label htmlFor="sort" className="text-tu-slate">
            Sort:
          </label>
          <select
            id="sort"
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value as "score" | "name")}
            className="rounded-md border border-tu-line bg-white px-2 py-1.5"
          >
            <option value="score">Match score</option>
            <option value="name">Charity name</option>
          </select>
        </div>
      </div>

      {/* Cards */}
      {visible.length === 0 ? (
        <p className="card p-8 text-center text-tu-slate">
          No matches with this filter.
        </p>
      ) : (() => {
        // Search filter — case-insensitive substring across charity
        // name, role summary, and evidence quote. Researcher pastes
        // a charity name they spotted manually; if our matcher
        // surfaced it the row appears, otherwise nothing.
        const isStrong = (m: MatchRow) =>
          parseInt(m.match_score || "0", 10) >= 6;
        const weakCount = visible.filter((m) => !isStrong(m)).length;
        const qualityFiltered = showWeakCharity
          ? visible
          : visible.filter(isStrong);
        const q = searchQuery.trim().toLowerCase();
        const filtered = q
          ? qualityFiltered.filter((m) =>
              [m.charity_name, m.role_summary, m.evidence_quote]
                .some((f) => (f || "").toLowerCase().includes(q)),
            )
          : qualityFiltered;
        const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
        const safePage = Math.min(Math.max(1, currentPage), totalPages);
        const start = (safePage - 1) * PAGE_SIZE;
        const paged = filtered.slice(start, start + PAGE_SIZE);
        return (
        <div className="flex flex-col gap-3">
          <MatchSearchBar
            query={searchQuery}
            onChange={(s) => {
              setSearchQuery(s);
              setCurrentPage(1);
            }}
            placeholder="Search by charity name or role summary…"
            resultCount={filtered.length}
            totalCount={qualityFiltered.length}
          />
          {weakCount > 0 && (
            <button
              type="button"
              onClick={() => {
                setShowWeakCharity((v) => !v);
                setCurrentPage(1);
              }}
              className="self-start text-sm text-tu-slate hover:text-tu-ink underline-offset-2 hover:underline"
            >
              {showWeakCharity
                ? `Hide ${weakCount} weak match${weakCount === 1 ? "" : "es"} (<60%)`
                : `Show all matches (${weakCount} weak match${weakCount === 1 ? "" : "es"} hidden, <60%)`}
            </button>
          )}
          {paged.map((m, i) => {
            // Index suffix guarantees uniqueness even when two rows
            // share a charity_number — happens when a charity is
            // registered in both CCEW and OSCR, or for the rare
            // duplicate slipping through the shortlist build.
            const fb = m.registered_charity_number
              ? feedback.get(`unadvertised::${m.registered_charity_number}`)
              : undefined;
            return (
              <MatchCard
                key={`${m.registered_charity_number || m.charity_name || ""}-${i}`}
                match={m}
                feedback={
                  fb
                    ? { rating: fb.rating, comment: fb.comment }
                    : { rating: null, comment: null }
                }
                onFeedbackChange={onFeedbackChange}
              />
            );
          })}
          <Pagination
            current={safePage}
            totalPages={totalPages}
            onChange={setCurrentPage}
          />
        </div>
        );
      })()}
    </>
  );
}

// ---- Advertised sub-view ----

interface AdvertisedViewProps {
  state: ViewState<AdvertisedMatchesResponse>;
  setState: (s: ViewState<AdvertisedMatchesResponse>) => void;
  candidateId: string;
  visible: AdvertisedMatchRow[];
  candidateName: string;
  onRefresh: () => void;
  feedback: Map<string, FeedbackRow>;
  onFeedbackChange: (args: {
    charityNumber: string;
    matchType: FeedbackMatchType;
    rating: FeedbackRating | null;
    comment: string | null;
  }) => Promise<void>;
}

function AdvertisedView({
  state,
  setState,
  candidateId,
  visible,
  candidateName,
  onRefresh,
  feedback,
  onFeedbackChange,
}: AdvertisedViewProps) {
  // Local "refreshing" flag for the in-place refresh button. Keeps
  // the matches list visible while the refresh is in flight rather
  // than swapping the whole view back to a "running" state — the
  // researcher can keep reading what they've already got.
  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  // Real progress driven by polling /match-runs/advertised/status —
  // the backend writes per-scraper updates as it works through them.
  const [refreshStatus, setRefreshStatus] = useState<AdvertisedRunStatus | null>(null);
  // Transient "just cancelled" flag. Set when the polling loop sees a
  // "cancelled" status; rendered as a small inline banner above the
  // matches list / empty state so the researcher gets visual
  // confirmation. Cleared when they trigger a new run.
  const [justCancelled, setJustCancelled] = useState(false);
  // Soft amber notice rendered above the matches when this candidate's
  // advertised status file is "stale" — the in-flight state's
  // updated_at is more than 8 minutes old, most commonly because a
  // previous match_advertised subprocess was killed (uvicorn restart,
  // refresh-all cancel before reaching this candidate, OOM, Ctrl+C in
  // dev). Surfacing as a red error banner was too scary; researchers
  // just need to know to click Re-score again.
  const [advStaleNotice, setAdvStaleNotice] = useState(false);
  // Persistent per-run cost banner. `refreshStatus` clears 800ms
  // after completion so the bar UI doesn't linger; the cost data
  // needs to live independently so the researcher can read what
  // their last refresh cost long after the bar has gone. Captured
  // from the status response when a completed run carries the
  // last_run_cost_* fields populated by the matcher.
  const [lastRunCost, setLastRunCost] = useState<{
    usd: number;
    gbp: number;
    api_calls: number;
    cache_hits: number;
    cache_misses: number;
  } | null>(null);

  // Search + pagination state. Search is the validation tool —
  // researcher pastes a charity name they found manually and
  // confirms the matcher caught it; pagination keeps the page
  // navigable when the matcher returns 100+ roles.
  const [searchQuery, setSearchQuery] = useState("");
  const [currentPage, setCurrentPage] = useState(1);
  // Hide weak matches (score < 6 / 10 = "<60%") by default. A
  // researcher's job is to send candidates the BEST roles, not
  // triage 80+ where the bottom half has at least one major
  // mismatch (wrong geography, wrong cause, wrong commitment).
  // The toggle below flips this for the rare case where a
  // researcher wants to spot-check the long tail or audit
  // Sonnet's calibration on borderline scores.
  const [showWeakMatches, setShowWeakMatches] = useState(false);
  const WEAK_MATCH_THRESHOLD = 6;

  // Task #168 — hide roles closing within 7 days from today by
  // default. Jane Doe's feedback: researchers can't realistically prep
  // and send a candidate to a role that closes inside a week, and
  // those rows just pollute the list. Default hidden, with a notice
  // + toggle for the edge case where she wants to see them. The
  // backend already filters at scrape time (CLOSING_DAYS_FLOOR = 7
  // in match_advertised.py) but the gap shrinks day-by-day after
  // scoring, so we recompute client-side against today.
  const [showClosingSoon, setShowClosingSoon] = useState(false);
  const CLOSING_SOON_DAYS = 7;

  // Hard ceiling on how long we'll keep polling — guards against the
  // status file getting stuck in a "running" state after a server
  // restart or other weirdness. Reach alone takes ~3 minutes (it
  // paginates through 80+ pages), so the full refresh + match can
  // legitimately run 4-6 minutes on a slow network. 10 minutes is
  // a generous buffer that still ensures a truly stuck run doesn't
  // spin the bar forever.
  const MAX_POLL_MS = 10 * 60 * 1000;
  const POLL_INTERVAL_MS = 2000;

  // Treat these as "still going" — show the progress bar, disable the
  // refresh button. Anything else either means done (completed) or
  // bailed (failed/stale) and the UI returns to the idle state.
  const IN_FLIGHT_STATUSES = ["queued", "refreshing", "matching"] as const;
  type InFlightStatus = (typeof IN_FLIGHT_STATUSES)[number];

  function isInFlight(s: AdvertisedRunStatus["status"]): s is InFlightStatus {
    return (IN_FLIGHT_STATUSES as readonly string[]).includes(s);
  }

  // Polling loop — separated from the trigger so we can rejoin an
  // already-running run on mount.
  //
  // The `source` argument decides which status endpoint to poll:
  //
  //   - "per-candidate" — the in-place Refresh button on this page
  //     triggered a score-only run. Reads per-candidate status.
  //
  //   - "global" — the home page's "Refresh source data" button
  //     triggered a refresh-all that's currently mid-flight. Reads
  //     the global status. Picking the right source matters because
  //     the per-candidate file ISN'T written during a refresh-all
  //     (that path only updates the global file), so polling
  //     per-candidate during a global run sees stale "completed"
  //     and the bar disappears prematurely.
  const pollUntilDone = useCallback(async (
    source: "per-candidate" | "global",
  ) => {
    const pollStartedAt = Date.now();
    let cancelled = false;
    const stopRefresh = () => {
      cancelled = true;
      setRefreshing(false);
      setTimeout(() => setRefreshStatus(null), 800);
    };

    while (!cancelled) {
      if (Date.now() - pollStartedAt > MAX_POLL_MS) {
        setRefreshError("Refresh took too long; check the server logs.");
        stopRefresh();
        return;
      }
      try {
        const s =
          source === "global"
            ? await getAdvertisedGlobalRunStatus()
            : await getAdvertisedRunStatus(candidateId);
        // Both shapes share the relevant fields (status, stage_label,
        // progress); cast through unknown so we can store either in
        // the same state slot. The bar UI reads the same fields
        // regardless of source.
        setRefreshStatus(s as unknown as AdvertisedRunStatus);

        if (s.status === "completed") {
          // Capture the cost summary from the completed status so the
          // banner survives the 800ms cleanup. Only the per-candidate
          // status carries last_run_cost_* (the global file is shared
          // and doesn't track per-candidate cost).
          if (source === "per-candidate") {
            const ad = s as AdvertisedRunStatus;
            if (ad.last_run_cost_usd !== undefined) {
              setLastRunCost({
                usd: ad.last_run_cost_usd ?? 0,
                gbp: ad.last_run_cost_gbp ?? 0,
                api_calls: ad.last_run_api_calls ?? 0,
                cache_hits: ad.last_run_cache_hits ?? 0,
                cache_misses: ad.last_run_cache_misses ?? 0,
              });
            }
          }
          onRefresh();
          stopRefresh();
          return;
        }
        if (s.status === "failed") {
          setRefreshError(s.error || "Refresh failed.");
          stopRefresh();
          return;
        }
        if (s.status === "stale") {
          // Soft treatment, not a red error. The matcher subprocess
          // died (uvicorn restart, OOM, prior run killed) but matches
          // that DID get scored are still on disk. Surface an amber
          // banner above the matches and stop polling cleanly.
          setAdvStaleNotice(true);
          onRefresh();
          stopRefresh();
          return;
        }
        // "cancelled" is a clean terminal state — researcher pressed
        // the Cancel button. Stop polling silently (no error banner),
        // raise the "just cancelled" flag so the view shows a small
        // confirmation banner instead of letting the empty state look
        // like nothing happened.
        if (s.status === "cancelled") {
          setJustCancelled(true);
          onRefresh();
          stopRefresh();
          return;
        }
        // Global endpoint returns {status: null} when no run has
        // ever happened — treat as "done" if we somehow see it
        // mid-poll (shouldn't happen, but be defensive).
        if (source === "global" && s.status === null) {
          stopRefresh();
          return;
        }
      } catch (err) {
        // 404 = status file not yet written; that's fine on the very
        // first poll, just keep going. Anything else is a real error.
        if (!(err instanceof ApiError && err.status === 404)) {
          setRefreshError(
            err instanceof ApiError
              ? `${err.detail} (${err.status})`
              : "Could not read refresh status.",
          );
          stopRefresh();
          return;
        }
      }
      await new Promise((r) => setTimeout(r, POLL_INTERVAL_MS));
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [candidateId, onRefresh]);

  // On mount, decide whether ANY refresh is currently in flight for
  // this view and rejoin its polling loop if so. Two flavours:
  //
  //   1. Global refresh-all is running across the whole system —
  //      poll the global endpoint, the bar reflects cross-candidate
  //      progress.
  //   2. Per-candidate score-only is running just for this candidate
  //      (researcher kicked it off, then navigated away to another
  //      tab and came back) — poll per-candidate, the bar reflects
  //      "scoring role X of Y" for this candidate's Sonnet pass.
  //
  // Without the per-candidate check, navigating away mid-Sonnet-run
  // and back makes the bar vanish even though the matcher subprocess
  // is genuinely still running on the backend. Eoin caught this on
  // the first live trial.
  //
  // Global takes priority — if a refresh-all is running, the per-
  // candidate file may be stale ("completed" from a previous run)
  // because per-candidate writes don't happen during refresh-all.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      // Cancel-stamp check happens INSIDE each status branch below
      // (per-candidate uses `updated_at`; global uses `started_at`,
      // since global status doesn't have updated_at on every poll).
      // Sourced from sessionStorage so it survives navigation —
      // crucial for the "Cancel → back to /candidates → re-into the
      // candidate → bar shouldn't bounce back" case.
      const cancelledAt = readCancelStamp(candidateId, "adv");

      try {
        const g = await getAdvertisedGlobalRunStatus();
        if (cancelled) return;
        if (g.status && isInFlight(g.status)) {
          // Same cancel-stamp filter as per-candidate. Global status
          // exposes `started_at` (when the refresh-all began); if
          // that's older than our cancel click, treat it as
          // already-cancelled and DON'T rejoin polling. Defensive: a
          // researcher who cancels the global refresh and navigates
          // away/back shouldn't see the bar resurrect itself.
          const globalStarted = g.started_at ?? null;
          const globalIsStale =
            cancelledAt &&
            globalStarted &&
            new Date(globalStarted).getTime() < new Date(cancelledAt).getTime();
          if (!globalIsStale) {
            setRefreshing(true);
            pollUntilDone("global");
            return;
          }
          // Fall through to clearing the stamp via the per-candidate
          // branch below — once we've decided to ignore a stale
          // in-flight, the next genuinely-new run should be trusted.
        }
      } catch {
        // Endpoint failure is non-blocking; fall through to the
        // per-candidate check.
      }

      try {
        const local = await getAdvertisedRunStatus(candidateId);
        if (cancelled) return;
        // Stale on first read → soft amber notice, no polling. Most
        // common cause: previous match_advertised was killed (refresh-
        // all cancel before reaching this candidate, uvicorn restart,
        // OOM). Researchers just need to know to click Re-score again.
        if (local.status === "stale") {
          setAdvStaleNotice(true);
        }
        if (isInFlight(local.status)) {
          // CANCEL OVERRIDE: if a Cancel click is on record in
          // sessionStorage and the status file's updated_at is older
          // than that click, the in-flight state is a ghost from a
          // dying subprocess that wrote one last "matching" line
          // before taskkill caught it. Don't rejoin polling — just
          // raise the "just cancelled" banner and treat the file as
          // terminal. Mirrors the fetchUnadvertised logic in the
          // parent (lines around `cancelledAt = readCancelStamp(...,
          // "unadv")`).
          const fileIsStaleRelativeToCancel =
            cancelledAt &&
            local.updated_at &&
            new Date(local.updated_at).getTime() <
              new Date(cancelledAt).getTime();
          if (fileIsStaleRelativeToCancel) {
            // Stale in-flight from a dying subprocess that wrote AFTER
            // our cancel — suppress the running view by leaving
            // `refreshing` at its default (false). Deliberately do NOT
            // re-set `justCancelled` here: the "Cancelled" banner is
            // immediate feedback for the moment of clicking Cancel;
            // by the time the user has navigated away and back, they
            // have implicitly acknowledged it. Re-popping the banner
            // on every mount is noise. (They can still click Re-run
            // to start a fresh run, which clears the cancel stamp.)
          } else {
            // Legitimate in-flight run — the file is newer than any
            // cancel click, so this is a fresh trigger from another
            // tab / process. Clear the cancel stamp so future fetches
            // trust the file again, then join the polling loop.
            writeCancelStamp(candidateId, "adv", null);
            setRefreshing(true);
            // Pre-seed the status from this initial fetch so the bar
            // renders immediately rather than after the first poll
            // tick (~2s of "0%" while we wait).
            setRefreshStatus(local);
            pollUntilDone("per-candidate");
          }
        }
        // Whether or not the run is in flight, surface the last run's
        // cost summary if the status file remembers one. Means the
        // banner shows up after page refreshes / re-mounts, not just
        // immediately after the run completes.
        if (local.last_run_cost_usd !== undefined) {
          setLastRunCost({
            usd: local.last_run_cost_usd ?? 0,
            gbp: local.last_run_cost_gbp ?? 0,
            api_calls: local.last_run_api_calls ?? 0,
            cache_hits: local.last_run_cache_hits ?? 0,
            cache_misses: local.last_run_cache_misses ?? 0,
          });
        }
      } catch {
        // 404 = no per-candidate status file yet, that's fine.
        // Anything else: leave the page in idle state, researcher
        // can still hit Refresh manually.
      }
    })();
    return () => {
      cancelled = true;
    };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [candidateId]);

  // Shared refresh action. Used both by the "no matches yet" first-run
  // button and the in-place "Refresh" button. Score-only path —
  // re-scores this candidate against existing source CSVs. Fast
  // (~2-5s). Polls per-candidate status.
  const triggerRefresh = async () => {
    setRefreshError(null);
    setRefreshing(true);
    setRefreshStatus(null);
    // Clear the "just cancelled" banner — starting fresh, the banner
    // would lie about the run state if it stuck around.
    setJustCancelled(false);
    // Clear any prior cancel stamp — a deliberate fresh run is the
    // explicit signal that the researcher wants to trust the file
    // again. Without this, the mount-time rejoin would discard the
    // new run's in-flight status if any older cancel stamp was
    // still in sessionStorage.
    writeCancelStamp(candidateId, "adv", null);
    // Clear the stale notice too — explicit Re-score is the signal
    // that the researcher has acknowledged the previous run was
    // interrupted and wants to try again.
    setAdvStaleNotice(false);

    try {
      await triggerMatchRun(candidateId, "advertised");
    } catch (err) {
      setRefreshError(
        err instanceof ApiError
          ? `${err.detail} (${err.status})`
          : "Could not refresh recruiter website matches.",
      );
      setRefreshing(false);
      return;
    }

    await pollUntilDone("per-candidate");
  };

  // Compute a 0-100 percentage from the polled status, with a small
  // floor so the bar always shows a sliver of progress (the user
  // sees "something is happening" even before the first scraper
  // finishes).
  const refreshProgress = (() => {
    if (!refreshStatus) return 0;
    if (refreshStatus.status === "completed") return 100;
    const p = refreshStatus.progress;
    if (!p || !p.total) return 5;
    return Math.max(5, Math.min(100, Math.round((p.current / p.total) * 100)));
  })();

  // Cancel handler for the in-flight advertised run. Best-effort:
  // the backend kills the wrapper process tree (so the matcher
  // subprocess + any grandchildren stop), then marks the status
  // as "cancelled". The polling loop detects "cancelled" as a
  // terminal state and stops the progress bar.
  //
  // UX gotcha worth pinning: the API call returns in ~100ms but the
  // frontend's polling loop is on a 2-3 second interval, so the
  // progress bar can keep animating for up to ~3 seconds after the
  // click before the polled status flips to "cancelled" and the
  // bar disappears. Without explicit handling, the button would
  // pop back from "Cancelling…" to "Cancel" after 100ms — making
  // the click look like it did nothing during the polling lag.
  //
  // Fix: keep `cancelling` true until the polling loop actually
  // sees the cancelled status (or a safety timeout fires). The
  // progress panel reads `cancelling` and switches into a clearly
  // "stopping" visual state — greyed bar + "Cancelling…" stage
  // label — so the researcher gets immediate, obvious feedback.
  const [cancelling, setCancelling] = useState(false);
  const handleCancelAdvertised = async () => {
    setCancelling(true);
    try {
      await cancelMatchRun(candidateId, "advertised");
      // Stamp the cancel timestamp BEFORE the optimistic finalisation
      // below. This is the load-bearing fix that stops the run view
      // bouncing back after alt-tab / nav-away-and-back (mirrors the
      // unadvertised fix in 5b11cf9 + 4464aae). Without this, the
      // mount-time rejoin useEffect below sees the status file's
      // in-flight content (a dying subprocess can write "matching"
      // for a few hundred ms after taskkill) and re-starts polling,
      // showing the running view again. With the stamp, the rejoin
      // useEffect compares the file's updated_at to our click time
      // and treats anything older as cancelled.
      writeCancelStamp(candidateId, "adv", new Date().toISOString());
      // Optimistic finalisation: the cancel endpoint returned 200,
      // so the backend has confirmed the kill AND marked the status
      // as "cancelled". We don't need to wait up to 2s for the next
      // polling tick to see it — we KNOW the run is done. Fire the
      // same state changes the polling loop would, so the progress
      // bar disappears in ~200ms instead of up to 2s. The polling
      // loop will run one more tick, see the same cancelled status,
      // and harmlessly no-op.
      setJustCancelled(true);
      onRefresh();
      setRefreshing(false);
      setRefreshStatus(null);
    } catch {
      // Backend unreachable — leave the polling loop to eventually
      // time out via stale-status detection. Clear the badge so the
      // researcher can re-try the cancel.
      setCancelling(false);
    }
  };

  // Safety net: clear `cancelling` whenever refreshing flips false
  // (success / failure / cancellation / stale-timeout all eventually
  // get there). Without this an edge-case where the polling loop
  // never sees cancelled (network blip mid-poll) would leave the
  // button stuck in "Cancelling…" forever.
  useEffect(() => {
    if (!refreshing && cancelling) {
      setCancelling(false);
    }
  }, [refreshing, cancelling]);

  // Small "just cancelled" banner. Shown above the matches list /
  // empty state for a few moments after a cancel so the researcher
  // gets visual confirmation that pressing the button actually did
  // something — without this, a cancelled fresh-candidate run looks
  // identical to "I never clicked anything", which is confusing
  // (CEO flagged this kind of thing as polish-needed). Dismissible
  // via the small × on the right; auto-clears when a new run starts.
  const staleNotice = advStaleNotice ? (
    <div className="mb-4 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
      <span className="font-semibold">Last run was interrupted.</span>{" "}
      The matcher didn&rsquo;t finish (most likely the server restarted
      or a previous refresh was cancelled before reaching this
      candidate). Any matches that were already scored are shown below.
      Click <span className="font-semibold">Re-score</span> when
      you&rsquo;re ready to try again.
    </div>
  ) : null;

  const cancelledBanner = justCancelled ? (
    <div className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
      <p>
        <span className="font-semibold">Cancelled.</span>{" "}
        Re-score whenever you&rsquo;re ready — the cache from the partial
        run is still saved, so a fresh run will pick up where this one
        stopped (no double-charge for roles we already scored).
      </p>
      <button
        type="button"
        onClick={() => setJustCancelled(false)}
        aria-label="Dismiss cancellation notice"
        className="shrink-0 rounded-md p-1 text-amber-700 hover:bg-amber-100"
      >
        ×
      </button>
    </div>
  ) : null;

  // Rich progress panel — shared between the "running" state, the
  // "no-csv + refreshing" state (first-run for a brand-new candidate),
  // and the mount-time rejoin case (researcher navigated away during
  // a run and came back). Without this, those branches fell through
  // to text-only messages or the empty "Score this candidate" state,
  // hiding the live progress.
  const runProgressPanel = (
    <div
      className={`rounded-lg border bg-white p-4 transition-opacity ${
        cancelling ? "border-red-200 opacity-70" : "border-tu-line"
      }`}
      aria-live="polite"
      aria-busy={cancelling || undefined}
    >
      <div className="flex items-center justify-between gap-3 text-xs">
        {/* While cancelling, swap the stage label to a clear "stopping"
            message — researcher sees immediate, unambiguous feedback
            that the cancel click registered. The actual progress label
            (e.g. "Scoring 45 of 139") may keep updating for a few
            seconds via polling lag, but hiding it under "Cancelling…"
            prevents the "the bar's still moving, did I click?" panic. */}
        <span className={`truncate ${cancelling ? "font-medium text-red-700" : "text-tu-slate"}`}>
          {cancelling
            ? "Cancelling — stopping the matcher subprocess…"
            : refreshStatus?.stage_label || "Starting…"}
        </span>
        <span className="shrink-0 font-mono font-medium text-tu-ink">
          {refreshStatus?.progress
            ? `${refreshStatus.progress.current}/${refreshStatus.progress.total}`
            : `${refreshProgress}%`}
        </span>
      </div>
      <div
        className={`mt-2 h-2 w-full overflow-hidden rounded-full ${
          cancelling ? "bg-red-100" : "bg-tu-mist"
        }`}
        role="progressbar"
        aria-valuenow={refreshProgress}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <div
          className={`h-full transition-[width] duration-500 ease-linear ${
            cancelling ? "bg-red-300 animate-pulse" : "bg-tu-yellow"
          }`}
          style={{ width: `${refreshProgress}%` }}
        />
      </div>
      <div className="mt-2 flex items-center justify-between gap-3">
        <p className="text-[11px] italic text-tu-slate">
          {cancelling
            ? "Waiting for the matcher to wind down — typically 2-3 seconds. The progress bar may tick up briefly while we wait for confirmation."
            : "Scoring this candidate against existing source data. Can take a few minutes for a brand-new candidate; subsequent runs use the cache and are near-instant."}
        </p>
        <button
          type="button"
          onClick={handleCancelAdvertised}
          disabled={cancelling}
          title="Stop this run. Any Sonnet calls already in flight will still cost their tokens; future calls in this run are saved."
          className="btn-danger btn-sm shrink-0"
        >
          {cancelling ? (
            <span className="inline-flex items-center gap-1.5">
              <span
                className="inline-block h-2 w-2 animate-pulse rounded-full bg-red-500"
                aria-hidden="true"
              />
              Cancelling…
            </span>
          ) : (
            "Cancel"
          )}
        </button>
      </div>
    </div>
  );

  if (state.kind === "loading") {
    return <p className="text-sm text-tu-slate">Loading recruiter website matches…</p>;
  }
  if (state.kind === "error") {
    return (
      <div className="rounded-lg border border-red-200 bg-red-50 p-4 text-red-800">
        <p className="font-medium">Could not load matches</p>
        <p className="mt-1 text-sm">{state.message}</p>
      </div>
    );
  }
  if (state.kind === "running") {
    // Show the rich progress bar instead of a one-line text message.
    // The bar reflects "scoring role X of Y" from the polled status,
    // updating live as the matcher progresses.
    return runProgressPanel;
  }
  if (state.kind === "no-csv") {
    // First-run trigger — score-only, fast, against whatever
    // source CSVs are already on disk. If no source CSVs exist
    // yet (fresh install), this will produce 0 matches; the
    // researcher needs to hit "Refresh source data" on the
    // candidates list page first.
    //
    // IF a run is already in flight (researcher already clicked
    // "Score this candidate", or navigated away mid-run and came
    // back) — show the live progress bar instead of the empty
    // state so the researcher doesn't think the click did nothing.
    //
    // ALSO show it if the last polled status was in-flight or stale
    // AND started within the last 30 minutes. This catches the race
    // where: (1) user clicks Score, (2) match_advertised takes 1-3
    // min for load+filter, (3) status goes stale because no progress
    // updates fire during that phase, (4) polling stops, refreshing
    // flips false, (5) matches API still returns 404 because nothing
    // persisted yet, (6) empty CTA renders even though scoring is
    // actively running in the background. Researcher sees the
    // misleading state on alt-tab back. 15 May 2026 launch day.
    const recentStatusActive =
      refreshStatus &&
      (isInFlight(refreshStatus.status) ||
        refreshStatus.status === "stale") &&
      refreshStatus.started_at &&
      Date.now() - new Date(refreshStatus.started_at).getTime() <
        30 * 60 * 1000;
    if (refreshing || recentStatusActive) {
      return runProgressPanel;
    }
    const triggerFirstRun = () => {
      setState({
        kind: "running",
        note: "Re-scoring against existing source data…",
      });
      triggerRefresh();
    };
    return (
      <>
        {staleNotice}
        {cancelledBanner}
        <div className="card flex flex-col items-start gap-3 p-6 sm:p-8">
          <p className="eyebrow m-0">Recruiter websites</p>
          <h3 className="m-0 font-display text-xl font-extrabold">No matches yet</h3>
          <p className="m-0 max-w-[60ch] text-sm leading-6 text-tu-slate">
            Score this candidate against the roles already collected from
            recruiter websites. It takes a few minutes. If no roles have been
            collected yet, use <strong className="text-tu-ink">Refresh now</strong> on
            the <a href="/organisations" className="font-semibold text-tu-ink underline underline-offset-2">home page</a> first.
          </p>
          <button onClick={triggerFirstRun} className="btn-primary mt-1">
            Score this candidate
          </button>
        </div>
      </>
    );
  }

  // Task #114 — distinct "matcher ran, found 0 results" empty state
  // for advertised. Mirrors the unadvertised side. Same shape, same
  // copy direction: an empty result is its own outcome, not a
  // bounce-back to "Score this candidate". For advertised this is
  // most likely a niche brief (equestrian, faith-specific) that
  // none of the 7 live sources cover well — task #116 tracks the
  // longer-term source-expansion play.
  if (state.data.matches.length === 0) {
    // Task #122 — Re-run trigger sibling to the Edit-brief link.
    // Same shape as the inline helper on the "no-csv" branch above
    // (triggerFirstRun): set state to running, kick triggerRefresh,
    // let the progress panel take over.
    const triggerEmptyRescore = () => {
      setState({
        kind: "running",
        note: "Re-scoring against existing source data…",
      });
      triggerRefresh();
    };
    return (
      <>
        {staleNotice}
        {cancelledBanner}
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-6 text-amber-900">
          <p className="font-semibold">0 advertised roles matched</p>
          <p className="mt-2 text-sm">
            The recruiter websites pipeline scored every reachable role against
            this brief but none qualified. Common causes: a sparse
            brief, a niche cause we don&rsquo;t cover with our current
            sources, or genuinely no current vacancies that fit.
          </p>
          <p className="mt-2 text-sm">
            Editing the brief with richer cause and geography detail
            often surfaces matches. Re-scoring the same brief will
            produce the same empty list (cache-hit only, no fresh API
            spend), so it&rsquo;s not worth a Re-score click without
            a brief edit first.
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <a
              href={`/candidates/${candidateId}/edit`}
              className="btn-primary"
            >
              Edit brief
            </a>
            <button
              type="button"
              onClick={triggerEmptyRescore}
              className="btn-secondary"
            >
              Re-score
            </button>
          </div>
        </div>
      </>
    );
  }

  const data = state.data;

  // The matches list is only meaningful relative to two timestamps:
  // when the underlying source data was scraped, and when this
  // candidate was last scored against it. Render both prominently
  // so the researcher knows whether they need to re-score, refresh
  // sources, or both.
  //
  // If last_scored is older than source_refreshed, the candidate's
  // matches don't reflect the latest scrape — flag it visually.
  const sourceRefreshed = data.summary.source_refreshed_at;
  const lastScored = data.summary.last_scored_at;
  // Tolerance window for the "sources newer than scoring" check.
  // The global refresh-all wrapper writes `last_successful_completed_at`
  // at the VERY END of the whole pipeline (after all candidates have
  // been scored), so for any candidate scored during that refresh,
  // last_scored < source_refreshed by anywhere from seconds (Robin,
  // the last candidate scored) to many minutes (Fiona, the first).
  // Without a tolerance the warning fires spuriously on every page
  // immediately after a global refresh completes, even though those
  // candidates were just scored. 30 minutes is generous enough to
  // cover any realistic same-refresh-wave gap while still catching
  // a genuinely-stale candidate (where sources were refreshed in a
  // separate later run). Eoin spotted the spurious warning 13 May.
  const SAME_REFRESH_TOLERANCE_MS = 30 * 60 * 1000;
  const scoringStaleVsSources =
    sourceRefreshed && lastScored
      ? new Date(sourceRefreshed).getTime() -
          new Date(lastScored).getTime() >
        SAME_REFRESH_TOLERANCE_MS
      : false;

  return (
    <>
      {cancelledBanner}
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-sm text-tu-slate">
            {data.summary.total} open advertised role
            {data.summary.total === 1 ? "" : "s"} from public job boards and
            exec search firms
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-tu-slate">
            {/* The per-candidate "Re-score" button doesn't actually
                touch sources — it only re-scores this candidate
                against existing source CSVs. Keep the "Sources
                refreshed X ago" line stable so it doesn't lie
                about a scrape that isn't happening. The
                animated-dots state was a copy-paste leftover from
                the global Refresh Sources flow (which DOES scrape)
                — that lived on the candidates LIST page, not the
                candidate detail page. Researcher confusion spotted
                14 May 2026 ("sources refreshing shows loading
                alongside the rescoring but it's actually just the
                rescoring"). */}
            {sourceRefreshed ? (
              <span>
                Sources refreshed{" "}
                <strong className="font-medium text-tu-ink">
                  {formatRelativeTime(sourceRefreshed)}
                </strong>
              </span>
            ) : (
              <span>Sources never refreshed</span>
            )}
            <span aria-hidden="true">·</span>
            {refreshing ? (
              <span>
                <LoadingDots label="Re-scoring" />
              </span>
            ) : lastScored ? (
              <span>
                This candidate scored{" "}
                <strong className="font-medium text-tu-ink">
                  {formatRelativeTime(lastScored)}
                </strong>
              </span>
            ) : (
              <span>This candidate not yet scored</span>
            )}
          </div>
          {/* Only show the staleness callout when no refresh is
              currently in flight. Showing "click Refresh to re-score"
              while the bar is already moving would be confusing —
              the work IS happening, the timestamps will line up
              once it completes. */}
          {scoringStaleVsSources && !refreshing ? (
            <p className="mt-1 text-xs text-amber-700">
              Sources are newer than this candidate&rsquo;s last
              scoring run &mdash; click <strong>Re-score</strong> to
              re-score against the fresher data.
            </p>
          ) : null}
          {refreshError ? (
            <p className="mt-1 text-xs text-red-700">{refreshError}</p>
          ) : null}
        </div>

        {/* In-place refresh button. Lives next to the data-updated
            stamp so the researcher's eye lands on it the moment they
            wonder "is this stale?". Disabled during the run; the
            matches list stays visible underneath. While running, the
            button morphs into a progress bar with a percentage so the
            researcher knows work is actually happening. */}
        {refreshing ? (
          <div
            className={`flex min-w-[280px] flex-col gap-1 ${
              cancelling ? "opacity-70 transition-opacity" : ""
            }`}
            aria-live="polite"
            aria-busy={cancelling || undefined}
          >
            <div className="flex items-center justify-between gap-3 text-xs">
              {/* Stage label flips to a clear "stopping" message the
                  instant Cancel is clicked. Without this the bar's
                  polling-lag tick-ups make the click look ignored. */}
              <span
                className={`truncate ${
                  cancelling ? "font-medium text-red-700" : "text-tu-slate"
                }`}
              >
                {cancelling
                  ? "Cancelling — stopping the matcher…"
                  : refreshStatus?.stage_label || "Starting refresh…"}
              </span>
              <span className="shrink-0 font-mono font-medium text-tu-ink">
                {refreshStatus?.progress
                  ? `${refreshStatus.progress.current}/${refreshStatus.progress.total}`
                  : `${refreshProgress}%`}
              </span>
            </div>
            <div
              className={`h-2 w-full overflow-hidden rounded-full ${
                cancelling ? "bg-red-100" : "bg-tu-mist"
              }`}
              role="progressbar"
              aria-valuenow={refreshProgress}
              aria-valuemin={0}
              aria-valuemax={100}
            >
              <div
                className={`h-full transition-[width] duration-500 ease-linear ${
                  cancelling ? "animate-pulse bg-red-300" : "bg-tu-yellow"
                }`}
                style={{ width: `${refreshProgress}%` }}
              />
            </div>
            {/* Subtitle + Cancel button side-by-side. Subtitle text
                swaps to "waiting for matcher to wind down" while
                cancelling so the researcher sees coherent feedback
                across both label + button + bar. */}
            <div className="flex items-center justify-between gap-3">
              <p className="text-[11px] italic text-tu-slate">
                {cancelling
                  ? "Waiting for the matcher to wind down…"
                  : "Re-scoring this candidate against existing source data"}
              </p>
              <button
                type="button"
                onClick={handleCancelAdvertised}
                disabled={cancelling}
                title="Stop this run. Any Sonnet calls already in flight will still cost their tokens; future calls in this run are saved."
                className="btn-danger btn-sm shrink-0"
              >
                {cancelling ? (
                  <span className="inline-flex items-center gap-1">
                    <span
                      className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-red-500"
                      aria-hidden="true"
                    />
                    Cancelling…
                  </span>
                ) : (
                  "Cancel"
                )}
              </button>
            </div>
          </div>
        ) : (
          <div className="flex flex-col items-end gap-1">
            {/* "Re-score" rather than "Refresh" — this button
                doesn't scrape new sources, it just re-scores this
                candidate against the existing source CSVs. Mostly
                useful after a brief edit (when the cache for this
                candidate has invalidated). For fresh source data
                across the board, researcher reaches for the
                Refresh Sources button on the Candidates list. The
                old "Refresh" label conflated the two buttons. */}
            <button
              type="button"
              onClick={triggerRefresh}
              title="Re-score this candidate against the existing source data. Mostly useful after a brief edit. For fresh source data (and to rescore everyone), use Refresh sources on the Candidates list page."
              className="text-sm font-medium text-tu-slate underline-offset-2 hover:text-tu-ink hover:underline"
            >
              Re-score
            </button>
            {/* Per-run cost banner. Surfaces what the last re-score
                cost so the researcher (and TU finance, eventually)
                can see the spend at a glance — and the cache
                effectiveness, since hits are the cost saver.
                VAT-inclusive to match the header chip and what
                Anthropic will actually invoice TU for. */}
            {lastRunCost ? (
              <p
                className="text-[11px] text-tu-slate"
                title={
                  `${lastRunCost.api_calls} live Sonnet call` +
                  `${lastRunCost.api_calls === 1 ? "" : "s"} + ` +
                  `${lastRunCost.cache_hits} cache hit` +
                  `${lastRunCost.cache_hits === 1 ? "" : "s"} on the ` +
                  `last re-score.\n\n` +
                  `£${(lastRunCost.gbp * 1.20).toFixed(2)} incl. VAT ` +
                  `(£${lastRunCost.gbp.toFixed(2)} ex VAT). Estimate ` +
                  `only — see Anthropic Console for exact billing.`
                }
              >
                Last re-score: £{(lastRunCost.gbp * 1.20).toFixed(2)} ·{" "}
                {lastRunCost.api_calls} call
                {lastRunCost.api_calls === 1 ? "" : "s"}
                {lastRunCost.cache_hits > 0
                  ? `, ${lastRunCost.cache_hits} cached`
                  : ""}
              </p>
            ) : null}
          </div>
        )}
      </div>

      {visible.length === 0 ? (
        <p className="card p-8 text-center text-tu-slate">
          No advertised roles in the latest scrape.
        </p>
      ) : (
        (() => {
          // Weak-match filter — hide score < 6/10 (= "<60%") unless
          // the researcher explicitly asks to see them. See state
          // declaration above for rationale. Applied BEFORE the
          // search filter so the "X hidden" count below reflects
          // the rubric-quality bar, not what fell off the search.
          const passesQualityBar = (m: AdvertisedMatchRow) => {
            const score = parseInt(m.match_score || "0", 10);
            return score >= WEAK_MATCH_THRESHOLD;
          };
          const weakMatchCount = visible.filter(
            (m) => !passesQualityBar(m),
          ).length;
          const qualityFiltered = showWeakMatches
            ? visible
            : visible.filter(passesQualityBar);

          // Search filter — case-insensitive substring across role
          // title, charity name, and location. Researcher pastes
          // something they found manually ("Bumblebee", "Maggie's",
          // "Cyber Trust") and immediately sees whether our matcher
          // caught it.
          const q = searchQuery.trim().toLowerCase();
          const searchFiltered = q
            ? qualityFiltered.filter((m) =>
                [m.role_title, m.charity_name, m.location]
                  .some((f) => (f || "").toLowerCase().includes(q)),
              )
            : qualityFiltered;

          // Closing-soon filter (task #168). Pre-compute days-until
          // for every row once — used both by the filter below and
          // by the per-card amber pill so we don't re-parse the same
          // free-text date string twice. null = no date / unparseable
          // / clearly-not-a-date (e.g. "CLOSED FOR APPLICATIONS") and
          // those rows pass through the filter unchanged (the existing
          // expired/no-date handling already covers them).
          // WeakMap keyed by the row object reference. The filter and
          // render passes both walk the same array of row objects (no
          // copy is made — Array.slice / Array.filter return new arrays
          // but preserve element identity), so this is a robust lookup
          // even when role_url is missing and the natural string key
          // would collide.
          const daysByRow = new WeakMap<AdvertisedMatchRow, number | null>();
          searchFiltered.forEach((m) => {
            daysByRow.set(m, computeDaysUntilClosing(m.closing_date));
          });
          const isClosingSoon = (m: AdvertisedMatchRow) => {
            const d = daysByRow.get(m);
            return d !== null && d !== undefined && d >= 0 && d < CLOSING_SOON_DAYS;
          };
          const closingSoonCount = searchFiltered.filter(isClosingSoon).length;
          const filtered = showClosingSoon
            ? searchFiltered
            : searchFiltered.filter((m) => !isClosingSoon(m));

          const totalPages = Math.max(
            1,
            Math.ceil(filtered.length / PAGE_SIZE),
          );
          const safePage = Math.min(Math.max(1, currentPage), totalPages);
          const start = (safePage - 1) * PAGE_SIZE;
          const paged = filtered.slice(start, start + PAGE_SIZE);

          return (
            <div className="flex flex-col gap-3">
              <MatchSearchBar
                query={searchQuery}
                onChange={(s) => {
                  setSearchQuery(s);
                  setCurrentPage(1);  // any new search resets to page 1
                }}
                placeholder="Search by role title, charity name, or location…"
                resultCount={filtered.length}
                totalCount={qualityFiltered.length}
              />
              {/* Quality-bar toggle. Surfaces the hidden count so the
                  researcher knows the long tail still exists; clicks
                  to expand for spot-checks. */}
              {weakMatchCount > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    setShowWeakMatches((v) => !v);
                    setCurrentPage(1);
                  }}
                  className="self-start text-sm text-tu-slate hover:text-tu-ink underline-offset-2 hover:underline"
                >
                  {showWeakMatches
                    ? `Hide ${weakMatchCount} weak match${weakMatchCount === 1 ? "" : "es"} (<60%)`
                    : `Show all matches (${weakMatchCount} weak match${weakMatchCount === 1 ? "" : "es"} hidden, <60%)`}
                </button>
              )}
              {/* Closing-soon notice (task #168). Hidden when count == 0
                  to avoid visual noise on quiet-week views. The button
                  flips the local toggle and resets pagination so the
                  newly-revealed rows are visible immediately. */}
              {closingSoonCount > 0 && (
                <div className="flex items-center justify-between gap-3 rounded-md border border-tu-line bg-tu-mist/60 px-3 py-2 text-sm text-tu-slate">
                  <span>
                    {closingSoonCount} role{closingSoonCount === 1 ? "" : "s"} closing within 7 days {showClosingSoon ? "shown" : "hidden"}
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      setShowClosingSoon((v) => !v);
                      setCurrentPage(1);
                    }}
                    className="font-medium text-tu-ink underline-offset-2 hover:underline"
                  >
                    {showClosingSoon ? "Hide" : "Show"}
                  </button>
                </div>
              )}
              {paged.map((m, i) => {
                const advertisedKey =
                  m.role_url ||
                  `${m.source || "unknown"}::${m.role_title || ""}::${m.charity_name || ""}`;
                const fb = feedback.get(`advertised::${advertisedKey}`);
                // Look up the pre-computed days-until value from the
                // closing-soon WeakMap populated above. Identity-keyed,
                // so it works even when role_url is missing.
                const days = daysByRow.get(m) ?? null;
                return (
                  <AdvertisedMatchCard
                    key={m.role_url || `${m.role_title}-${m.charity_name}-${i}`}
                    match={m}
                    feedback={
                      fb
                        ? { rating: fb.rating, comment: fb.comment }
                        : { rating: null, comment: null }
                    }
                    onFeedbackChange={onFeedbackChange}
                    daysUntilClosing={days}
                  />
                );
              })}
              <Pagination
                current={safePage}
                totalPages={totalPages}
                onChange={setCurrentPage}
              />
            </div>
          );
        })()
      )}
    </>
  );
}

// ---- Live progress view for the unadvertised matcher run ----
//
// Polls the status endpoint every 15 seconds while the matcher
// subprocess is in flight, renders a progress bar + current charity,
// and auto-flips the parent state when the run completes or fails.
// The poll interval is deliberately conservative — the matcher
// updates its own status file every 5 charities, so a 15s poll
// catches each new bucket without hammering the API.

interface UnadvertisedRunningViewProps {
  candidateId: string;
  initialNote: string;
  // Whatever's already been written to the matches CSV when this
  // component mounts (e.g. the matcher's been running 20 minutes
  // and the researcher just refreshed). Renders below the progress
  // bar so the live feel survives a refresh.
  partialData?: MatchesResponse;
  // Called on a clean terminal state (completed or cancelled).
  // The optional `cancelled` flag lets the parent show a "just
  // cancelled" affordance, distinct from "your run finished".
  onComplete: (cancelled?: boolean) => void;
  onFailed: (message: string) => void;
}

const STATUS_LABELS: Record<UnadvertisedRunStatus["status"], string> = {
  queued: "Queued",
  filtering: "Filtering UK charity registers",
  scanning: "Scanning charity websites",
  completed: "Completed",
  failed: "Failed",
  stale: "No progress for 30+ minutes — assuming the matcher died",
  cancelled: "Cancelled",
};

function UnadvertisedRunningView({
  candidateId,
  initialNote,
  partialData,
  onComplete,
  onFailed,
}: UnadvertisedRunningViewProps) {
  const [status, setStatus] = useState<UnadvertisedRunStatus | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  // Local copy of the partial matches so we can refresh it on each
  // poll cycle without bouncing the parent state. Seeded from the
  // partialData prop (whatever was on disk when the page mounted).
  const [liveData, setLiveData] = useState<MatchesResponse | null>(
    partialData ?? null,
  );

  // Cancel handler. Backend kills the wrapper subprocess tree
  // (filter_charities / match_charities + any grandchildren) and
  // marks the status "cancelled" — which the polling loop above
  // sees and treats as a clean completion. Researchers use this
  // to verify button wiring works without paying for a 25-min
  // Sonnet scan.
  //
  // Same UX gotcha as the advertised side: the API call returns
  // in ~100ms but the polling loop is on a 15-second interval
  // here (longer because the unadvertised run is naturally
  // slower). Without explicit handling the button would pop from
  // "Cancelling…" back to "Cancel run" while the bar keeps
  // animating, making the click look like it did nothing.
  //
  // Fix: keep `cancelling` true; the running view component
  // unmounts when the polling sees cancelled status (onComplete
  // fires), naturally clearing the cancelling state with it.
  // No explicit clear needed since the whole component goes away.
  const handleCancel = async () => {
    setCancelling(true);
    try {
      await cancelMatchRun(candidateId, "unadvertised");
      // Optimistic finalisation: the cancel endpoint returned 200,
      // so the backend has confirmed the kill AND marked the status
      // as "cancelled". Don't wait up to 15s for the next poll tick
      // to catch it — fire onComplete(true) directly so the parent
      // unmounts this running view immediately. The polling loop
      // will get one more tick before its setInterval is cleared
      // by the unmount; that tick may see the cancelled status and
      // call onComplete again, which is harmless (parent already
      // transitioned out of running state).
      onComplete(true);
    } catch {
      // Backend unreachable — leave the polling loop to eventually
      // time out. Clear the badge so the researcher can re-try the
      // cancel.
      setCancelling(false);
    }
  };

  useEffect(() => {
    let cancelled = false;

    async function poll() {
      try {
        const data = await getUnadvertisedRunStatus(candidateId);
        if (cancelled) return;
        setStatus(data);
        setPollError(null);

        if (data.status === "completed") {
          // Brief pause so the researcher actually sees the 100% bar
          // tick over before we swap views.
          setTimeout(() => {
            if (!cancelled) onComplete();
          }, 800);
        } else if (data.status === "cancelled") {
          // Researcher pressed Cancel. Treat as a clean completion,
          // but flag it to the parent so the matches view can show
          // a small "Cancelled" banner instead of letting the empty
          // state look like nothing happened.
          if (!cancelled) onComplete(true);
        } else if (data.status === "failed" || data.status === "stale") {
          const reason =
            data.error ||
            (data.status === "stale"
              ? "Matcher process appears to have died (no status updates for 30+ minutes)."
              : "Matcher run failed without a recorded reason.");
          if (!cancelled) onFailed(reason);
        }
      } catch (err) {
        if (cancelled) return;
        // 404 here just means the matcher hasn't written its first
        // status entry yet — common in the first ~1-2 seconds after
        // clicking Run. Don't escalate; the next poll will catch it.
        if (err instanceof ApiError && err.status === 404) {
          return;
        }
        setPollError(
          err instanceof Error ? err.message : "Could not poll status.",
        );
      }
    }

    // Live partial matches. Each poll cycle re-reads the matches CSV
    // so any new evidence-bearing rows the matcher's just written
    // appear under the progress bar. 404 is the normal pre-first-row
    // state — silently ignored.
    async function pollMatches() {
      try {
        const data = await getCandidateMatches(candidateId, {
          hasEvidence: true,
        });
        if (!cancelled) setLiveData(data);
      } catch (err) {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 404) return;
        // Don't escalate — partial-match polling is best-effort.
      }
    }

    // Initial fetch immediately, then every 15 seconds.
    poll();
    pollMatches();
    const statusHandle = setInterval(poll, 15_000);
    const matchesHandle = setInterval(pollMatches, 15_000);
    return () => {
      cancelled = true;
      clearInterval(statusHandle);
      clearInterval(matchesHandle);
    };
  }, [candidateId, onComplete, onFailed]);

  const progress = status?.progress;
  const percent = progress
    ? Math.min(100, Math.round((progress.current / progress.total) * 100))
    : null;
  const stageLabel =
    status?.stage_label ?? STATUS_LABELS[status?.status ?? "queued"];

  return (
    <>
    <div
      className={`rounded-lg border p-6 transition-opacity ${
        cancelling
          ? "border-red-200 bg-red-50 text-red-900 opacity-90"
          : "border-blue-200 bg-blue-50 text-blue-900"
      }`}
      aria-busy={cancelling || undefined}
    >
      <p className="font-semibold">
        {cancelling ? "Cancelling charity websites matcher…" : "Charity websites matcher running"}
      </p>
      <p className="mt-1 text-sm">
        {cancelling
          ? "Waiting for the matcher subprocess to wind down. The progress numbers below may tick briefly while we wait — confirmation usually arrives within a few seconds."
          : "Safe to close this tab — the matcher runs on the server. Come back any time and refresh; this page picks up where it left off."}
      </p>

      {/* Stage + progress */}
      <div className="mt-4">
        <div className="flex items-baseline justify-between text-sm">
          <span className="font-medium">
            {cancelling ? "Cancelling…" : stageLabel}
          </span>
          {progress ? (
            <span className={cancelling ? "text-red-700" : "text-blue-700"}>
              {progress.current.toLocaleString()} /{" "}
              {progress.total.toLocaleString()}
              {percent !== null ? ` (${percent}%)` : ""}
            </span>
          ) : (
            <span className={cancelling ? "text-red-700" : "text-blue-700"}>
              {cancelling ? "stopping…" : "starting…"}
            </span>
          )}
        </div>

        <div
          className={`mt-2 h-3 overflow-hidden rounded-full ${
            cancelling ? "bg-red-100" : "bg-blue-100"
          }`}
        >
          <div
            className={`h-full transition-all duration-500 ${
              cancelling ? "bg-red-300 animate-pulse" : "bg-blue-500"
            }`}
            style={{ width: `${percent ?? 5}%` }}
          />
        </div>
      </div>

      {status?.current_charity ? (
        <p className="mt-3 text-xs text-blue-800">
          Currently scanning:{" "}
          <span className="font-medium">{status.current_charity}</span>
        </p>
      ) : null}

      {status?.updated_at ? (
        <p className="mt-2 text-xs text-blue-700">
          Last update: {formatTimestamp(status.updated_at)}
        </p>
      ) : null}

      {pollError ? (
        <p className="mt-3 text-xs text-amber-800">
          (Status poll temporarily failed: {pollError}. Retrying.)
        </p>
      ) : null}

      {!status ? (
        <p className="mt-3 text-xs text-blue-700">{initialNote}</p>
      ) : null}

      {/* Cancel button — same shape as the advertised side. Lets a
          researcher stop a runaway / accidentally-kicked run, and
          (more practically) lets us smoke-test button wiring without
          paying for a 25-min Sonnet scan. Hidden when the status is
          already terminal (completed / cancelled / failed) — that
          branch doesn't reach this view anyway, but defence in
          depth. */}
      {status?.status !== "completed" && status?.status !== "cancelled" ? (
        <div className="mt-4 flex justify-end">
          <button
            type="button"
            onClick={handleCancel}
            disabled={cancelling}
            title="Stop this run. Any Sonnet calls already in flight will still cost their tokens; future calls in this run are saved."
            className="btn-danger btn-sm"
          >
            {cancelling ? (
              <span className="inline-flex items-center gap-1.5">
                <span
                  className="inline-block h-2 w-2 animate-pulse rounded-full bg-red-500"
                  aria-hidden="true"
                />
                Cancelling…
              </span>
            ) : (
              "Cancel run"
            )}
          </button>
        </div>
      ) : null}
    </div>

    {/* Live partial-results list: as the matcher writes evidence-
        bearing rows, they show up here ranked by score. The full
        ranked-and-filtered view replaces this when the run finishes
        cleanly. */}
    {liveData && liveData.summary.evidence > 0 ? (
      <div className="mt-6">
        <p className="mb-3 text-sm text-tu-slate">
          <span className="font-medium text-tu-ink">
            {liveData.summary.evidence} match
            {liveData.summary.evidence === 1 ? "" : "es"} found so far
          </span>{" "}
          (out of {liveData.summary.total.toLocaleString()} charities scanned;
          live preview, ranked once the run completes)
        </p>
        <div className="flex flex-col gap-3">
          {[...liveData.matches]
            .sort((a, b) => {
              const sa = parseInt(a.match_score || "0", 10);
              const sb = parseInt(b.match_score || "0", 10);
              return sb - sa;
            })
            .slice(0, 25)
            .map((m, i) => (
              <MatchCard
                key={`${m.registered_charity_number || m.charity_name || ""}-${i}`}
                match={m}
              />
            ))}
        </div>
      </div>
    ) : null}
    </>
  );
}


// ----------------------------------------------------------------------
// Candidate-level actions: Edit / Archive / Restore / Delete
// ----------------------------------------------------------------------

// Wraps the Edit / Archive / Restore / Delete buttons that live in
// the page header. The buttons swap based on `archivedAt`:
//
//   active   → [Edit] [Archive]
//   archived → [Edit] [Restore] [Delete]
//
// All destructive actions go through a small inline confirmation
// modal (no library) — Archive is reversible so the modal is light;
// Delete shows a stronger warning + cascade summary because it isn't.
//
// Delete is admin-only on the backend (returns 403 to non-admins);
// the frontend doesn't try to predict admin status from the email,
// instead surfacing the 403 inline so non-admin researchers get a
// clear "you don't have permission" message rather than a silent
// no-op.
function CandidateActions({
  candidateId,
  candidateName,
  archivedAt,
  onArchiveStateChanged,
  router,
}: {
  candidateId: string;
  candidateName: string;
  archivedAt: string | null;
  onArchiveStateChanged: (newArchivedAt: string | null) => void;
  router: ReturnType<typeof useRouter>;
}) {
  const [pending, setPending] = useState<
    null | "archive" | "unarchive" | "delete"
  >(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [confirmingArchive, setConfirmingArchive] = useState(false);

  async function handleArchive() {
    setError(null);
    setPending("archive");
    try {
      const res = await archiveCandidate(candidateId);
      onArchiveStateChanged(res.archived_at);
      setConfirmingArchive(false);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Could not archive candidate.",
      );
    } finally {
      setPending(null);
    }
  }

  async function handleUnarchive() {
    setError(null);
    setPending("unarchive");
    try {
      const res = await unarchiveCandidate(candidateId);
      onArchiveStateChanged(res.archived_at);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Could not restore candidate.",
      );
    } finally {
      setPending(null);
    }
  }

  async function handleDelete() {
    setError(null);
    setPending("delete");
    try {
      // Backend defensively requires archive-first before delete
      // (deliberate two-step on the API). When the candidate is
      // still Active, archive transparently first so the researcher's
      // single Delete click actually works. The confirmation modal
      // they just clicked through is the equivalent safeguard.
      if (archivedAt === null) {
        await archiveCandidate(candidateId);
      }
      await deleteCandidate(candidateId);
      // After delete the candidate detail page no longer exists —
      // bounce back to the candidates list.
      router.replace("/candidates");
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) {
        setError(
          "You don't have permission to delete candidates. " +
            "Ask the admin to do it for you.",
        );
      } else {
        setError(
          err instanceof Error ? err.message : "Could not delete candidate.",
        );
      }
      setConfirmingDelete(false);
    } finally {
      setPending(null);
    }
  }

  const isArchived = archivedAt !== null;

  return (
    <div className="flex flex-col items-end gap-2">
      <div className="flex flex-wrap items-center gap-2">
        {/* Edit — visible in both states. Edit form lives at
            /candidates/{id}/edit and reuses the New Candidate form
            in pre-populated mode (frontend chunk B). */}
        <Link
          href={`/candidates/${encodeURIComponent(candidateId)}/edit`}
          className="btn-secondary btn-sm"
        >
          Edit
        </Link>

        {!isArchived ? (
          <button
            type="button"
            onClick={() => setConfirmingArchive(true)}
            disabled={pending !== null}
            className="btn-secondary btn-sm"
          >
            Archive
          </button>
        ) : (
          <button
            type="button"
            onClick={handleUnarchive}
            disabled={pending !== null}
            className="btn-secondary btn-sm"
          >
            {pending === "unarchive" ? "Restoring…" : "Restore"}
          </button>
        )}

        {/* Delete is shown in BOTH states. Active rows archive-then-
            delete transparently in handleDelete; archived rows hit
            the backend delete directly. */}
        <button
          type="button"
          onClick={() => setConfirmingDelete(true)}
          disabled={pending !== null}
          className="btn-danger btn-sm"
        >
          Delete
        </button>
      </div>

      {error ? (
        <p className="max-w-md text-right text-sm text-red-700">{error}</p>
      ) : null}

      {confirmingArchive ? (
        <ConfirmModal
          title={`Archive ${candidateName}?`}
          body={
            <>
              <p>
                {candidateName} will be hidden from the active candidates
                list. Their matches and feedback are kept; you can restore
                them at any time from the Archived tab.
              </p>
            </>
          }
          confirmLabel={pending === "archive" ? "Archiving…" : "Archive"}
          confirmDisabled={pending !== null}
          onConfirm={handleArchive}
          onCancel={() => setConfirmingArchive(false)}
          tone="neutral"
        />
      ) : null}

      {confirmingDelete ? (
        <ConfirmModal
          title={`Permanently delete ${candidateName}?`}
          body={
            <>
              <p>
                This permanently removes {candidateName}, all their match
                history, all researcher feedback on their matches, all
                their matcher run records, and the on-disk CSVs.
              </p>
              <p className="mt-2 font-medium">This cannot be undone.</p>
              <p className="mt-2 text-tu-slate">
                Restricted to admins. If you&apos;re not an admin
                you&apos;ll see a permission error and nothing will be
                deleted.
              </p>
            </>
          }
          confirmLabel={pending === "delete" ? "Deleting…" : "Delete forever"}
          confirmDisabled={pending !== null}
          onConfirm={handleDelete}
          onCancel={() => setConfirmingDelete(false)}
          tone="danger"
        />
      ) : null}
    </div>
  );
}


// Tiny confirmation modal — no library, just a fixed-position overlay
// over the page. Two tones: neutral (Archive) and danger (Delete) —
// the destructive variant gets red on the confirm button so the
// gravity is unambiguous.
function ConfirmModal({
  title,
  body,
  confirmLabel,
  confirmDisabled,
  onConfirm,
  onCancel,
  tone,
}: {
  title: string;
  body: React.ReactNode;
  confirmLabel: string;
  confirmDisabled?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  tone: "neutral" | "danger";
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="w-full max-w-md rounded-lg bg-white p-6 shadow-xl">
        <h2 className="mb-3 text-lg font-semibold text-tu-ink">{title}</h2>
        <div className="mb-5 text-sm text-tu-ink">{body}</div>
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            disabled={confirmDisabled}
            className="btn-secondary"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={confirmDisabled}
            className={
              tone === "danger"
                ? "rounded-md bg-red-600 px-4 py-2 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-60"
                : "rounded-md bg-tu-ink px-4 py-2 text-sm font-semibold text-white shadow-sm transition-colors hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
            }
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}


// Four headline numbers above the matches (3 Nov 2026 redesign).
function CandidateSummaryStrip({
  stats,
}: {
  stats: { strong: number; recruiter: number | null; charity: number | null; best: number };
}) {
  const shortlist = useShortlist();
  const tiles: { value: string; label: string; accent?: boolean }[] = [
    { value: stats.best ? `${stats.best * 10}%` : "–", label: "Best match", accent: stats.best >= 8 },
    { value: String(stats.strong), label: "Strong matches (80%+)" },
    { value: stats.recruiter === null ? "–" : String(stats.recruiter), label: "Recruiter roles 60%+" },
    { value: stats.charity === null ? "–" : String(stats.charity), label: "Charity websites 60%+" },
    { value: String(shortlist?.items.length ?? 0), label: "Shortlisted" },
  ];
  return (
    <dl className="m-0 mb-8 grid animate-fade-up grid-cols-2 gap-px overflow-hidden rounded-2xl border border-tu-line bg-tu-line sm:grid-cols-5">
      {tiles.map((t) => (
        <div key={t.label} className="flex flex-col gap-1 bg-white px-5 py-4 last:col-span-2 sm:last:col-span-1">
          <dd className="m-0 flex items-center gap-2 font-display text-[28px] font-extrabold leading-[32px] tabular-nums tracking-[-0.02em] text-tu-ink">
            {t.accent ? <span className="h-2.5 w-2.5 rounded-full bg-tu-yellow" aria-hidden="true" /> : null}
            {t.value}
          </dd>
          <dt className="text-[12px] font-medium uppercase tracking-[0.06em] text-tu-subtle">{t.label}</dt>
        </div>
      ))}
    </dl>
  );
}
