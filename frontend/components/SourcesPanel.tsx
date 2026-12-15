/*
 * SourcesPanel — modal showing the advertised sources currently
 * wired into the matcher, with a search box at the top and a
 * "Suggest a new source / Give feedback" button at the bottom.
 *
 * Why this exists:
 *   Researchers using the matcher should be able to see, without
 *   reading the codebase, exactly which sources the advertised
 *   pipeline is pulling from. When something feels missing ("we
 *   always check XYZ board, why isn't that in here?"), the panel
 *   tells them whether the source is covered and the Suggest
 *   button gives them a path to flag missing coverage.
 *
 *   Powers the 4-week-post-deploy iteration loop where researcher
 *   feedback drives scraper additions and pipeline tuning.
 *
 * Tabs (task #175):
 *   "Active"      — sources currently contributing roles.
 *   "Not working" — blocked (Madgex / Cloudflare cloud-IP blocks),
 *                   deprecated (retired from the orchestrator), or
 *                   under investigation. Refresh button hidden here
 *                   because hitting it would just fail.
 *
 * Per-source refresh (task #173):
 *   Each Active row has a small Refresh button. Synchronous on the
 *   backend — runs one scraper end to end and returns the new role
 *   count + timestamp. Disabled when ANY refresh is in flight
 *   (per-source or global), so we never race the global orchestrator
 *   over the same CSV.
 */

"use client";

import { useEffect, useMemo, useState } from "react";
import {
  type AdvertisedSource,
  type RecommendationPipeline,
  type SourceStatusEntry,
  getAdvertisedGlobalRunStatus,
  getAdvertisedSources,
  getAdvertisedSourceStatuses,
  submitSourceRecommendation,
  triggerSingleSourceRefresh,
} from "@/lib/api";

interface SourcesPanelProps {
  open: boolean;
  onClose: () => void;
  // Pre-selects the pipeline radio in the Suggest modal — when the
  // user opens this from the Unadvertised tab, we default the
  // feedback form to "unadvertised" rather than "advertised".
  defaultPipeline?: RecommendationPipeline;
  // True when a global refresh-all is currently running. The panel
  // disables every per-source Refresh button in this state because
  // the backend would return 409 anyway (per-source refresh refuses
  // to race the orchestrator over the same CSV).
  globalRefreshInFlight?: boolean;
}

type Tab = "active" | "not_working";

// One merged row combining the orchestrator's view (display name +
// role count + last refreshed) with the operational-status view.
// `statusEntry` is null for active sources; populated for the rest.
interface MergedSource {
  source_key: string;
  name: string;
  role_count: number;
  last_refreshed_at: string | null;
  statusEntry: SourceStatusEntry | null;
  last_attempt_ok?: boolean | null;
  last_error?: string | null;
  is_stale?: boolean;
}

