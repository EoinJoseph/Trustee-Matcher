// Organisations landing page (task #138).
//
// Researchers land here after login. Shows a grid of org cards with
// candidate counts. Click into an org -> see its candidates ->
// click a candidate -> existing per-candidate detail page.
//
// Each card uses the org's logo_color as a chip / accent. New org
// creation is inline via a small form at the top — no separate
// /organisations/new route in v1.

"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import Header from "@/components/Header";
import {
  ApiError,
  cancelAdvertisedRefreshAll,
  createOrganisation,
  getAdvertisedGlobalRunStatus,
  getAdvertisedSources,
  getAdvertisedSourcesFreshness,
  getCandidates,
  getCurrentUser,
  listOrganisations,
  triggerAdvertisedRefreshAll,
  unarchiveCandidate,
} from "@/lib/api";
import type {
  AdvertisedGlobalRunStatus,
  AdvertisedSource,
  OrganisationSummary,
  SourcesFreshness,
} from "@/lib/api";
import { LoadingDots } from "@/lib/loadingDots";
import { ownerName } from "@/lib/format";
import type { CandidateListItem } from "@/lib/types";

// Default colour used as the chip background when an org has no
// logo_color set. Matches the Unassigned org's seed colour so
// "Unassigned" looks visually consistent with un-coloured orgs.
const DEFAULT_CHIP_COLOR = "#9CA3AF";
// Auto-archive pop-ups the researcher has dismissed ("id@archived_at").
const AUTO_ARCHIVE_SEEN_KEY = "tm_auto_archive_seen";

