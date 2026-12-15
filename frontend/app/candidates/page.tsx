// Candidates list — the home of the app once the researcher's signed
// in. Pulls from `/api/candidates` so adding Jane Doe is a database row,
// not a code change.
//
// M1.1.5: Active / Archived tab toggle. Default view is Active (the
// historical M1.0/M1.1 behaviour). The Archived tab swaps to the
// `?status=archived` filter and renders the archived rows alongside
// a small "Restore"-style banner so the next click takes the
// researcher into the candidate detail page where the actual
// Restore / Delete buttons live.

"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import type React from "react";
import { useEffect, useState } from "react";

import Header from "@/components/Header";
import {
  ApiError,
  archiveCandidate,
  cancelAdvertisedRefreshAll,
  deleteCandidate,
  getAdvertisedGlobalRunStatus,
  getAdvertisedSourcesFreshness,
  getCandidates,
  getCurrentUser,
  triggerAdvertisedRefreshAll,
  unarchiveCandidate,
} from "@/lib/api";
import type {
  AdvertisedGlobalRunStatus,
  SourcesFreshness,
} from "@/lib/api";
import { LoadingDots } from "@/lib/loadingDots";
import type { CandidateListItem } from "@/lib/types";

type Tab = "active" | "archived";

// Trim a long headline down to something that fits in a card row.
// The full headline lives on the candidate's matches page — researchers
// who want the whole thing get it there.
function truncate(text: string, max = 140): string {
  if (text.length <= max) return text;
  return text.slice(0, max).trimEnd() + "…";
}

function formatArchivedDate(iso: string): string {
  // Defensively handle malformed timestamps so a single bad row
  // doesn't crash the list. Falls back to the raw string.
  try {
    return new Date(iso).toLocaleDateString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  } catch {
    return iso;
  }
}

// Friendly relative time — "2 hours ago", "3 days ago" — for the
// source-freshness indicator. Falls back to a date for anything
// >7 days old since "47 days ago" loses precision quickly.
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

// In-flight statuses for the cross-page advertised-refresh banner.
const IN_FLIGHT_GLOBAL_STATUSES = new Set([
  "queued",
  "refreshing",
  "matching",
]);

