"use client";

// Browse every role collected from the recruiter websites (11 Nov 2026,
// redesigned 1 Dec 2026). Jane Doe asked to see everything each site
// has, then (1 Dec) to narrow it down herself like a search engine:
// filters for website, role type, cause, skills wanted, region and pay,
// with live counts. Tags come from backend/app/matcher/role_tags.py.
// Same data the matcher reads; shared by all researchers because these
// are public adverts.

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import Header from "@/components/Header";
import RolesMap, { NO_PLACE } from "@/components/RolesMap";
import {
  ApiError,
  browseRoles,
  getCandidateAdvertisedMatches,
  getCandidates,
  getCurrentUser,
  type BrowseResponse,
  type BrowseRole,
} from "@/lib/api";
import { closingPhrase } from "@/lib/format";

const PAGE = 60;
type Sort = "newest" | "closing" | "title" | "website" | "match";

// "Match for…" (3 Dec 2026, a trial Eoin can switch on and off): show one
// candidate's existing matcher scores beside each role. Reads scores the
// matcher already produced, so it costs nothing extra.
const MATCH_ON_KEY = "tm_roles_match_on";
const MATCH_FOR_KEY = "tm_roles_match_for";
type MatchInfo = { score: number; reasons?: string };
const urlKey = (u?: string | null) => (u || "").trim().replace(/\/+$/, "").toLowerCase();

function readPref(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function writePref(key: string, value: string | null) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    // storage unavailable: the choice just isn't remembered
  }
}

function MatchBadge({ info, candidateId, candidateName }: { info?: MatchInfo; candidateId: string; candidateName: string }) {
  if (!info) {
    return (
      <span
        className="rounded-full border border-dashed border-tu-line px-2.5 py-1 text-[12px] text-tu-subtle"
        title={`No score for ${candidateName}: the matcher left this role out before scoring (location, closing date or an excluded role title), or it arrived after their last run.`}
      >
        Not scored for {candidateName.split(" ")[0]}
      </span>
    );
  }
  const pct = info.score * 10;
  const tone =
    pct >= 80 ? "bg-tu-yellow text-tu-ink" : pct >= 60 ? "bg-tu-wash text-tu-onWash" : "bg-tu-sunken text-tu-slate";
  return (
    <a
      href={`/candidates/${encodeURIComponent(candidateId)}`}
      className={`rounded-full px-2.5 py-1 text-[12px] font-bold ${tone}`}
      title={info.reasons || `Open ${candidateName}'s matches`}
    >
      {pct}% match for {candidateName.split(" ")[0]}
    </a>
  );
}

// First seen as a time (ms), or 0 for roles listed before tracking began.
function seenAt(r: BrowseRole): number {
  return r.first_seen ? new Date(r.first_seen).getTime() : 0;
}

function isToday(ms: number): boolean {
  return ms > 0 && new Date(ms).toDateString() === new Date().toDateString();
}

// "New today 09:14", "Added 2 Dec", or nothing for older roles.
function AddedChip({ r }: { r: BrowseRole }) {
  const ms = seenAt(r);
  if (!ms) return null;
  const d = new Date(ms);
  if (isToday(ms)) {
    return (
      <span className="rounded-full bg-tu-yellow px-2.5 py-1 text-[12px] font-bold text-tu-ink" title="First collected today">
        New today · {d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}
      </span>
    );
  }
  return (
    <span className="rounded-full bg-tu-wash px-2.5 py-1 text-[12px] font-semibold text-tu-onWash" title="When this role first appeared">
      Added {d.getDate()} {SHORT[d.getMonth()]}
    </span>
  );
}

const MONTHS: Record<string, number> = {
  jan: 0, feb: 1, mar: 2, apr: 3, may: 4, jun: 5, jul: 6, aug: 7, sep: 8, oct: 9, nov: 10, dec: 11,
};

const SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// A closing date as a Date, or null when it isn't one ("Rolling").
// Handles "2026-12-11", "11 Dec", "11 December 2026", "Monday 11th Dec".
function closingDate(raw?: string | null): Date | null {
  if (!raw) return null;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  let d: Date | null = null;
  const iso = /(\d{4})-(\d{2})-(\d{2})/.exec(raw);
  if (iso) {
    d = new Date(Number(iso[1]), Number(iso[2]) - 1, Number(iso[3]));
  } else {
    const m = /(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3})[a-z]*\.?(?:\s+(\d{4}))?/.exec(raw);
    if (m && MONTHS[m[2].toLowerCase()] !== undefined) {
      const month = MONTHS[m[2].toLowerCase()];
      let year = m[3] ? Number(m[3]) : today.getFullYear();
      if (!m[3] && new Date(year, month, Number(m[1])) < today) year += 1;
      d = new Date(year, month, Number(m[1]));
    }
  }
  return d && !isNaN(d.getTime()) ? d : null;
}

function daysUntil(raw?: string | null): number | null {
  const d = closingDate(raw);
  if (!d) return null;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  return Math.round((d.getTime() - today.getTime()) / 86_400_000);
}

// "Closes 7 Dec" (year only when it isn't this year); falls back to the raw text.
function closingLabel(raw?: string | null): string | null {
  const d = closingDate(raw);
  if (!d) return closingPhrase(raw);
  const year = d.getFullYear() === new Date().getFullYear() ? "" : ` ${d.getFullYear()}`;
  return `Closes ${d.getDate()} ${SHORT[d.getMonth()]}${year}`;
}

type FacetKey = "website" | "type" | "cause" | "skill" | "region" | "pay";
type Selected = Record<FacetKey, string[]>;
const EMPTY: Selected = { website: [], type: [], cause: [], skill: [], region: [], pay: [] };
const PAY_LABELS: Record<string, string> = { unpaid: "Unpaid", paid: "Paid", none: "Not stated" };

// The values a role has for one facet.
function valuesFor(r: BrowseRole, key: FacetKey): string[] {
  switch (key) {
    case "website":
      return [r.source_key];
    case "type":
      return r.role_type ? [r.role_type] : [];
    case "cause":
      return r.causes || [];
    case "skill":
      return r.skills || [];
    case "region":
      return r.regions || [];
    case "pay":
      return [r.pay || "none"];
  }
}

const FACETS: { key: FacetKey; title: string; open: boolean; hint?: string }[] = [
  { key: "type", title: "Role type", open: true },
  { key: "cause", title: "Cause area", open: true },
  { key: "skill", title: "Skills wanted", open: true, hint: "From the advert text" },
  { key: "region", title: "Region", open: true },
  { key: "pay", title: "Pay", open: false },
  { key: "website", title: "Website", open: false },
];