// Friendly relative time — "2 hours ago", "3 days ago" — for the
// source-freshness indicator. Mirrors the helper on /candidates so
// the freshness label looks identical in both places.
// Readable text colour on an organisation's chosen colour.
function inkOn(hex: string): string {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return "#111110";
  const n = parseInt(m[1], 16);
  const [r, g, b] = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((c) => {
    const x = c / 255;
    return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.18 ? "#111110" : "#F4F3EE";
}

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

export default function OrganisationsPage() {
  const router = useRouter();

  const [email, setEmail] = useState<string | null>(null);
  const [isAdmin, setIsAdmin] = useState<boolean>(false);
  const [orgs, setOrgs] = useState<OrganisationSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Inline create form state. Toggled by a New organisation button
  // — no separate route, keeps the surface tiny for v1.
  const [showCreateForm, setShowCreateForm] = useState(false);
  // Dashboard data (3 Nov 2026): recent candidates and source health.
  // Both are non-blocking; the page renders without them.
  const [candidates, setCandidates] = useState<CandidateListItem[] | null>(null);
  const [sources, setSources] = useState<AdvertisedSource[] | null>(null);
  // /organisations?create=1 (linked from the new-candidate form when no
  // organisation exists yet) opens the create form straight away.
  useEffect(() => {
    if (typeof window !== "undefined" && new URLSearchParams(window.location.search).get("create") === "1") {
      setShowCreateForm(true);
    }
  }, []);
  // Candidates auto-archived for inactivity (27 Nov 2026): shown once in
  // a pop-up until the researcher dismisses it.
  const [autoArchived, setAutoArchived] = useState<CandidateListItem[]>([]);
  const [restoring, setRestoring] = useState<string | null>(null);
  useEffect(() => {
    getCandidates()
      .then((r) => setCandidates(r.candidates))
      .catch(() => setCandidates([]));
    getCandidates({ status: "archived" })
      .then((r) => {
        let seen: string[] = [];
        try {
          seen = JSON.parse(localStorage.getItem(AUTO_ARCHIVE_SEEN_KEY) || "[]");
        } catch {
          seen = [];
        }
        const cutoff = Date.now() - 30 * 86400_000;
        setAutoArchived(
          r.candidates.filter(
            (c) =>
              c.archived_reason === "inactive" &&
              c.archived_at &&
              new Date(c.archived_at).getTime() > cutoff &&
              !seen.includes(`${c.id}@${c.archived_at}`),
          ),
        );
      })
      .catch(() => setAutoArchived([]));
    getAdvertisedSources()
      .then(setSources)
      .catch(() => setSources(null));
  }, []);
  const [newName, setNewName] = useState("");
  const [newColor, setNewColor] = useState("#111110");
  // Optional uploaded logo image, encoded as a base64 data URL.
  // Null until the researcher picks a file; sent to the backend
  // when set. Soft 200KB cap; backend re-validates.
  const [newLogoImage, setNewLogoImage] = useState<string | null>(null);
  const [logoError, setLogoError] = useState<string | null>(null);
  // Drag-and-drop UX state for the logo drop zone. `isDragging`
  // toggles the highlighted border + bg while a file is hovered
  // over the zone. `fileInputRef` lets us trigger the hidden
  // native file picker from a click on the styled wrapper.
  const [isDragging, setIsDragging] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // Task #154 — global advertised-refresh state mirrored from the old
  // /candidates page. Jane Doe's "Refresh source data" lives here now
  // because /organisations is the post-bookmark-redirect landing page.
  const [globalRefreshStatus, setGlobalRefreshStatus] = useState<
    AdvertisedGlobalRunStatus | null
  >(null);
  const [sourcesFreshness, setSourcesFreshness] =
    useState<SourcesFreshness | null>(null);
  const [refreshAllError, setRefreshAllError] = useState<string | null>(null);
  const [triggeringRefreshAll, setTriggeringRefreshAll] = useState(false);
  const [cancellingRefreshAll, setCancellingRefreshAll] = useState(false);

  useEffect(() => {
    Promise.all([getCurrentUser(), listOrganisations()])
      .then(([user, list]) => {
        setEmail(user.email);
        setIsAdmin(Boolean(user.is_admin));
        setOrgs(list.organisations);
      })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        setError(
          err instanceof Error
            ? err.message
            : "Could not load organisations.",
        );
      });
  }, [router]);

  // Poll the global advertised run status every 5s while on the
  // org list. Cheap (single small JSON read) and keeps the refresh
  // banner accurate if a refresh was triggered from another tab.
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
        // Non-blocking — leave previous state in place.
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
    setCancellingRefreshAll(false);
    try {
      await triggerAdvertisedRefreshAll();
      // Tick the poll immediately so the banner appears within ~100ms.
      const s = await getAdvertisedGlobalRunStatus();
      setGlobalRefreshStatus(s);
    } catch (err) {
      setRefreshAllError(
        err instanceof Error ? err.message : "Could not trigger refresh.",
      );
    } finally {
      setTriggeringRefreshAll(false);
    }
  }

  async function handleCancelRefreshAll() {
    setCancellingRefreshAll(true);
    try {
      await cancelAdvertisedRefreshAll();
      setGlobalRefreshStatus(null);
    } catch {
      setCancellingRefreshAll(false);
    }
  }

  const refreshBannerVisible =
    globalRefreshStatus?.status != null &&
    IN_FLIGHT_GLOBAL_STATUSES.has(globalRefreshStatus.status);

  const refreshBannerProgressPct = (() => {
    const p = globalRefreshStatus?.progress;
    if (!p || !p.total) return null;
    return Math.max(5, Math.min(100, Math.round((p.current / p.total) * 100)));
  })();

  function handleLogoFileChange(
    e: React.ChangeEvent<HTMLInputElement>,
  ) {
    const file = e.target.files?.[0];
    if (!file) return;
    // Soft client-side size check — backend re-validates against
    // a slightly more generous post-base64 cap.
    if (file.size > 200 * 1024) {
      setLogoError("Image is too large (max 200KB).");
      e.target.value = ""; // reset so picking the same file fires onChange again
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      setNewLogoImage(reader.result as string);
      setLogoError(null);
    };
    reader.onerror = () => {
      setLogoError("Could not read that file.");
    };
    reader.readAsDataURL(file);
  }

  // Drag-and-drop handler — mirrors handleLogoFileChange's
  // validation (200KB cap, FileReader -> data URL). Always
  // clears isDragging on drop so the highlight state doesn't
  // stick if the dropped file is rejected.
  function handleLogoDrop(e: React.DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setIsDragging(false);
    const file = e.dataTransfer.files?.[0];
    if (!file) return;
    if (file.size > 200 * 1024) {
      setLogoError("Image is too large (max 200KB).");
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      setNewLogoImage(reader.result as string);
      setLogoError(null);
    };
    reader.onerror = () => {
      setLogoError("Could not read that file.");
    };
    reader.readAsDataURL(file);
  }

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!newName.trim()) return;
    setCreating(true);
    setCreateError(null);
    try {
      const created = await createOrganisation({
        name: newName.trim(),
        logo_color: newColor,
        logo_image: newLogoImage,
      });
      setOrgs((prev) => (prev ? [created, ...prev] : [created]));
      setNewName("");
      setNewColor("#111110");
      setNewLogoImage(null);
      setLogoError(null);
      setShowCreateForm(false);
    } catch (err) {
      setCreateError(
        err instanceof ApiError
          ? `${err.detail} (${err.status})`
          : err instanceof Error
            ? err.message
            : "Could not create organisation.",
      );
    } finally {
      setCreating(false);
    }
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
      {(() => {
        // Each researcher sees only their own (admins too).
        const me = email?.toLowerCase();
        const mine = autoArchived.filter((c) => !c.owner_email || c.owner_email === me);
        return mine.length > 0 && email ? (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
          role="dialog"
          aria-modal="true"
          aria-labelledby="auto-archive-title"
        >
          <div className="card w-full max-w-lg p-6">
            <p className="eyebrow m-0">Inactivity</p>
            <h2 id="auto-archive-title" className="m-0 mt-1 text-xl">
              {mine.length === 1 ? "1 candidate was" : `${mine.length} candidates were`} auto-archived
            </h2>
            <p className="mb-0 mt-2 text-sm leading-6 text-tu-slate">
              Nobody opened {mine.length === 1 ? "this candidate" : "these candidates"} for 14 days, so
              matching stopped to save costs. Nothing is deleted. Restore any you&rsquo;re still working on and
              they&rsquo;ll catch up on new roles straight away.
            </p>
            <ul className="m-0 mt-4 list-none divide-y divide-tu-line rounded-xl border border-tu-line p-0">
              {mine.map((c) => (
                <li key={c.id} className="flex items-center gap-3 px-4 py-3">
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-semibold text-tu-ink">{c.name}</span>
                    <span className="block text-[12px] text-tu-subtle">
                      Archived {c.archived_at ? new Date(c.archived_at).toLocaleDateString("en-GB", { day: "numeric", month: "long" }) : ""}
                    </span>
                  </span>
                  <button
                    type="button"
                    className="btn-secondary btn-sm"
                    disabled={restoring === c.id}
                    onClick={async () => {
                      setRestoring(c.id);
                      try {
                        await unarchiveCandidate(c.id);
                        setAutoArchived((prev) => prev.filter((x) => x.id !== c.id));
                        getCandidates().then((r) => setCandidates(r.candidates)).catch(() => undefined);
                      } finally {
                        setRestoring(null);
                      }
                    }}
                  >
                    {restoring === c.id ? "Restoring\u2026" : "Restore"}
                  </button>
                </li>
              ))}
            </ul>
            <div className="mt-5 flex justify-end">
              <button
                type="button"
                className="btn-primary"
                onClick={() => {
                  try {
                    const seen: string[] = JSON.parse(localStorage.getItem(AUTO_ARCHIVE_SEEN_KEY) || "[]");
                    const next = [...seen, ...mine.map((c) => `${c.id}@${c.archived_at}`)].slice(-200);
                    localStorage.setItem(AUTO_ARCHIVE_SEEN_KEY, JSON.stringify(next));
                  } catch {
                    // storage unavailable: the pop-up just shows again next time
                  }
                  setAutoArchived([]);
                }}
              >
                OK, got it
              </button>
            </div>
          </div>
        </div>
      ) : null;
      })()}
      <main className="mx-auto max-w-[1320px] px-4 pb-16 pt-10 sm:px-6 lg:px-10">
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
            {/* Task #174 — small explanatory hint. Reassures the
                researcher when the banner sits on one scraper name
                for a while (Reach: ~150s, CharityJob: ~30-60s).
                Only shown for the in-progress state, not while
                cancelling. */}
            {!cancellingRefreshAll ? (
              <p className="mt-2 text-[11px] italic text-tu-slate">
                Scraper times vary — Reach Volunteering (700+ roles) and
                CharityJob (100+) take several minutes. Smaller sources
                finish in seconds.
              </p>
            ) : null}
          </div>
        ) : null}

        {(() => {
          const h = new Date().getHours();
          const part = h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
          const first = (email || "").split("@")[0].split(/[._-]/)[0];
          const greeting = first
            ? `${part}, ${first.charAt(0).toUpperCase()}${first.slice(1)}`
            : part;
          const today = new Date().toLocaleDateString("en-GB", {
            weekday: "long",
            day: "numeric",
            month: "long",
          });
          const liveSources = sources
            ? sources.filter((x) => !x.is_stale && x.role_count > 0).length
            : null;
          const rolesTracked = sources
            ? sources.reduce((a, x) => a + (x.is_stale ? 0 : x.role_count), 0)
            : null;
          const stats: { value: string; label: string }[] = [
            { value: candidates ? String(candidates.length) : "–", label: "Active candidates" },
            { value: orgs ? String(orgs.length) : "–", label: "Organisations" },
            { value: rolesTracked !== null ? rolesTracked.toLocaleString("en-GB") : "–", label: "Open roles tracked" },
            { value: liveSources !== null && sources ? `${liveSources}/${sources.length}` : "–", label: "Recruiter websites live" },
          ];
          return (
            <section className="relative mb-8 animate-fade-up overflow-hidden rounded-2xl bg-tu-night text-tu-onNight shadow-overlay">
              <svg aria-hidden="true" viewBox="0 0 400 400" className="pointer-events-none absolute -right-16 -top-[250px] hidden h-[380px] w-[380px] md:block">
                <circle cx="200" cy="200" r="200" fill="#FECF05" />
              </svg>
              <svg aria-hidden="true" viewBox="0 0 400 400" className="pointer-events-none absolute -right-36 -top-[330px] hidden h-[540px] w-[540px] md:block">
                <circle cx="200" cy="200" r="199" fill="none" stroke="rgba(244,243,238,0.08)" strokeWidth="1" />
              </svg>
              <div className="relative flex flex-col gap-8 px-6 pb-7 pt-8 sm:px-10 sm:pt-10">
                <div className="flex flex-col gap-6">
                  <div className="flex max-w-[640px] flex-col gap-2">
                    <p className="m-0 text-[13px] font-medium uppercase tracking-[0.08em] text-tu-onNightMuted">{today}</p>
                    <h1 className="m-0 text-tu-onNight">{greeting}</h1>
                    <p className="m-0 text-base leading-6 text-tu-onNightMuted">
                      {candidates && candidates.length === 0
                        ? "A clean slate. Add a candidate and the matcher will rank trustee roles for them within minutes."
                        : "Pick up where you left off, or add a new candidate to start matching."}
                    </p>
                  </div>
                  <div className="relative flex flex-wrap gap-3">
                    <Link href="/candidates/new" className="btn-primary shadow-raised">
                      New candidate
                    </Link>
                    <button
                      type="button"
                      onClick={() => setShowCreateForm((v) => !v)}
                      className="btn border border-white/25 bg-transparent text-tu-onNight hover:bg-white/10"
                    >
                      {showCreateForm ? "Cancel" : "New organisation"}
                    </button>
                  </div>
                </div>
                <dl className="m-0 grid grid-cols-2 gap-px overflow-hidden rounded-xl bg-white/10 lg:grid-cols-4">
                  {stats.map((st) => (
                    <div key={st.label} className="flex flex-col gap-1 bg-tu-night px-5 py-4">
                      <dd className="m-0 font-display text-[30px] font-extrabold leading-[34px] tabular-nums tracking-[-0.02em] text-tu-onNight">
                        {st.value}
                      </dd>
                      <dt className="text-[12px] font-medium uppercase tracking-[0.08em] text-tu-onNightMuted">{st.label}</dt>
                    </div>
                  ))}
                </dl>
              </div>
            </section>
          );
        })()}

        {showCreateForm ? (
          <form onSubmit={handleCreate} className="card mb-8 grid animate-fade-up gap-5 p-6 sm:grid-cols-[minmax(0,1fr)_auto_auto] sm:items-end">
            <div className="flex flex-col gap-1.5">
              <label htmlFor="org-name" className="text-sm font-semibold text-tu-ink">Organisation name</label>
              <input
                id="org-name"
                autoFocus
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="Organisation name"
                className="h-11 rounded-lg border border-tu-lineStrong bg-white px-3 text-[15px] focus:border-tu-ink focus:outline-none"
              />
            </div>
            <div className="flex items-end gap-3">
              <div className="flex flex-col gap-1.5">
                <label htmlFor="org-colour" className="text-sm font-semibold text-tu-ink">Colour</label>
                <input
                  id="org-colour"
                  type="color"
                  value={newColor}
                  onChange={(e) => setNewColor(e.target.value)}
                  className="h-11 w-14 cursor-pointer rounded-lg border border-tu-lineStrong bg-white p-1"
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <span className="text-sm font-semibold text-tu-ink">Logo <span className="font-normal text-tu-subtle">(optional)</span></span>
                <div
                  onDragOver={(e) => { e.preventDefault(); setIsDragging(true); }}
                  onDragLeave={(e) => { e.preventDefault(); setIsDragging(false); }}
                  onDrop={handleLogoDrop}
                  onClick={() => fileInputRef.current?.click()}
                  className={`flex h-11 cursor-pointer items-center gap-2 rounded-lg border border-dashed px-3 text-sm ${isDragging ? "border-tu-ink bg-tu-wash" : "border-tu-lineStrong bg-white text-tu-slate hover:border-tu-ink"}`}
                >
                  {newLogoImage ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={newLogoImage} alt="" className="h-7 w-7 rounded object-contain" />
                  ) : null}
                  {newLogoImage ? "Change" : "Drop or choose image"}
                  <input ref={fileInputRef} type="file" accept="image/*" className="hidden" onChange={handleLogoFileChange} />
                </div>
              </div>
            </div>
            <button type="submit" disabled={creating || !newName.trim()} className="btn-primary h-11">
              {creating ? <LoadingDots label="Creating" /> : "Create organisation"}
            </button>
            {logoError || createError ? (
              <p className="m-0 text-sm text-tu-danger sm:col-span-3">{logoError || createError}</p>
            ) : null}
          </form>
        ) : null}

        {(() => {
          // New close matches (27 Nov 2026): roles scoring 80%+ that the
          // daily refresh found since the candidate was last opened.
          const me = email?.toLowerCase();
          const withNew = (candidates || []).filter(
            (c) => (c.new_close_matches?.length ?? 0) > 0 && (!c.owner_email || c.owner_email === me),
          );
          if (withNew.length === 0) return null;
          const total = withNew.reduce((n, c) => n + (c.new_close_matches?.length ?? 0), 0);
          return (
            <section className="card mb-6 animate-fade-up overflow-hidden" aria-label="New close matches">
              <header className="flex items-center gap-3 border-b border-tu-line bg-tu-wash px-6 py-4">
                <span className="grid h-8 w-8 place-items-center rounded-full bg-tu-yellow" aria-hidden="true">
                  <svg viewBox="0 0 24 24" className="h-4 w-4 fill-none stroke-tu-ink stroke-2"><path d="M6 8a6 6 0 1 1 12 0c0 7 3 9 3 9H3s3-2 3-9M10.3 21a1.94 1.94 0 0 0 3.4 0" strokeLinecap="round" strokeLinejoin="round" /></svg>
                </span>
                <div>
                  <h2 className="m-0 text-base text-tu-onWash">
                    {total === 1 ? "1 new close match" : `${total} new close matches`}
                  </h2>
                  <p className="m-0 text-[13px] text-tu-onWash">New roles scoring 80% or more, found since you last opened the candidate.</p>
                </div>
              </header>
              <ul className="m-0 list-none divide-y divide-tu-line p-0">
                {withNew.map((c) => (
                  <li key={c.id}>
                    <Link
                      href={`/candidates/${encodeURIComponent(c.id)}`}
                      className="flex items-center gap-4 px-6 py-3 transition-colors hover:bg-tu-mist"
                    >
                      <span className="w-40 shrink-0 truncate text-sm font-semibold text-tu-ink">{c.name}</span>
                      <span className="min-w-0 flex-1 truncate text-sm text-tu-slate">
                        {c.new_close_matches!.slice(0, 2).map((r) => `${r.role_title} · ${r.charity_name} (${r.match_score * 10}%)`).join("  ·  ")}
                        {c.new_close_matches!.length > 2 ? `  +${c.new_close_matches!.length - 2} more` : ""}
                      </span>
                      <span className="shrink-0 text-sm font-semibold text-tu-ink">View &rarr;</span>
                    </Link>
                  </li>
                ))}
              </ul>
            </section>
          );
        })()}

        <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_380px]">
          <section className="card flex min-w-0 animate-fade-up flex-col">
            <header className="flex items-center justify-between gap-4 border-b border-tu-line px-6 py-4">
              <div className="flex items-baseline gap-2">
                <h2 className="m-0 text-lg">Candidates</h2>
                {candidates ? <span className="data text-sm text-tu-subtle">{candidates.length}</span> : null}
              </div>
              <span
                className="text-[13px] text-tu-subtle"
                title="Candidates not opened for 7 days pause daily matching. After 14 days they're archived automatically."
              >
                Most recently updated first
              </span>
            </header>
            {candidates === null ? (
              <div className="flex flex-col gap-3 p-6">
                {[0, 1, 2].map((i) => (
                  <div key={i} className="h-14 animate-pulse rounded-lg bg-tu-sunken" />
                ))}
              </div>
            ) : candidates.length === 0 ? (
              <div className="flex flex-col items-center gap-6 px-6 py-14 text-center">
                <div className="relative grid h-20 w-20 place-items-center">
                  <span className="absolute inset-0 rounded-full bg-tu-yellow" />
                  <svg viewBox="0 0 24 24" aria-hidden="true" className="relative h-9 w-9 fill-none stroke-tu-ink stroke-[1.75]">
                    <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM19 8v6M22 11h-6" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </div>
                {(() => {
                  const noOrgs = !!orgs && orgs.length === 0;
                  return (
                    <>
                      <div className="flex max-w-[480px] flex-col gap-2">
                        <h3 className="m-0 font-display text-[22px] font-extrabold tracking-[-0.01em]">
                          {noOrgs ? "Start with an organisation" : "Add your first candidate"}
                        </h3>
                        <p className="m-0 text-[15px] leading-6 text-tu-slate">
                          {noOrgs
                            ? "Every candidate belongs to an organisation. Create one first, then add candidates to it."
                            : "Describe who they are, what they care about and where they can serve. The matcher does the searching."}
                        </p>
                      </div>
                      <ol className="m-0 grid w-full max-w-[640px] list-none gap-3 p-0 text-left sm:grid-cols-3">
                        {[
                          noOrgs ? ["Organisation", "Create the organisation your candidates belong to."] : ["Describe", "Causes, skills, locations and any hard rules."],
                          ["Match", "Every recruiter website and UK charity website is scored."],
                          ["Shortlist", "Review ranked roles and build the list to send."],
                        ].map(([t, d], i) => (
                          <li key={t} className="flex min-w-0 flex-col gap-1 rounded-xl bg-tu-sunken px-4 py-3">
                            <span className="data text-[12px] text-tu-subtle">0{i + 1}</span>
                            <span className="text-sm font-semibold text-tu-ink">{t}</span>
                            <span className="text-[13px] leading-5 text-tu-slate">{d}</span>
                          </li>
                        ))}
                      </ol>
                      {noOrgs ? (
                        <button type="button" onClick={() => setShowCreateForm(true)} className="btn-primary">
                          Create an organisation
                        </button>
                      ) : (
                        <Link href="/candidates/new" className="btn-primary">New candidate</Link>
                      )}
                    </>
                  );
                })()}
              </div>
            ) : (
              <ul className="m-0 list-none divide-y divide-tu-line p-0">
                {[...candidates]
                  .sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""))
                  .slice(0, 10)
                  .map((c) => {
                    const org = orgs?.find((o) => o.id === c.organisation_id);
                    const initials = c.name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("");
                    return (
                      <li key={c.id}>
                        <Link
                          href={`/candidates/${encodeURIComponent(c.id)}`}
                          className="group flex items-center gap-4 px-6 py-4 transition-colors hover:bg-tu-mist"
                        >
                          {/* Initials in the organisation's colour (11 Nov 2026). */}
                          <span
                            className="grid h-10 w-10 shrink-0 place-items-center rounded-full font-display text-sm font-bold"
                            style={{
                              backgroundColor: org?.logo_color || "#EFEFEA",
                              color: org?.logo_color ? inkOn(org.logo_color) : "#111110",
                            }}
                          >
                            {initials}
                          </span>
                          <span className="flex min-w-0 flex-1 flex-col">
                            <span className="flex items-center gap-2">
                              <span className="truncate text-[15px] font-semibold text-tu-ink">{c.name}</span>
                              {isAdmin && c.owner_email && c.owner_email !== email?.toLowerCase() ? (
                                <span className="shrink-0 rounded-full bg-tu-wash px-2 py-0.5 text-[11px] font-semibold text-tu-onWash" title={c.owner_email}>
                                  {ownerName(c.owner_email)}
                                </span>
                              ) : null}
                              {c.new_close_matches && c.new_close_matches.length > 0 ? (
                                <span className="shrink-0 rounded-full bg-tu-yellow px-2 py-0.5 text-[11px] font-bold text-tu-ink">
                                  {c.new_close_matches.length} new
                                </span>
                              ) : null}
                              {c.paused ? (
                                <span
                                  className="shrink-0 rounded-full bg-tu-warningWash px-2 py-0.5 text-[11px] font-semibold text-tu-warning"
                                  title={`Not opened for ${c.pause_days ?? 7}+ days, so daily matching is paused. Open it to catch up, or leave it and it's archived automatically.`}
                                >
                                  Paused · archives {c.days_until_archive === 0 ? "tomorrow" : `in ${c.days_until_archive} day${c.days_until_archive === 1 ? "" : "s"}`}
                                </span>
                              ) : null}
                            </span>
                            <span className="truncate text-[13px] text-tu-slate">{c.headline || "No headline yet"}</span>
                          </span>
                          {org ? (
                            <span className="hidden shrink-0 items-center gap-2 rounded-full border border-tu-line px-2.5 py-1 text-[12px] font-medium text-tu-slate md:inline-flex">
                              <span className="h-2 w-2 rounded-full" style={{ backgroundColor: org.logo_color || DEFAULT_CHIP_COLOR }} />
                              {org.name}
                            </span>
                          ) : null}
                          {c.updated_at ? (
                            <span className="hidden w-28 shrink-0 text-right text-[13px] text-tu-subtle sm:block">
                              {formatRelativeTime(c.updated_at)}
                            </span>
                          ) : null}
                          <svg viewBox="0 0 24 24" aria-hidden="true" className="h-5 w-5 shrink-0 fill-none stroke-tu-subtle stroke-[1.75] transition-transform group-hover:translate-x-0.5 group-hover:stroke-tu-ink">
                            <path d="m9 18 6-6-6-6" strokeLinecap="round" strokeLinejoin="round" />
                          </svg>
                        </Link>
                      </li>
                    );
                  })}
              </ul>
            )}
          </section>

          <aside className="flex min-w-0 flex-col gap-6">
            <section className="card flex animate-fade-up flex-col gap-4 p-6">
              <div className="flex items-center justify-between gap-3">
                <h2 className="m-0 text-lg">Data freshness</h2>
                {triggeringRefreshAll || refreshBannerVisible ? (
                  <span className="chip-brand"><span className="chip-dot animate-pulse" />Refreshing</span>
                ) : sourcesFreshness?.last_outcome === "cancelled" ||
                  sourcesFreshness?.last_outcome === "failed" ||
                  sourcesFreshness?.last_outcome === "stale" ? (
                  <span className="chip-warning"><span className="chip-dot" />Partly up to date</span>
                ) : (
                  <span className="chip-success"><span className="chip-dot" />Up to date</span>
                )}
              </div>
              <p className="m-0 text-sm leading-6 text-tu-slate">
                Recruiter websites refresh automatically at <b className="font-semibold text-tu-ink">05:00</b> every day.
                {sourcesFreshness?.last_refreshed ? (
                  <> Last updated <b className="font-semibold text-tu-ink">{formatRelativeTime(sourcesFreshness.last_refreshed)}</b>.</>
                ) : null}
              </p>
              <button
                type="button"
                onClick={handleRefreshAll}
                disabled={triggeringRefreshAll || refreshBannerVisible}
                className="btn-secondary btn-sm self-start"
                title="Re-scrape every source site and re-score every candidate now, instead of waiting for 05:00."
              >
                {triggeringRefreshAll || refreshBannerVisible ? <LoadingDots label="Refreshing" /> : "Refresh now"}
              </button>
              {refreshAllError ? <p className="m-0 text-sm text-tu-danger">{refreshAllError}</p> : null}
            </section>

            <section className="card flex animate-fade-up flex-col">
              <header className="flex items-center justify-between gap-3 border-b border-tu-line px-6 py-4">
                <h2 className="m-0 text-lg">Organisations</h2>
                <button type="button" onClick={() => setShowCreateForm(true)} className="text-[13px] font-semibold text-tu-ink underline-offset-2 hover:underline">
                  Add
                </button>
              </header>
              {orgs && orgs.length > 0 ? (
                <ul className="m-0 list-none divide-y divide-tu-line p-0">
                  {orgs.map((org) => (
                    <li key={org.id}>
                      <Link href={`/organisations/${encodeURIComponent(org.id)}`} className="group flex items-center gap-3 px-6 py-3 transition-colors hover:bg-tu-mist">
                        {org.logo_image ? (
                          // eslint-disable-next-line @next/next/no-img-element
                          <img src={org.logo_image} alt="" className="h-9 w-9 shrink-0 rounded-lg object-contain" />
                        ) : (
                          <span
                            aria-hidden
                            className="grid h-9 w-9 shrink-0 place-items-center rounded-lg font-display text-[13px] font-extrabold"
                            style={{ backgroundColor: org.logo_color || DEFAULT_CHIP_COLOR, color: inkOn(org.logo_color || DEFAULT_CHIP_COLOR) }}
                          >
                            {org.name.split(/\s+/).filter((w) => /^[A-Za-z]/.test(w)).slice(0, 2).map((w) => w[0].toUpperCase()).join("")}
                          </span>
                        )}
                        <span className="min-w-0 flex-1 truncate text-sm font-semibold text-tu-ink">
                          {org.name}
                          {isAdmin && org.owner_email && org.owner_email !== email?.toLowerCase() ? (
                            <span className="ml-2 text-[12px] font-medium text-tu-subtle" title={org.owner_email}>
                              {ownerName(org.owner_email)}
                            </span>
                          ) : null}
                        </span>
                        <span className="data text-[13px] text-tu-subtle">{org.candidate_count}</span>
                        <svg viewBox="0 0 24 24" aria-hidden="true" className="h-4 w-4 shrink-0 fill-none stroke-tu-subtle stroke-[1.75] group-hover:stroke-tu-ink">
                          <path d="m9 18 6-6-6-6" strokeLinecap="round" strokeLinejoin="round" />
                        </svg>
                      </Link>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="m-0 px-6 py-5 text-sm text-tu-slate">No organisations yet.</p>
              )}
            </section>
          </aside>
        </div>
      </main>
    </>
  );
}