export default function SourcesPanel({
  open,
  onClose,
  defaultPipeline = "advertised",
  globalRefreshInFlight = false,
}: SourcesPanelProps) {
  const [sources, setSources] = useState<AdvertisedSource[] | null>(null);
  const [statuses, setStatuses] = useState<
    Record<string, SourceStatusEntry> | null
  >(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [tab, setTab] = useState<Tab>("active");
  const [showSuggestModal, setShowSuggestModal] = useState(false);

  // Per-source refresh state. We only ever allow one in-flight
  // per-source refresh at a time — the backend would 409 a parallel
  // one anyway (the in-flight guard checks global state, not per
  // source, so we keep the UX simple by serialising client-side).
  const [refreshingSource, setRefreshingSource] = useState<string | null>(null);
  const [sourceErrors, setSourceErrors] = useState<Record<string, string>>({});

  // Self-poll of the global refresh status while open. The Header
  // doesn't know about global state today; rather than thread the
  // prop through every consumer, the panel polls cheaply (every
  // 5s) on its own. Used to disable per-source refresh buttons
  // when the global orchestrator is running.
  const [pollGlobalInFlight, setPollGlobalInFlight] = useState(false);
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const s = await getAdvertisedGlobalRunStatus();
        if (cancelled) return;
        const inFlight =
          s.status === "queued" ||
          s.status === "refreshing" ||
          s.status === "matching";
        setPollGlobalInFlight(inFlight);
      } catch {
        // Don't surface poll errors — the panel still works.
      }
    };
    poll();
    const id = setInterval(poll, 5000);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [open]);

  const effectiveGlobalInFlight = globalRefreshInFlight || pollGlobalInFlight;

  // Fetch sources + statuses when the panel first opens. We don't
  // refetch on every open — sources change rarely (once per
  // codebase change) so a per-mount cache is fine. If a researcher
  // really wants a fresh list they can close+reopen the tab.
  useEffect(() => {
    if (!open || sources !== null) return;
    let cancelled = false;
    Promise.all([getAdvertisedSources(), getAdvertisedSourceStatuses()])
      .then(([sourcesData, statusesData]) => {
        if (cancelled) return;
        setSources(sourcesData);
        setStatuses(statusesData);
      })
      .catch((err) => {
        if (!cancelled) setLoadError(err.message ?? String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [open, sources]);

  // Merge orchestrator view + status view into one list. Deprecated
  // sources that are no longer in _SCRAPERS still surface here —
  // their display name comes from the status response's `name`
  // field. Without that the deprecated tab would render bare
  // scraper filenames.
  const merged: MergedSource[] = useMemo(() => {
    if (!sources || !statuses) return [];
    const seen = new Set<string>();
    const rows: MergedSource[] = sources.map((s) => {
      seen.add(s.script);
      return {
        source_key: s.script,
        name: s.name,
        role_count: s.role_count,
        last_refreshed_at: s.last_refreshed_at,
        statusEntry: statuses[s.script] ?? null,
        last_attempt_ok: s.last_attempt_ok,
        last_error: s.last_error,
        is_stale: s.is_stale,
      };
    });
    // Add deprecated-only entries (not in _SCRAPERS, only in the
    // status map). Role count + timestamp are zero / null because
    // their CSV doesn't get refreshed anymore.
    for (const [scriptKey, entry] of Object.entries(statuses)) {
      if (seen.has(scriptKey)) continue;
      rows.push({
        source_key: scriptKey,
        name: entry.name || scriptKey,
        role_count: 0,
        last_refreshed_at: null,
        statusEntry: entry,
      });
    }
    return rows;
  }, [sources, statuses]);

  const activeRows = useMemo(
    () => merged.filter((r) => r.statusEntry === null),
    [merged],
  );
  const notWorkingRows = useMemo(
    () => merged.filter((r) => r.statusEntry !== null),
    [merged],
  );

  // Search filter — applied per current tab.
  const filtered: MergedSource[] = useMemo(() => {
    const base = tab === "active" ? activeRows : notWorkingRows;
    const q = search.trim().toLowerCase();
    if (!q) return base;
    return base.filter(
      (s) =>
        s.name.toLowerCase().includes(q) ||
        s.source_key.toLowerCase().includes(q),
    );
  }, [tab, activeRows, notWorkingRows, search]);

  async function handleRefreshOne(sourceKey: string) {
    if (refreshingSource || effectiveGlobalInFlight) return;
    setRefreshingSource(sourceKey);
    // Clear any previous error for this source while we retry.
    setSourceErrors((prev) => {
      const next = { ...prev };
      delete next[sourceKey];
      return next;
    });
    try {
      const result = await triggerSingleSourceRefresh(sourceKey);
      // Update the row in place. Preserves the existing array order
      // and the existing search filter.
      setSources((prev) =>
        prev
          ? prev.map((s) =>
              s.script === sourceKey
                ? {
                    ...s,
                    role_count: result.role_count,
                    last_refreshed_at: result.last_refreshed_at,
                    last_attempt_ok: true,
                    last_error: null,
                    is_stale: false,
                  }
                : s,
            )
          : prev,
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setSourceErrors((prev) => ({ ...prev, [sourceKey]: msg }));
    } finally {
      setRefreshingSource(null);
    }
  }

  if (!open) return null;

  const tabHeaderCount =
    tab === "active" ? activeRows.length : notWorkingRows.length;

  return (
    <>
      {/* Backdrop. Click closes. */}
      <div
        className="fixed inset-0 z-40 animate-[fade-in_200ms_ease-out_both] bg-tu-ink/40 backdrop-blur-[2px]"
        onClick={onClose}
        aria-hidden="true"
      />
      {/* Modal panel — right-side drawer style. */}
      <div
        className="fixed right-0 top-0 z-50 flex h-full w-full max-w-2xl animate-[slide-in_220ms_cubic-bezier(0.2,0.7,0.2,1)_both] flex-col overflow-hidden bg-white shadow-overlay"
        role="dialog"
        aria-modal="true"
        aria-label="Recruiter website sources"
      >
        <header className="flex items-center justify-between border-b border-gray-200 px-6 py-4">
          <div>
            <h2 className="m-0 text-xl text-tu-ink">
              Recruiter website sources
            </h2>
            <p className="text-sm text-gray-500">
              {sources
                ? `${tabHeaderCount} ${
                    tab === "active" ? "active" : "not working"
                  }`
                : "Loading…"}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-gray-400 hover:bg-gray-100 hover:text-gray-600"
            aria-label="Close"
          >
            <svg
              className="h-5 w-5"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M6 18L18 6M6 6l12 12"
              />
            </svg>
          </button>
        </header>

        {/* Tab strip + search */}
        <div className="border-b border-gray-200 px-6 pt-3">
          <div role="tablist" className="flex gap-5 text-[15px]">
            <button
              type="button"
              role="tab"
              aria-selected={tab === "active"}
              onClick={() => setTab("active")}
              className={
                tab === "active"
                  ? "relative -mb-px px-1 pb-3 pt-1 font-semibold text-tu-ink after:absolute after:inset-x-0 after:bottom-0 after:h-[3px] after:rounded-t after:bg-tu-yellow"
                  : "px-1 pb-3 pt-1 font-semibold text-tu-slate hover:text-tu-ink"
              }
            >
              Active ({activeRows.length})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "not_working"}
              onClick={() => setTab("not_working")}
              className={
                tab === "not_working"
                  ? "relative -mb-px px-1 pb-3 pt-1 font-semibold text-tu-ink after:absolute after:inset-x-0 after:bottom-0 after:h-[3px] after:rounded-t after:bg-tu-yellow"
                  : "px-1 pb-3 pt-1 font-semibold text-tu-slate hover:text-tu-ink"
              }
            >
              Not working ({notWorkingRows.length})
            </button>
          </div>
          <div className="py-3">
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search sources by name…"
              className="w-full rounded border border-tu-lineStrong px-3 py-2 text-sm "
            />
          </div>
        </div>

        <div className="flex-1 overflow-y-auto px-6 py-3">
          {loadError && (
            <div className="rounded border border-red-300 bg-red-50 p-3 text-sm text-red-700">
              Failed to load sources: {loadError}
            </div>
          )}
          {!loadError && sources && filtered.length === 0 && (
            <p className="py-6 text-center text-sm text-gray-500">
              {search.trim()
                ? `No sources match "${search}".`
                : tab === "not_working"
                  ? "All registered sources are currently working."
                  : "No active sources to show."}
            </p>
          )}
          {!loadError && sources && filtered.length > 0 && (
            <ul className="divide-y divide-tu-line">
              {filtered.map((s) => (
                <li key={s.source_key} className="py-3">
                  <div className="flex items-baseline justify-between gap-3">
                    <div className="min-w-0">
                      <p className="m-0 truncate text-sm font-semibold text-tu-ink">
                        {s.name}
                      </p>
                      <p className="m-0 truncate text-xs text-tu-slate" title={s.source_key}>
                        {s.statusEntry
                          ? "Not in use"
                          : s.last_refreshed_at
                            ? `Updated ${formatRelative(s.last_refreshed_at)}`
                            : "Not refreshed yet"}
                      </p>
                      {s.statusEntry && (
                        <p className="mt-1 text-xs italic text-gray-500">
                          <span
                            className={
                              s.statusEntry.status === "deprecated"
                                ? "mr-1 inline-block rounded bg-gray-200 px-1.5 py-0.5 not-italic font-medium text-gray-700"
                                : "mr-1 inline-block rounded bg-amber-100 px-1.5 py-0.5 not-italic font-medium text-amber-800"
                            }
                          >
                            {s.statusEntry.status}
                          </span>
                          {s.statusEntry.reason}
                        </p>
                      )}
                      {!s.statusEntry && (s.is_stale || s.last_attempt_ok === false) && (
                        <p className="mt-1 text-xs text-amber-800">
                          <span className="mr-1 inline-block rounded bg-amber-100 px-1.5 py-0.5 font-medium">
                            {s.is_stale ? "stale — not used in matches" : "last refresh failed"}
                          </span>
                          {s.last_error
                            ? s.last_error
                            : s.is_stale
                              ? "This source hasn't refreshed successfully for over two weeks."
                              : null}
                        </p>
                      )}
                    </div>
                    <div className="flex shrink-0 items-center gap-3 text-[13px] text-tu-subtle">
                      {/* Only active rows show role count + refresh button */}
                      {!s.statusEntry && (
                        <>
                          <span
                            className={
                              s.role_count > 0
                                ? "chip-success"
                                : "chip"
                            }
                          >
                            {s.role_count} role
                            {s.role_count === 1 ? "" : "s"}
                          </span>
                          <button
                            type="button"
                            onClick={() => handleRefreshOne(s.source_key)}
                            disabled={
                              effectiveGlobalInFlight ||
                              refreshingSource !== null
                            }
                            title={
                              effectiveGlobalInFlight
                                ? "Disabled while the global refresh-all is running."
                                : refreshingSource !== null &&
                                    refreshingSource !== s.source_key
                                  ? "Another per-source refresh is running. Please wait."
                                  : "Refresh just this source."
                            }
                            className="btn-secondary btn-sm disabled:cursor-not-allowed disabled:opacity-50"
                            aria-label={`Refresh ${s.name}`}
                          >
                            {refreshingSource === s.source_key ? (
                              <>
                                <span
                                  className="inline-block h-2 w-2 animate-pulse rounded-full bg-blue-500"
                                  aria-hidden="true"
                                />
                                Refreshing…
                              </>
                            ) : (
                              <>
                                {/* Subtle inline refresh glyph — no
                                    icon library, just the unicode
                                    arrows. Keeps the bundle small. */}
                                <span aria-hidden="true">↻</span>
                                Refresh
                              </>
                            )}
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                  {/* Inline error rendered under the row, dismissable */}
                  {sourceErrors[s.source_key] && (
                    <div className="mt-2 flex items-start justify-between gap-2 rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
                      <span className="min-w-0 break-words">
                        Refresh failed: {sourceErrors[s.source_key]}
                      </span>
                      <button
                        type="button"
                        onClick={() =>
                          setSourceErrors((prev) => {
                            const next = { ...prev };
                            delete next[s.source_key];
                            return next;
                          })
                        }
                        className="shrink-0 rounded px-1 text-red-700 hover:bg-red-100"
                        aria-label="Dismiss error"
                      >
                        ×
                      </button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>

        <footer className="border-t border-gray-200 px-6 py-4">
          <button
            type="button"
            onClick={() => setShowSuggestModal(true)}
            className="btn-primary w-full"
          >
            Suggest a source / give feedback
          </button>
          <p className="mt-2 text-center text-xs text-gray-500">
            Spot a source we don&apos;t cover? Roles missing from a
            pipeline? Let us know — your feedback shapes the matcher.
          </p>
        </footer>
      </div>

      {showSuggestModal && (
        <SuggestSourceModal
          defaultPipeline={defaultPipeline}
          onClose={() => setShowSuggestModal(false)}
        />
      )}
    </>
  );
}


/**
 * Render a human-readable "X minutes ago" / "Yesterday" / "May 14"
 * for a recent ISO timestamp. Keeps the panel scannable at a glance.
 */
function formatRelative(iso: string): string {
  try {
    // Defensive UTC handling: backend serializes ISO timestamps
    // without a `Z` suffix in some cases — JavaScript then parses
    // them as LOCAL time, which in BST means the displayed delta
    // is exactly 1 hour off (matched a fresh refresh showing "1h
    // ago" because the timestamp parsed as local BST 12:50
    // against `Date.now()` 13:50 BST). Force UTC interpretation by
    // appending `Z` if no timezone marker is present.
    const hasTimezone = /[Zz]$|[+-]\d{2}:?\d{2}$/.test(iso);
    const normalised = hasTimezone ? iso : iso + "Z";
    const then = new Date(normalised);
    if (Number.isNaN(then.getTime())) return iso;
    const diffMs = Date.now() - then.getTime();
    const mins = Math.round(diffMs / 60_000);
    if (mins < 1) return "just now";
    if (mins < 60) return `${mins}m ago`;
    const hours = Math.round(mins / 60);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.round(hours / 24);
    if (days < 7) return `${days}d ago`;
    return then.toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
    });
  } catch {
    return iso;
  }
}


/**
 * SuggestSourceModal — a small dialog form for submitting a
 * recommendation. The pipeline-type radio is pre-selected based on
 * which tab the parent panel was opened from.
 */
interface SuggestSourceModalProps {
  defaultPipeline: RecommendationPipeline;
  onClose: () => void;
}

function SuggestSourceModal({
  defaultPipeline,
  onClose,
}: SuggestSourceModalProps) {
  const [pipeline, setPipeline] = useState<RecommendationPipeline>(
    defaultPipeline,
  );
  const [sourceName, setSourceName] = useState("");
  const [sourceUrl, setSourceUrl] = useState("");
  const [comment, setComment] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitted, setSubmitted] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!comment.trim() || submitting) return;
    setSubmitting(true);
    setSubmitError(null);
    try {
      await submitSourceRecommendation({
        pipeline_type: pipeline,
        source_name: sourceName.trim() || undefined,
        source_url: sourceUrl.trim() || undefined,
        comment: comment.trim(),
      });
      setSubmitted(true);
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <>
      <div
        className="fixed inset-0 z-[60] bg-black/50"
        onClick={onClose}
        aria-hidden="true"
      />
      <div
        className="fixed left-1/2 top-1/2 z-[70] w-full max-w-md -translate-x-1/2 -translate-y-1/2 overflow-hidden rounded-card bg-white shadow-overlay"
        role="dialog"
        aria-modal="true"
        aria-label="Suggest a source"
      >
        <header className="flex items-center justify-between border-b border-gray-200 px-5 py-3">
          <h3 className="text-base font-semibold text-gray-900">
            {submitted ? "Thanks!" : "Suggest a source / give feedback"}
          </h3>
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-gray-400 hover:bg-gray-100 hover:text-gray-600"
            aria-label="Close"
          >
            <svg
              className="h-5 w-5"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M6 18L18 6M6 6l12 12"
              />
            </svg>
          </button>
        </header>

        {submitted ? (
          <div className="px-5 py-6 text-sm text-gray-700">
            <p>
              Your feedback has been recorded. Eoin will review it
              and follow up if needed.
            </p>
            <button
              type="button"
              onClick={onClose}
              className="btn-secondary mt-4 w-full"
            >
              Close
            </button>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-4 px-5 py-4">
            <fieldset>
              <legend className="text-xs font-medium text-gray-700">
                Which pipeline is this about?
              </legend>
              <div className="mt-2 flex gap-4">
                <label className="flex items-center gap-2 text-sm">
                  <input
                    type="radio"
                    name="pipeline"
                    value="advertised"
                    checked={pipeline === "advertised"}
                    onChange={() => setPipeline("advertised")}
                  />
                  Recruiter websites
                </label>
                <label className="flex items-center gap-2 text-sm">
                  <input
                    type="radio"
                    name="pipeline"
                    value="unadvertised"
                    checked={pipeline === "unadvertised"}
                    onChange={() => setPipeline("unadvertised")}
                  />
                  Charity websites
                </label>
              </div>
            </fieldset>

            <div>
              <label
                htmlFor="source-name"
                className="block text-xs font-medium text-gray-700"
              >
                Source name <span className="text-gray-400">(optional)</span>
              </label>
              <input
                id="source-name"
                type="text"
                value={sourceName}
                onChange={(e) => setSourceName(e.target.value)}
                placeholder="e.g. Goodman Masson"
                maxLength={200}
                className="mt-1 w-full rounded border border-tu-lineStrong px-3 py-2 text-sm "
              />
            </div>

            <div>
              <label
                htmlFor="source-url"
                className="block text-xs font-medium text-gray-700"
              >
                Source URL <span className="text-gray-400">(optional)</span>
              </label>
              <input
                id="source-url"
                type="url"
                value={sourceUrl}
                onChange={(e) => setSourceUrl(e.target.value)}
                placeholder="https://example.com/jobs/trustee/"
                maxLength={500}
                className="mt-1 w-full rounded border border-tu-lineStrong px-3 py-2 text-sm "
              />
            </div>

            <div>
              <label
                htmlFor="comment"
                className="block text-xs font-medium text-gray-700"
              >
                Your feedback <span className="text-red-500">*</span>
              </label>
              <textarea
                id="comment"
                value={comment}
                onChange={(e) => setComment(e.target.value)}
                placeholder="What's missing, what's wrong, what should we add?"
                rows={4}
                maxLength={5000}
                required
                className="mt-1 w-full rounded border border-tu-lineStrong px-3 py-2 text-sm "
              />
            </div>

            {submitError && (
              <p className="rounded border border-red-300 bg-red-50 p-2 text-xs text-red-700">
                {submitError}
              </p>
            )}

            <div className="flex gap-2 pt-1">
              <button
                type="button"
                onClick={onClose}
                disabled={submitting}
                className="btn-secondary flex-1"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={submitting || !comment.trim()}
                className="btn-primary flex-1"
              >
                {submitting ? "Submitting…" : "Submit"}
              </button>
            </div>
          </form>
        )}
      </div>
    </>
  );
}