function ClosingChip({ raw }: { raw?: string | null }) {
  const text = closingLabel(raw);
  if (!text) return <span className="text-[12px] text-tu-subtle">No closing date</span>;
  const days = daysUntil(raw);
  const soon = days !== null && days >= 0 && days <= 7;
  return (
    <span
      className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-1 text-[12px] font-semibold ${
        soon ? "bg-tu-warningWash text-tu-warning" : "bg-tu-sunken text-tu-slate"
      }`}
      title={days !== null ? (days === 0 ? "Closes today" : `${days} day${days === 1 ? "" : "s"} left`) : undefined}
    >
      <svg viewBox="0 0 24 24" aria-hidden="true" className="h-3.5 w-3.5 fill-none stroke-current stroke-2">
        <circle cx="12" cy="12" r="9" />
        <path d="M12 7v5l3 2" strokeLinecap="round" />
      </svg>
      {text}
      {soon && days !== null ? <span className="font-normal">· {days === 0 ? "today" : `${days}d`}</span> : null}
    </span>
  );
}

export default function RolesPage() {
  const router = useRouter();
  const [email, setEmail] = useState<string | null>(null);
  const [isAdmin, setIsAdmin] = useState(false);
  const [data, setData] = useState<BrowseResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<Sort>("newest");
  const [closing, setClosing] = useState<"any" | "7" | "14" | "30">("any");
  const [selected, setSelected] = useState<Selected>(EMPTY);
  const [shown, setShown] = useState(PAGE);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [matchOn, setMatchOn] = useState(false);
  const [matchFor, setMatchFor] = useState<string>("");
  const [myCandidates, setMyCandidates] = useState<{ id: string; name: string }[]>([]);
  const [matchMap, setMatchMap] = useState<Map<string, MatchInfo> | null>(null);
  const [matchLoading, setMatchLoading] = useState(false);
  const [only60, setOnly60] = useState(false);
  // Map view (11 Dec 2026). placeFilter narrows the list to one map place.
  const [mapView, setMapView] = useState(false);
  const [placeFilter, setPlaceFilter] = useState<string | null>(null);
  useEffect(() => {
    setMapView(readPref("tm_roles_view") === "map");
  }, []);

  // Remembered per browser.
  useEffect(() => {
    setMatchOn(readPref(MATCH_ON_KEY) === "1");
    setMatchFor(readPref(MATCH_FOR_KEY) || "");
  }, []);
  useEffect(() => {
    if (!matchOn) return;
    getCandidates()
      .then((r) => setMyCandidates(r.candidates.map((c) => ({ id: c.id, name: c.name }))))
      .catch(() => setMyCandidates([]));
  }, [matchOn]);
  useEffect(() => {
    setMatchMap(null);
    if (!matchOn || !matchFor) return;
    setMatchLoading(true);
    getCandidateAdvertisedMatches(matchFor)
      .then((res) => {
        const m = new Map<string, MatchInfo>();
        for (const row of res.matches || []) {
          const s = parseInt(row.match_score || "", 10);
          if (row.role_url && !isNaN(s)) m.set(urlKey(row.role_url), { score: s, reasons: row.match_reasons });
        }
        setMatchMap(m);
      })
      .catch(() => setMatchMap(new Map()))
      .finally(() => setMatchLoading(false));
  }, [matchOn, matchFor]);
  const matchActive = matchOn && Boolean(matchFor) && matchMap !== null;
  const matchName = myCandidates.find((c) => c.id === matchFor)?.name || "this candidate";
  const infoFor = (r: BrowseRole) => (matchActive ? matchMap!.get(urlKey(r.role_url)) : undefined);
  useEffect(() => {
    if (!matchActive) {
      setOnly60(false);
      setSort((s) => (s === "match" ? "newest" : s));
    }
  }, [matchActive]);

  useEffect(() => {
    Promise.all([getCurrentUser(), browseRoles()])
      .then(([user, res]) => {
        setEmail(user.email);
        setIsAdmin(Boolean(user.is_admin));
        setData(res);
      })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        setError(err instanceof Error ? err.message : String(err));
      });
  }, [router]);

  useEffect(() => setShown(PAGE), [query, sort, closing, selected]);

  const sourceNames = useMemo(
    () => Object.fromEntries((data?.sources || []).map((s) => [s.source_key, s.source_name])),
    [data],
  );
  const label = (key: FacetKey, value: string) =>
    key === "website" ? sourceNames[value] || value : key === "pay" ? PAY_LABELS[value] || value : value;

  // Does a role pass the search, the closing window and every facet
  // (optionally ignoring one, for that facet's own counts)?
  const passes = useMemo(() => {
    const q = query.trim().toLowerCase();
    const maxDays = closing === "any" ? null : Number(closing);
    return (r: BrowseRole, except?: FacetKey) => {
      if (maxDays !== null) {
        const d = daysUntil(r.closing_date);
        if (d === null || d < 0 || d > maxDays) return false;
      }
      if (
        q &&
        ![r.role_title, r.charity_name, r.location, r.summary, r.source_name, ...(r.causes || []), ...(r.skills || [])].some(
          (f) => (f || "").toLowerCase().includes(q),
        )
      ) {
        return false;
      }
      for (const { key } of FACETS) {
        if (key === except || selected[key].length === 0) continue;
        const vals = valuesFor(r, key);
        if (!selected[key].some((v) => vals.includes(v))) return false;
      }
      return true;
    };
  }, [query, closing, selected]);

  const roles = useMemo(() => {
    if (!data) return [];
    const list = data.roles.filter((r) => passes(r) && (!only60 || (infoFor(r)?.score ?? 0) >= 6));
    const byTitle = (a: BrowseRole, b: BrowseRole) => a.role_title.localeCompare(b.role_title);
    if (sort === "title") return list.sort(byTitle);
    if (sort === "website") return list.sort((a, b) => a.source_name.localeCompare(b.source_name) || byTitle(a, b));
    if (sort === "match") {
      return list.sort((a, b) => (infoFor(b)?.score ?? -1) - (infoFor(a)?.score ?? -1) || byTitle(a, b));
    }
    if (sort === "newest") {
      return list.sort(
        (a, b) =>
          seenAt(b) - seenAt(a) ||
          (daysUntil(a.closing_date) ?? 9999) - (daysUntil(b.closing_date) ?? 9999) ||
          byTitle(a, b),
      );
    }
    return list.sort((a, b) => (daysUntil(a.closing_date) ?? 9999) - (daysUntil(b.closing_date) ?? 9999) || byTitle(a, b));
  }, [data, passes, sort, only60, matchMap, matchActive]);

  const listed = useMemo(
    () =>
      placeFilter === null
        ? roles
        : roles.filter((r) => (placeFilter === NO_PLACE ? r.lat == null || !r.place : r.place === placeFilter)),
    [roles, placeFilter],
  );
  useEffect(() => setShown(PAGE), [placeFilter]);

  // Live counts per option: how many roles you'd get by ticking it.
  const counts = useMemo(() => {
    const out = {} as Record<FacetKey, [string, number][]>;
    for (const { key } of FACETS) {
      const m = new Map<string, number>();
      for (const r of data?.roles || []) {
        if (!passes(r, key)) continue;
        for (const v of valuesFor(r, key)) m.set(v, (m.get(v) || 0) + 1);
      }
      for (const v of selected[key]) if (!m.has(v)) m.set(v, 0);
      out[key] = [...m.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
    }
    return out;
  }, [data, passes, selected]);

  const stats = useMemo(() => {
    const all = data?.roles || [];
    return {
      total: data?.total ?? 0,
      websites: (data?.sources || []).filter((s) => s.count > 0).length,
      closingFortnight: all.filter((r) => {
        const d = daysUntil(r.closing_date);
        return d !== null && d >= 0 && d <= 14;
      }).length,
      unpaid: all.filter((r) => r.pay === "unpaid").length,
      newToday: all.filter((r) => isToday(seenAt(r))).length,
    };
  }, [data]);

  const toggle = (key: FacetKey, value: string) =>
    setSelected((s) => ({
      ...s,
      [key]: s[key].includes(value) ? s[key].filter((v) => v !== value) : [...s[key], value],
    }));
  const activeCount =
    Object.values(selected).reduce((n, v) => n + v.length, 0) + (closing !== "any" ? 1 : 0) + (placeFilter !== null ? 1 : 0);
  const clearAll = () => {
    setPlaceFilter(null);
    setSelected(EMPTY);
    setClosing("any");
    setQuery("");
  };

  return (
    <>
      <Header email={email || undefined} isAdmin={isAdmin} />
      <main className="mx-auto max-w-[1320px] px-4 pb-16 pt-8 sm:px-6 lg:px-10">
        <section className="relative overflow-hidden rounded-[22px] bg-tu-night px-6 py-8 text-tu-onNight sm:px-10 sm:py-10">
          <div aria-hidden="true" className="pointer-events-none absolute -right-24 -top-40 hidden h-80 w-80 rounded-full bg-tu-yellow sm:block" />
          <div className="relative max-w-[70ch]">
            <p className="eyebrow m-0 text-tu-onNightMuted">Recruiter websites</p>
            <h1 className="m-0 mt-2 text-[40px] leading-tight text-white sm:text-[48px]">All roles</h1>
            <p className="m-0 mt-3 text-[15px] leading-6 text-tu-onNightMuted">
              Every open trustee and board role collected from the recruiter websites this morning. Search and
              filter by role type, cause, the skills an advert asks for, region and pay to find roles yourself.
            </p>
          </div>
          <dl className="relative mt-8 grid grid-cols-2 gap-4 sm:grid-cols-4">
            {[
              ["Open roles", stats.total],
              ["Websites", stats.websites],
              ["Closing in 14 days", stats.closingFortnight],
              ["New today", stats.newToday],
            ].map(([l, value]) => (
              <div key={l as string} className="border-l border-white/15 pl-4">
                <dd className="m-0 font-display text-[30px] font-extrabold leading-none text-white">
                  {data ? (value as number).toLocaleString("en-GB") : "–"}
                </dd>
                <dt className="eyebrow mt-2 text-tu-onNightMuted">{l}</dt>
              </div>
            ))}
          </dl>
        </section>

        {error ? <p className="mt-6 text-sm text-tu-danger">{error}</p> : null}

        <div className="mt-6 grid grid-cols-1 items-start gap-6 lg:grid-cols-[300px_minmax(0,1fr)]">
          <aside
            className={`card overflow-hidden lg:sticky lg:top-[92px] lg:block ${filtersOpen ? "block" : "hidden"}`}
            aria-label="Filters"
          >
            <div className="flex items-center justify-between border-b border-tu-line px-4 py-3">
              <p className="eyebrow m-0">Filters</p>
              {activeCount > 0 ? (
                <button type="button" onClick={clearAll} className="text-[12px] font-semibold text-tu-slate hover:text-tu-ink hover:underline">
                  Clear all
                </button>
              ) : null}
            </div>
            <div className="max-h-[calc(100vh-150px)] overflow-y-auto">
              <FilterSection title="Closing" open>
                <div className="flex flex-wrap gap-1.5 px-4 pb-3">
                  {(
                    [
                      ["any", "Any time"],
                      ["7", "7 days"],
                      ["14", "14 days"],
                      ["30", "30 days"],
                    ] as const
                  ).map(([v, l]) => (
                    <button
                      key={v}
                      type="button"
                      aria-pressed={closing === v}
                      onClick={() => setClosing(v)}
                      className={`rounded-full border px-3 py-1 text-[12px] font-semibold ${closing === v ? "border-tu-ink bg-tu-ink text-white" : "border-tu-line text-tu-slate hover:border-tu-lineStrong"}`}
                    >
                      {l}
                    </button>
                  ))}
                </div>
              </FilterSection>
              {FACETS.map((f) => (
                <FilterSection
                  key={f.key}
                  title={f.title}
                  hint={f.hint}
                  open={f.open}
                  badge={selected[f.key].length || undefined}
                >
                  <OptionList
                    options={counts[f.key] || []}
                    selected={selected[f.key]}
                    label={(v) => label(f.key, v)}
                    onToggle={(v) => toggle(f.key, v)}
                  />
                </FilterSection>
              ))}
            </div>
          </aside>

          <section className="flex min-w-0 flex-col gap-4">
            <div className="card flex flex-col gap-3 p-3 sm:p-4">
              <label className="relative block">
                <span className="sr-only">Search roles</span>
                <svg viewBox="0 0 24 24" aria-hidden="true" className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 fill-none stroke-tu-subtle stroke-2">
                  <circle cx="11" cy="11" r="7" />
                  <path d="m20 20-3.5-3.5" strokeLinecap="round" />
                </svg>
                <input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search by role, charity, place or keyword, e.g. treasurer, hospice, Leeds"
                  className="h-12 w-full rounded-xl border border-tu-lineStrong bg-white pl-10 pr-3 text-[15px] focus:border-tu-ink focus:outline-none"
                />
              </label>
              <div className="flex flex-wrap items-center gap-2 rounded-xl bg-tu-mist px-3 py-2">
                <label className="flex cursor-pointer items-center gap-2 text-[13px] font-semibold text-tu-ink">
                  <span className="relative inline-flex h-5 w-9 shrink-0 items-center">
                    <input
                      type="checkbox"
                      className="peer sr-only"
                      checked={matchOn}
                      onChange={(e) => {
                        setMatchOn(e.target.checked);
                        writePref(MATCH_ON_KEY, e.target.checked ? "1" : null);
                      }}
                    />
                    <span className="absolute inset-0 rounded-full bg-tu-lineStrong/50 transition-colors peer-checked:bg-tu-ink" />
                    <span className="absolute left-0.5 h-4 w-4 rounded-full bg-white shadow transition-transform peer-checked:translate-x-4" />
                  </span>
                  Match scores
                  <span className="rounded-full bg-tu-wash px-1.5 text-[10px] font-bold uppercase tracking-wide text-tu-onWash">Trial</span>
                </label>
                {matchOn ? (
                  <>
                    <label className="flex items-center gap-2 text-[13px] text-tu-slate">
                      for
                      <select
                        value={matchFor}
                        onChange={(e) => {
                          setMatchFor(e.target.value);
                          writePref(MATCH_FOR_KEY, e.target.value || null);
                        }}
                        className="h-9 max-w-[220px] rounded-lg border border-tu-line bg-white px-2 text-[13px] font-semibold text-tu-ink"
                      >
                        <option value="">Choose a candidate…</option>
                        {myCandidates.map((c) => (
                          <option key={c.id} value={c.id}>
                            {c.name}
                          </option>
                        ))}
                      </select>
                    </label>
                    {matchActive ? (
                      <button
                        type="button"
                        aria-pressed={only60}
                        onClick={() => setOnly60((v) => !v)}
                        className={`rounded-full border px-3 py-1 text-[12px] font-semibold ${only60 ? "border-tu-ink bg-tu-ink text-white" : "border-tu-line bg-white text-tu-slate"}`}
                      >
                        Only 60%+ matches
                      </button>
                    ) : null}
                    <span className="text-[12px] text-tu-subtle">
                      {matchLoading
                        ? "Loading scores…"
                        : matchActive
                          ? `${matchMap!.size} roles scored for ${matchName}. Uses the matcher's existing scores, no extra cost.`
                          : "Shows a candidate's existing match score on every role."}
                    </span>
                  </>
                ) : (
                  <span className="text-[12px] text-tu-subtle">Turn on to see a candidate&rsquo;s match score beside each role.</span>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => setFiltersOpen((o) => !o)}
                  className="btn-secondary btn-sm lg:hidden"
                  aria-expanded={filtersOpen}
                >
                  {filtersOpen ? "Hide filters" : "Filters"}
                  {activeCount ? ` (${activeCount})` : ""}
                </button>
                <p className="m-0 text-[13px] text-tu-slate">
                  {data ? (
                    <>
                      <b className="font-semibold text-tu-ink">{listed.length.toLocaleString("en-GB")}</b> of{" "}
                      {data.total.toLocaleString("en-GB")} roles
                    </>
                  ) : (
                    "Loading roles…"
                  )}
                </p>
                <div className="ml-auto flex overflow-hidden rounded-lg border border-tu-line" role="group" aria-label="View">
                  {(["List", "Map"] as const).map((v) => {
                    const on = (v === "Map") === mapView;
                    return (
                      <button
                        key={v}
                        type="button"
                        aria-pressed={on}
                        onClick={() => {
                          setMapView(v === "Map");
                          writePref("tm_roles_view", v === "Map" ? "map" : null);
                        }}
                        className={`h-9 px-3 text-[13px] font-semibold ${on ? "bg-tu-ink text-white" : "bg-white text-tu-slate hover:text-tu-ink"}`}
                      >
                        {v}
                      </button>
                    );
                  })}
                </div>
                <label className="flex items-center gap-2 text-[13px] text-tu-slate">
                  Sort
                  <select
                    value={sort}
                    onChange={(e) => setSort(e.target.value as Sort)}
                    className="h-9 rounded-lg border border-tu-line bg-white px-2 text-[13px] font-semibold text-tu-ink focus:border-tu-ink focus:outline-none"
                  >
                    {matchActive ? <option value="match">Best match for {matchName.split(" ")[0]}</option> : null}
                    <option value="newest">Newest first</option>
                    <option value="closing">Closing soonest</option>
                    <option value="title">Role title A–Z</option>
                    <option value="website">Website</option>
                  </select>
                </label>
              </div>
              {activeCount > 0 ? (
                <div className="flex flex-wrap items-center gap-1.5 border-t border-tu-line pt-3">
                  {placeFilter !== null ? (
                    <Pill onRemove={() => setPlaceFilter(null)}>
                      {placeFilter === NO_PLACE ? "No fixed place" : `Place: ${placeFilter}`}
                    </Pill>
                  ) : null}
                  {closing !== "any" ? (
                    <Pill onRemove={() => setClosing("any")}>Closing in {closing} days</Pill>
                  ) : null}
                  {FACETS.flatMap((f) =>
                    selected[f.key].map((v) => (
                      <Pill key={`${f.key}-${v}`} onRemove={() => toggle(f.key, v)}>
                        {label(f.key, v)}
                      </Pill>
                    )),
                  )}
                  <button type="button" onClick={clearAll} className="px-2 text-[12px] font-semibold text-tu-slate hover:underline">
                    Clear all
                  </button>
                </div>
              ) : null}
            </div>

            {mapView && data ? <RolesMap roles={roles} selected={placeFilter} onSelect={setPlaceFilter} /> : null}

            {data === null && !error ? (
              <div className="flex flex-col gap-3">
                {[0, 1, 2, 3].map((i) => (
                  <div key={i} className="h-28 animate-pulse rounded-2xl bg-tu-sunken" />
                ))}
              </div>
            ) : listed.length === 0 ? (
              <div className="card px-6 py-14 text-center">
                <p className="m-0 font-display text-lg font-bold text-tu-ink">No roles match</p>
                <p className="m-0 mt-1 text-sm text-tu-slate">Remove a filter or two, or try a shorter search.</p>
                {activeCount > 0 ? (
                  <button type="button" onClick={clearAll} className="btn-secondary btn-sm mt-4">
                    Clear all filters
                  </button>
                ) : null}
              </div>
            ) : (
              <ul className="m-0 flex list-none flex-col gap-3 p-0">
                {listed.slice(0, shown).map((r, i) => (
                  <li
                    key={`${r.role_url || r.role_title}-${i}`}
                    className="card flex flex-col gap-3 p-5 transition-shadow hover:shadow-md sm:flex-row sm:items-start sm:gap-6"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="chip text-[11px]">{r.source_name}</span>
                        {matchActive ? <MatchBadge info={infoFor(r)} candidateId={matchFor} candidateName={matchName} /> : null}
                        <AddedChip r={r} />
                        <ClosingChip raw={r.closing_date} />
                        {r.pay === "unpaid" ? (
                          <span className="rounded-full bg-tu-successWash px-2.5 py-1 text-[12px] font-semibold text-tu-success">Unpaid</span>
                        ) : r.pay === "paid" ? (
                          <span className="rounded-full bg-tu-sunken px-2.5 py-1 text-[12px] font-semibold text-tu-slate" title={r.salary || undefined}>
                            Paid{r.salary && /£/.test(r.salary) ? ` · ${r.salary.length > 28 ? r.salary.slice(0, 28) + "…" : r.salary}` : ""}
                          </span>
                        ) : null}
                      </div>
                      <h2 className="m-0 mt-2.5 text-[17px] font-semibold leading-6 text-tu-ink">{r.role_title}</h2>
                      <p className="m-0 mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-tu-slate">
                        {r.charity_name ? <span className="font-semibold text-tu-ink">{r.charity_name}</span> : null}
                        {r.location ? (
                          <span className="inline-flex items-center gap-1">
                            <svg viewBox="0 0 24 24" aria-hidden="true" className="h-3.5 w-3.5 fill-none stroke-current stroke-2">
                              <path d="M12 21s7-6.2 7-11.5A7 7 0 0 0 5 9.5C5 14.8 12 21 12 21Z" />
                              <circle cx="12" cy="9.5" r="2.5" />
                            </svg>
                            {r.location}
                          </span>
                        ) : null}
                        {r.time_commitment ? <span>{r.time_commitment}</span> : null}
                        {!r.charity_name && !r.location ? <span>Details on the advert</span> : null}
                      </p>
                      {r.summary ? (
                        <p className="m-0 mt-2 line-clamp-2 max-w-[80ch] text-[14px] leading-6 text-tu-slate">{r.summary}</p>
                      ) : null}
                      {(r.causes?.length || r.skills?.length) ? (
                        <div className="mt-3 flex flex-wrap gap-1.5">
                          {(r.causes || []).slice(0, 3).map((c) => (
                            <button
                              key={c}
                              type="button"
                              onClick={() => !selected.cause.includes(c) && toggle("cause", c)}
                              className="rounded-md border border-tu-line px-2 py-0.5 text-[12px] text-tu-slate hover:border-tu-lineStrong hover:text-tu-ink"
                              title="Filter by this cause"
                            >
                              {c}
                            </button>
                          ))}
                          {(r.skills || []).slice(0, 3).map((s) => (
                            <button
                              key={s}
                              type="button"
                              onClick={() => !selected.skill.includes(s) && toggle("skill", s)}
                              className="rounded-md bg-tu-wash px-2 py-0.5 text-[12px] text-tu-onWash hover:bg-tu-yellow/40"
                              title="Filter by this skill"
                            >
                              Wants: {s}
                            </button>
                          ))}
                        </div>
                      ) : null}
                    </div>
                    {r.role_url ? (
                      <a href={r.role_url} target="_blank" rel="noopener noreferrer" className="btn-secondary btn-sm shrink-0 self-start">
                        View advert
                        <svg viewBox="0 0 24 24" aria-hidden="true" className="ml-1 h-3.5 w-3.5 fill-none stroke-current stroke-2">
                          <path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" strokeLinecap="round" strokeLinejoin="round" />
                        </svg>
                      </a>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}

            {listed.length > shown ? (
              <div className="flex flex-col items-center gap-2 pt-2">
                <button type="button" onClick={() => setShown((n) => n + PAGE)} className="btn-secondary">
                  Show {Math.min(PAGE, listed.length - shown)} more
                </button>
                <p className="m-0 text-[12px] text-tu-subtle">
                  Showing {shown.toLocaleString("en-GB")} of {listed.length.toLocaleString("en-GB")}
                </p>
              </div>
            ) : null}
            <p className="m-0 text-[12px] leading-5 text-tu-subtle">
              Cause, skills, region and pay are read from each advert&rsquo;s wording, so the odd role may be
              missed or mislabelled. Search still looks at everything.
            </p>
          </section>
        </div>
      </main>
    </>
  );
}

function FilterSection({
  title,
  hint,
  open,
  badge,
  children,
}: {
  title: string;
  hint?: string;
  open: boolean;
  badge?: number;
  children: ReactNode;
}) {
  return (
    <details open={open} className="group border-b border-tu-line last:border-b-0">
      <summary className="flex cursor-pointer list-none items-center justify-between px-4 py-3 text-[14px] font-semibold text-tu-ink hover:bg-tu-mist">
        <span>
          {title}
          {badge ? <span className="ml-2 rounded-full bg-tu-yellow px-1.5 text-[11px] font-bold">{badge}</span> : null}
          {hint ? <span className="ml-2 text-[11px] font-normal text-tu-subtle">{hint}</span> : null}
        </span>
        <svg viewBox="0 0 24 24" aria-hidden="true" className="h-4 w-4 fill-none stroke-tu-subtle stroke-2 transition-transform group-open:rotate-180">
          <path d="m6 9 6 6 6-6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </summary>
      {children}
    </details>
  );
}

function OptionList({
  options,
  selected,
  label,
  onToggle,
}: {
  options: [string, number][];
  selected: string[];
  label: (v: string) => string;
  onToggle: (v: string) => void;
}) {
  const [all, setAll] = useState(false);
  const visible = options.filter(([v, n]) => n > 0 || selected.includes(v));
  const list = all ? visible : visible.slice(0, 8);
  if (visible.length === 0) return <p className="m-0 px-4 pb-3 text-[12px] text-tu-subtle">Nothing to filter here.</p>;
  return (
    <div className="px-2 pb-2">
      {list.map(([v, n]) => {
        const on = selected.includes(v);
        return (
          <label
            key={v}
            className={`flex cursor-pointer items-center gap-2.5 rounded-lg px-2 py-1.5 text-[13px] ${on ? "bg-tu-wash text-tu-onWash" : "text-tu-slate hover:bg-tu-mist"}`}
          >
            <input type="checkbox" checked={on} onChange={() => onToggle(v)} className="h-4 w-4 accent-[#111110]" />
            <span className={`min-w-0 flex-1 truncate ${on ? "font-semibold" : ""}`}>{label(v)}</span>
            <span className="data text-[11px]">{n}</span>
          </label>
        );
      })}
      {visible.length > 8 ? (
        <button type="button" onClick={() => setAll((a) => !a)} className="mt-1 px-2 text-[12px] font-semibold text-tu-slate hover:underline">
          {all ? "Show fewer" : `Show all ${visible.length}`}
        </button>
      ) : null}
    </div>
  );
}

function Pill({ children, onRemove }: { children: ReactNode; onRemove: () => void }) {
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-tu-ink py-1 pl-3 pr-1.5 text-[12px] font-semibold text-white">
      {children}
      <button type="button" onClick={onRemove} aria-label="Remove filter" className="grid h-4 w-4 place-items-center rounded-full hover:bg-white/20">
        ×
      </button>
    </span>
  );
}