export default function CandidatesPage() {
  const router = useRouter();

  const [email, setEmail] = useState<string | null>(null);
  const [isAdmin, setIsAdmin] = useState<boolean>(false);
  const [tab, setTab] = useState<Tab>("active");
  const [candidates, setCandidates] = useState<CandidateListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  // When an advertised refresh is running anywhere in the system,
  // show a slim banner at the top of the list. Researcher might have
  // triggered it from another candidate's detail page and navigated
  // back here — without the banner they'd have no idea work is
  // ongoing.
  const [globalRefreshStatus, setGlobalRefreshStatus] = useState<
    AdvertisedGlobalRunStatus | null
  >(null);
  // Source-CSV freshness so the researcher knows whether they need
  // to hit Refresh source data. Displayed as a relative timestamp
  // alongside the button.
  const [sourcesFreshness, setSourcesFreshness] =
    useState<SourcesFreshness | null>(null);
  const [refreshAllError, setRefreshAllError] = useState<string | null>(null);
  const [triggeringRefreshAll, setTriggeringRefreshAll] = useState(false);
  // Cancelling state for the global refresh — stays true from click
  // until the polling loop sees the cancelled status, so the banner
  // visibly shows "stopping…" feedback rather than popping back to
  // "running" for 5s of polling lag. See the per-candidate version
  // in candidates/[candidateId]/page.tsx for the same pattern.
  const [cancellingRefreshAll, setCancellingRefreshAll] = useState(false);

  // Task #117 â Archive / Restore / Delete quick actions on each row.
  // `rowActionInFlight` holds the candidate id whose action is mid-API
  // so we can disable both buttons while it's in flight; `pendingDelete`
  // holds the candidate to confirm deleting (null = no modal).
  const [rowActionInFlight, setRowActionInFlight] = useState<string | null>(
    null,
  );
  const [pendingDelete, setPendingDelete] = useState<CandidateListItem | null>(
    null,
  );
  const [rowActionError, setRowActionError] = useState<string | null>(null);

  async function handleArchive(id: string) {
    setRowActionError(null);
    setRowActionInFlight(id);
    const previous = candidates;
    setCandidates((prev) => prev?.filter((c) => c.id !== id) ?? null);
    try {
      await archiveCandidate(id);
    } catch (err) {
      setCandidates(previous);
      setRowActionError(
        err instanceof Error
          ? `Couldn’t archive: ${err.message}`
          : "Couldn’t archive that candidate.",
      );
    } finally {
      setRowActionInFlight(null);
    }
  }

  async function handleUnarchive(id: string) {
    setRowActionError(null);
    setRowActionInFlight(id);
    const previous = candidates;
    setCandidates((prev) => prev?.filter((c) => c.id !== id) ?? null);
    try {
      await unarchiveCandidate(id);
    } catch (err) {
      setCandidates(previous);
      setRowActionError(
        err instanceof Error
          ? `Couldn’t restore: ${err.message}`
          : "Couldn’t restore that candidate.",
      );
    } finally {
      setRowActionInFlight(null);
    }
  }

  async function handleDeleteConfirmed(candidate: CandidateListItem) {
    // Backend defensively requires archive-first before delete
    // (deliberate two-step on the API for safety). The frontend’s
    // confirmation modal is the equivalent safeguard, so we do the
    // archive transparently here when the candidate is still
    // active. Result: one click, two API calls, candidate is gone.
    setRowActionError(null);
    setRowActionInFlight(candidate.id);
    const previous = candidates;
    setCandidates((prev) => prev?.filter((c) => c.id !== candidate.id) ?? null);
    try {
      if (candidate.archived_at == null) {
        await archiveCandidate(candidate.id);
      }
      await deleteCandidate(candidate.id);
      setPendingDelete(null);
    } catch (err) {
      setCandidates(previous);
      const msg =
        err instanceof ApiError && err.status === 403
          ? "You don’t have permission to delete candidates."
          : err instanceof Error
            ? `Couldn’t delete: ${err.message}`
            : "Couldn’t delete that candidate.";
      setRowActionError(msg);
      setPendingDelete(null);
    } finally {
      setRowActionInFlight(null);
    }
  }


  // Initial load — current user + active list together.
  useEffect(() => {
    Promise.all([getCurrentUser(), getCandidates({ status: "active" })])
      .then(([user, list]) => {
        setEmail(user.email);
        setIsAdmin(Boolean(user.is_admin));
        setCandidates(list.candidates);
      })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        setError(
          err instanceof Error ? err.message : "Could not load candidates.",
        );
      });
  }, [router]);

  // Poll the global advertised run status every 5s while on the
  // list page. Cheap (a single small JSON read on the server),
  // gives the researcher confidence that work is ongoing even
  // when they've navigated away from the candidate that triggered
  // the run.
  useEffect(() => {
    let cancelled = false;
    const POLL_INTERVAL_MS = 5000;

    async function tick() {
      try {
        const [s, f] = await Promise.all([
          getAdvertisedGlobalRunStatus(),
          getAdvertisedSourcesFreshness(),
        ]);
        if (cancelled) return;
        setGlobalRefreshStatus(s);
        setSourcesFreshness(f);
      } catch {
        // Non-blocking — leave the previous state in place.
      }
    }

    tick();
    const handle = setInterval(tick, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(handle);
    };
  }, []);

  async function handleRefreshAll() {
    setRefreshAllError(null);
    setTriggeringRefreshAll(true);
    setCancellingRefreshAll(false); // starting fresh
    try {
      await triggerAdvertisedRefreshAll();
      // Tick the poll immediately so the banner appears within
      // ~100ms of the click. Without this, the button flips back
      // to its idle state as soon as the POST returns and stays
      // there until the next scheduled 5s poll — looks broken to
      // anyone who's been clicking. The synchronous status write
      // on the backend's trigger endpoint guarantees the global
      // file already says "queued" by this point.
      const s = await getAdvertisedGlobalRunStatus();
      setGlobalRefreshStatus(s);
    } catch (err) {
      setRefreshAllError(
        err instanceof Error
          ? err.message
          : "Could not trigger refresh.",
      );
    } finally {
      setTriggeringRefreshAll(false);
    }
  }

  // Cancel handler — the BIG one. Without this, an accidental
  // refresh-all spends £15-40 across every candidate before stopping,
  // and the only escape is `taskkill /F /IM python.exe` from
  // PowerShell. Researchers will absolutely click Refresh by mistake
  // sometimes; they need a real Cancel button.
  //
  // Optimistic finalisation: after the API confirms the kill, hide
  // the banner immediately by clearing globalRefreshStatus — don't
  // wait up to 5s for the next poll to catch it. The polling loop's
  // next tick will see status="cancelled" and harmlessly no-op.
  async function handleCancelRefreshAll() {
    setCancellingRefreshAll(true);
    try {
      await cancelAdvertisedRefreshAll();
      // Backend confirmed the kill — finalise the UI now.
      setGlobalRefreshStatus(null);
    } catch {
      // Network blip — clear the cancelling badge so the user can
      // re-try. The banner stays up; next poll tick may catch the
      // cancelled status if the backend got far enough.
      setCancellingRefreshAll(false);
    }
  }

  // Whether the banner should render right now.
  const refreshBannerVisible =
    globalRefreshStatus?.status != null &&
    IN_FLIGHT_GLOBAL_STATUSES.has(globalRefreshStatus.status);

  const refreshBannerProgressPct = (() => {
    const p = globalRefreshStatus?.progress;
    if (!p || !p.total) return null;
    return Math.max(5, Math.min(100, Math.round((p.current / p.total) * 100)));
  })();

  // Tab change → refetch with the new filter. We keep the previous
  // candidates rendered while loading to avoid an empty flash; the
  // setCandidates(null) reset on tab switch is intentional so the
  // user sees an explicit loading state when crossing tabs.
  function selectTab(next: Tab) {
    if (next === tab) return;
    setTab(next);
    setCandidates(null);
    setError(null);
    getCandidates({ status: next })
      .then((list) => setCandidates(list.candidates))
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        setError(
          err instanceof Error ? err.message : "Could not load candidates.",
        );
      });
  }

  if (email === null && error === null) {
    return (
      <main className="flex min-h-screen items-center justify-center">
        <p className="text-tu-slate">Loading…</p>
      </main>
    );
  }

  return (
    <>
      <Header email={email || undefined} isAdmin={isAdmin} />
      <main className="mx-auto max-w-6xl px-4 py-8 sm:px-6 lg:px-8">
        {refreshBannerVisible ? (
          <div
            className={`mb-4 rounded-lg border px-4 py-3 text-sm transition-opacity ${
              cancellingRefreshAll
                ? "border-red-200 bg-red-50 text-red-900 opacity-90"
                : "border-tu-line bg-tu-mist text-tu-ink"
            }`}
            aria-live="polite"
            aria-busy={cancellingRefreshAll || undefined}
          >
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="min-w-0">
                <p className="font-medium">
                  {cancellingRefreshAll
                    ? "Cancelling refresh…"
                    : "Recruiter websites refresh in progress"}
                </p>
                <p
                  className={`mt-0.5 truncate text-xs ${
                    cancellingRefreshAll ? "text-red-700" : "text-tu-slate"
                  }`}
                >
                  {cancellingRefreshAll
                    ? "Stopping the matcher subprocess. The progress numbers may tick briefly while we wait for confirmation."
                    : globalRefreshStatus?.stage_label ||
                      "Refreshing every source for every candidate"}
                </p>
              </div>
              <div className="flex items-center gap-3">
                {globalRefreshStatus?.progress ? (
                  <span
                    className={`shrink-0 font-mono text-xs ${
                      cancellingRefreshAll ? "text-red-700" : "text-tu-slate"
                    }`}
                  >
                    {globalRefreshStatus.progress.current}/
                    {globalRefreshStatus.progress.total}
                  </span>
                ) : null}
                {/* Cancel button. The big one — without this, an
                    accidental refresh-all burns £15-40 of Sonnet
                    spend across every candidate before stopping,
                    and the only escape is taskkill from PowerShell. */}
                <button
                  type="button"
                  onClick={handleCancelRefreshAll}
                  disabled={cancellingRefreshAll}
                  title="Stop the global refresh. Any Sonnet calls already in flight will still cost their tokens; everything not yet started is saved."
                  className="btn-danger btn-sm shrink-0"
                >
                  {cancellingRefreshAll ? (
                    <span className="inline-flex items-center gap-1.5">
                      <span
                        className="inline-block h-2 w-2 animate-pulse rounded-full bg-red-500"
                        aria-hidden="true"
                      />
                      Cancelling…
                    </span>
                  ) : (
                    "Cancel refresh"
                  )}
                </button>
              </div>
            </div>
            {refreshBannerProgressPct !== null ? (
              <div
                className={`mt-2 h-1.5 w-full overflow-hidden rounded-full ${
                  cancellingRefreshAll ? "bg-red-100" : "bg-white"
                }`}
                role="progressbar"
                aria-valuenow={refreshBannerProgressPct}
                aria-valuemin={0}
                aria-valuemax={100}
              >
                <div
                  className={`h-full transition-[width] duration-500 ease-linear ${
                    cancellingRefreshAll
                      ? "animate-pulse bg-red-300"
                      : "bg-tu-yellow"
                  }`}
                  style={{ width: `${refreshBannerProgressPct}%` }}
                />
              </div>
            ) : null}
          </div>
        ) : null}

        <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
          <h1>Candidates</h1>
          <div className="flex flex-wrap items-center gap-3">
            {/* Refresh source data — the explicit "go fetch new
                listings from every source site" action. Shows the
                freshness of the source CSVs alongside so the
                researcher can decide whether they actually need to
                re-scrape. Disabled while a refresh is in flight. */}
            <div className="flex flex-col items-end gap-0.5">
              {/* Button gives instant feedback on click (the API
                  POST + an immediate poll fill in within ~100ms,
                  so the "Refreshing…" state drops in fast enough
                  that the click never feels broken). The dots
                  animate from inside the button while the refresh
                  is in flight; the freshness label below is hidden
                  during that time so we're not showing two
                  conflicting "this is happening" indicators. */}
              <button
                type="button"
                onClick={handleRefreshAll}
                disabled={
                  triggeringRefreshAll || refreshBannerVisible
                }
                className="btn-secondary btn-sm"
                title="Re-scrape every source site and re-score every candidate. Slow but explicit."
              >
                {triggeringRefreshAll || refreshBannerVisible ? (
                  <LoadingDots label="Refreshing" />
                ) : (
                  "Refresh source data"
                )}
              </button>
              {/* Idle freshness label — only shown when nothing's
                  in flight. After completion the banner closes,
                  this label reappears as "Sources updated just
                  now" via formatRelativeTime, so the transition
                  feels coherent. */}
              {!(triggeringRefreshAll || refreshBannerVisible) &&
              sourcesFreshness?.last_refreshed ? (
                // Qualify the freshness label by the LAST run's outcome
                // so a partial / cancelled refresh doesn't lie about
                // sources being fully up to date. The CSV mtime fallback
                // honestly shows "just now" if even one scraper ran
                // before cancel, which is misleading — Eoin caught this
                // exactly. The amber colour + parenthetical "(last
                // refresh cancelled)" makes the partial state visible.
                <span
                  className={
                    sourcesFreshness.last_outcome === "cancelled" ||
                    sourcesFreshness.last_outcome === "failed" ||
                    sourcesFreshness.last_outcome === "stale"
                      ? "text-[11px] text-amber-700"
                      : "text-[11px] text-tu-slate"
                  }
                >
                  {sourcesFreshness.last_outcome === "cancelled"
                    ? "Sources partially refreshed "
                    : sourcesFreshness.last_outcome === "failed" ||
                      sourcesFreshness.last_outcome === "stale"
                      ? "Sources partially refreshed "
                      : "Sources updated "}
                  {formatRelativeTime(sourcesFreshness.last_refreshed)}
                  {sourcesFreshness.last_outcome === "cancelled"
                    ? " (last refresh cancelled)"
                    : sourcesFreshness.last_outcome === "failed"
                      ? " (last refresh failed)"
                      : sourcesFreshness.last_outcome === "stale"
                        ? " (last refresh stalled)"
                        : ""}
                </span>
              ) : null}
            </div>
            <Link
              href="/candidates/new"
              className="btn-primary"
            >
              + New candidate
            </Link>
          </div>
        </div>

        {refreshAllError ? (
          <div className="mb-4 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">
            <p className="font-medium">Could not start refresh</p>
            <p className="mt-1">{refreshAllError}</p>
          </div>
        ) : null}

        {/* Tab toggle: Active / Archived. Underline + bold on the
            active tab, plain on the inactive one. Mobile-friendly
            since it's just a horizontal flex with text. */}
        <div className="mb-4 flex items-center gap-6 border-b border-tu-line">
          <button
            type="button"
            onClick={() => selectTab("active")}
            className={`-mb-px border-b-2 px-1 pb-2 text-sm font-medium transition-colors ${
              tab === "active"
                ? "border-tu-ink text-tu-ink"
                : "border-transparent text-tu-slate hover:text-tu-ink"
            }`}
          >
            Active
          </button>
          <button
            type="button"
            onClick={() => selectTab("archived")}
            className={`-mb-px border-b-2 px-1 pb-2 text-sm font-medium transition-colors ${
              tab === "archived"
                ? "border-tu-ink text-tu-ink"
                : "border-transparent text-tu-slate hover:text-tu-ink"
            }`}
          >
            Archived
          </button>
        </div>

        {error ? (
          <div className="mb-6 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-800">
            <p className="font-medium">Could not load candidates</p>
            <p className="mt-1">{error}</p>
          </div>
        ) : null}

        {candidates === null && error === null ? (
          <p className="card p-8 text-center text-tu-slate">
            Loading…
          </p>
        ) : null}

        {candidates && candidates.length === 0 && tab === "active" ? (
          <p className="card p-8 text-center text-tu-slate">
            No active candidates. Click <strong>+ New candidate</strong>{" "}
            above, or check the <strong>Archived</strong> tab.
          </p>
        ) : null}

        {candidates && candidates.length === 0 && tab === "archived" ? (
          <p className="card p-8 text-center text-tu-slate">
            No archived candidates. Archive a candidate from their detail
            page when they&apos;re no longer active.
          </p>
        ) : null}

        {rowActionError ? (
          <div className="mb-3 rounded-md border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">
            {rowActionError}
          </div>
        ) : null}

        <ul className="flex flex-col gap-3">
          {candidates?.map((c) => {
            const isPending = rowActionInFlight === c.id;
            return (
              <li key={c.id}>
                {/* Task #117 — row container is a div, not a Link.
                    The Link only wraps the name + headline area so
                    the action buttons sit alongside without triggering
                    navigation when clicked. */}
                <div className="card p-5 shadow-sm transition-shadow hover:shadow-md">
                  <div className="flex items-start justify-between gap-4">
                    <Link
                      href={`/candidates/${encodeURIComponent(c.id)}`}
                      className="flex min-w-0 flex-1 items-start"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <h2 className="text-lg font-semibold">{c.name}</h2>
                          {c.archived_at ? (
                            <span className="rounded-full bg-tu-mist px-2 py-0.5 text-xs font-medium text-tu-slate">
                              Archived
                              {c.archived_at
                                ? ` · ${formatArchivedDate(c.archived_at)}`
                                : ""}
                            </span>
                          ) : null}
                        </div>
                        <p className="mt-1 text-sm text-tu-slate">
                          {truncate(c.headline)}
                        </p>
                      </div>
                    </Link>
                    <div className="flex shrink-0 items-center gap-2">
                      {tab === "active" ? (
                        <button
                          type="button"
                          onClick={() => handleArchive(c.id)}
                          disabled={isPending}
                          title="Move to the Archived tab. Can be restored anytime."
                          className="btn-secondary btn-sm"
                        >
                          {isPending ? "…" : "Archive"}
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() => handleUnarchive(c.id)}
                          disabled={isPending}
                          title="Move back to the Active tab."
                          className="btn-secondary btn-sm"
                        >
                          {isPending ? "…" : "Restore"}
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => setPendingDelete(c)}
                        disabled={isPending}
                        title="Permanently delete this candidate and all their scoring history."
                        className="rounded-md border border-red-200 bg-white px-3 py-1.5 text-xs font-medium text-red-700 transition-colors hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        Delete
                      </button>
                    </div>
                  </div>
                </div>
              </li>
            );
          })}
        </ul>

        {pendingDelete ? (
          <RowConfirmModal
            title={`Delete ${pendingDelete.name}?`}
            body={
              <>
                This permanently deletes <strong>{pendingDelete.name}</strong>,
                all their match history, and all feedback. It can&apos;t be
                undone. If you only want to hide them, use{" "}
                <strong>Archive</strong> instead.
              </>
            }
            confirmLabel={
              rowActionInFlight === pendingDelete.id
                ? "Deleting…"
                : "Delete"
            }
            confirmDisabled={rowActionInFlight === pendingDelete.id}
            onConfirm={() => handleDeleteConfirmed(pendingDelete)}
            onCancel={() => setPendingDelete(null)}
          />
        ) : null}
      </main>
    </>
  );
}

// Local confirm modal — mirrors the per-candidate detail page’s
// ConfirmModal pattern. Kept inline per project convention. Task #117.
function RowConfirmModal({
  title,
  body,
  confirmLabel,
  confirmDisabled,
  onConfirm,
  onCancel,
}: {
  title: string;
  body: React.ReactNode;
  confirmLabel: string;
  confirmDisabled?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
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
            className="rounded-md bg-red-600 px-4 py-2 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
