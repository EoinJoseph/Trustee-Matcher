// Candidate creation form — single-source-of-truth version.
//
// Design goal: a researcher landing on this page types each piece
// of information ONCE. The facts they fill in at the top of the
// form drive both the candidate page UI AND the matcher behind
// the scenes — no parallel "matcher config" form to keep in sync.
//
// What the researcher sees: 2 sections, ~10 fields total.
//   1. Who they are   — name, headline
//   2. About them     — 7 fixed-label quick facts + 4 narrative sections
//
// Each quick fact does double duty: it appears at the top of the
// candidate page for the researcher's eye, AND it auto-populates
// a matcher field behind the scenes:
//   - Looking for       → display only (Sonnet reads it as part of brief)
//   - Interests/causes  → charity universe filter + advertised scoring
//   - Brings            → advertised scoring keywords
//   - Lives in          → near-home geo + reachable list
//   - Will travel to    → travel cities + reachable list
//   - Wider regions     → reachable list + geo filter
//   - Avoid             → hard-drop role titles before scoring
//
// What the researcher does NOT see (was visible in the old form,
// removed because it confused researchers and the CEO):
//   - Separate "What they care about" and "Where they'll serve"
//     sections — these were duplicated entries of the facts above.
//     Consolidated so location/skills/causes are asked once.
//   - Score weights (+5 / +3 / +2 etc) — backend defaults; the
//     Sonnet semantic ranker makes those weights stop mattering.
//   - Score breakdown labels ("primary cause match" etc) — shown
//     in the UI when matches arrive, not configured per-candidate.
//   - Charity-register filter sections — auto-derived from facts.
//
// Submit flow:
//   1. POST /api/candidates → server compiles keyword lists into
//      regex, persists the row.
//   2. Fire POST /api/candidates/{id}/match-runs/advertised → the
//      advertised pipeline runs in the background.
//   3. Redirect to /candidates/{id} where matches start surfacing.

"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, Suspense } from "react";

import BriefGuide from "@/components/BriefGuide";
import Header from "@/components/Header";
import {
  ApiError,
  createCandidate,
  getCurrentUser,
  triggerMatchRun,
  listOrganisations
} from "@/lib/api";
import type { OrganisationSummary } from "@/lib/api";
import { KeywordPreview, parseKeywords } from "@/lib/keywordInput";

const parseCsv = parseKeywords;

// Fixed labels for the quick-facts strip. Each fact does double duty:
// it appears at the top of the candidate page for the researcher's
// eye, AND it drives the matcher's hard filters / keyword scoring
// behind the scenes. The researcher therefore types each piece of
// information exactly ONCE — no parallel "matcher config" form like
// the old layout had. Each placeholder doubles as guidance on what
// the matcher will look for.
// All three textarea fields. The "Role titles to exclude" picker
// is rendered separately below as a multi-select dropdown (task #180).
const FACT_LABELS: { key: string; label: string; placeholder: string; hint?: string }[] = [
  {
    key: "interests",
    label: "Causes / interests",
    placeholder: "e.g. cyber security, online safety, digital harm",
    hint: "Enter short keywords separated by commas. Avoid full sentences — short terms expand best.",
  },
  {
    key: "skills",
    label: "Skills",
    placeholder: "e.g. governance, finance, audit, risk, NED experience",
    hint: "Comma-separated. Professional skills a charity might be looking for — these drive the matcher's skill scoring.",
  },
  {
    key: "geography",
    label: "Locations they want roles",
    placeholder: "e.g. London or UK or London, Manchester, Edinburgh",
    hint: "Where the candidate wants to serve. Try a UK region (London, Manchester) or 'UK' for national.",
  },
];

// Task #180 — predefined role titles the researcher can tick to exclude.
// Stored as the canonical display string; ticked items + custom additions
// are submitted as the flat `avoid_role_titles` list (same shape backend
// already accepts — no API changes needed).
const PREDEFINED_AVOID_ROLES: string[] = [
  "Treasurer",
  "Chair",
  "Vice Chair",
  "Secretary",
  "Company Secretary",
  "Audit & Finance Committee",
  "Marketing",
  "Fundraising",
  "Accountant",
  "Honorary Treasurer",
  "Honorary Secretary",
  "Co-opted Trustee",
];

// Narrative sections (Motivation / Working style / Personal) were
// removed 19 May 2026 — researcher feedback (Jane Doe) was that those
// fields were consistently left blank. Keeping the data shape
// (empty `sections` array on save) for backward-compat with the
// API + the candidate detail page that still renders old
// candidates' sections.
const SECTION_HEADINGS: { key: string; heading: string; placeholder: string }[] = [];

function NewCandidateForm() {
  const router = useRouter();
  const [email, setEmail] = useState<string | null>(null);
  const [isAdmin, setIsAdmin] = useState<boolean>(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Identity
  const [name, setName] = useState("");
  // Task #179 — headline field removed from the form UI but state
  // preserved so we still submit an empty string on the POST. Backend
  // accepts an empty headline; existing candidates with legacy
  // headlines render unchanged via CandidateBrief.tsx.
  const headline = "";

  // Task #138 — org picker. Default from `?org=` query string so
  // clicking "+ New candidate" from inside an org pre-selects it.
  // Researcher can change it via the dropdown before submitting.
  const searchParams = useSearchParams();
  const initialOrgId = searchParams?.get("org") || "";
  const [organisationId, setOrganisationId] = useState<string>(initialOrgId);
  const [orgs, setOrgs] = useState<OrganisationSummary[]>([]);
  const [orgsLoaded, setOrgsLoaded] = useState(false);

  // Quick facts — keyed by FACT_LABELS[].key, value is the researcher's input
  const [facts, setFacts] = useState<Record<string, string>>(() =>
    Object.fromEntries(FACT_LABELS.map((f) => [f.key, ""])),
  );

  // Task #180 — Role titles to exclude: state is split into "predefined
  // ticked" + "custom additions" so the picker can render both shapes.
  // On submit we flatten them into a single list for avoid_role_titles.
  const [avoidPredefined, setAvoidPredefined] = useState<string[]>([]);
  const [avoidCustoms, setAvoidCustoms] = useState<string[]>([]);

  // Strict criteria — free-form researcher directives that Sonnet
  // treats as hard rules (added 20 May 2026 after researcher reported
  // out-of-county roles slipping through). Stored as a fact in
  // facts_json with the well-known label "Strict criteria"; the
  // backend's brief_format.py elevates that label to a STRICT
  // CRITERIA block at the top of the Sonnet prompt with explicit
  // "MUST score 0/10 if violated" framing. Researcher writes plain
  // English here — e.g. "Only roles in Essex, not Sussex."
  const [strictCriteria, setStrictCriteria] = useState("");

  // Narrative sections — keyed by SECTION_HEADINGS[].key
  const [sections, setSections] = useState<Record<string, string>>(() =>
    Object.fromEntries(SECTION_HEADINGS.map((s) => [s.key, ""])),
  );

  useEffect(() => {
    Promise.all([getCurrentUser(), listOrganisations()])
      .then(([u, list]) => {
        setEmail(u.email);
        setIsAdmin(Boolean(u.is_admin));
        // Every candidate belongs to a real organisation (3 Nov 2026).
        setOrgs(list.organisations.filter((o) => o.id !== "unassigned"));
        setOrgsLoaded(true);
      })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
        }
      });
  }, [router]);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      // Quick-facts → array of {label, value} (only non-empty rows).
      // Strict criteria is prepended FIRST so it sits at the top of
      // the candidate page's About panel AND so brief_format.py's
      // first-match-wins extractor picks it up cleanly.
      const factsPayload: { label: string; value: string }[] = [];
      if (strictCriteria.trim()) {
        factsPayload.push({
          label: "Strict criteria",
          value: strictCriteria.trim(),
        });
      }
      for (const { key, label } of FACT_LABELS) {
        const value = facts[key].trim();
        if (value) factsPayload.push({ label, value });
      }

      // Narrative sections → array of {heading, body} (only non-empty).
      const sectionsPayload = SECTION_HEADINGS
        .map(({ key, heading }) => ({ heading, body: sections[key].trim() }))
        .filter((s) => s.body);

      // Derive ALL matcher keyword fields from the natural-language
      // facts above. Each fact maps to a backend field exactly once:
      //   interests  → causes (charity universe filter + scoring)
      //   brings     → skill keywords (advertised scoring)
      //   lives      → geo near-home (small bonus + reachable list)
      //   travels_to → travel cities (reachable list)
      //   regions    → wider regions (reachable list + geo filter)
      //   avoid      → role titles to drop before scoring
      // Researcher never types these separately; the form below is
      // the single source of truth. (An "Advanced" override panel
      // can be added later if a power-user ever needs to fine-tune.)
      // Task #83/#84 (Eoin's instinct + late-night execution 19 May 2026):
      // form slimmed from 7 quick-facts to 4. Geography is a single
      // free-form list; we pass the same parsed list into all three
      // backend geo fields (near_home, travel_cities, reachable). The
      // matcher's pre-filter loses some near-vs-wider precision but
      // Sonnet does the real reasoning from the slim brief anyway.
      const interestsList = parseCsv(facts.interests || "");
      const skillsList = parseCsv(facts.skills || "");
      const geoList = parseCsv(facts.geography || "");
      // Task #180 — avoid list = predefined ticked + custom additions,
      // dedup + trim. Same flat string-list shape backend expects.
      const avoidList = Array.from(
        new Set(
          [...avoidPredefined, ...avoidCustoms]
            .map((s) => s.trim())
            .filter(Boolean),
        ),
      );

      const created = await createCandidate({
        name: name.trim(),
        headline: headline.trim(),
        facts: factsPayload,
        sections: sectionsPayload,
        organisation_id: organisationId,

        // Unadvertised pre-filter — derived from interests + geography
        filter_name_keywords: interestsList,
        filter_geo_keywords: geoList,

        // Advertised geography — single merged list goes into all
        // three buckets. The matcher dedups on intake.
        reachable_keywords: geoList,
        near_home_keywords: geoList,
        travel_city_keywords: geoList,

        // Advertised scoring — interests drives cause score, skills
        // drives skill score. Defaults still apply for labels/values.
        primary_cause_keywords: interestsList,
        skill_keywords: skillsList,

        avoid_role_titles: avoidList,
      });

      // Trigger the advertised matcher in the background so the
      // candidate page populates straight away.
      try {
        await triggerMatchRun(created.id, "advertised");
      } catch {
        // Swallow — researcher will see the empty state + retry button.
      }

      // ?tab=advertised — we just kicked off the advertised matcher
      // above, so land the researcher on the advertised tab where
      // they can watch the run progress. (Advertised is the default
      // tab anyway, but being explicit means the redirect doesn't
      // break if defaults ever change.)
      router.push(`/candidates/${encodeURIComponent(created.id)}?tab=advertised`);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? `${err.detail} (status ${err.status})`
          : err instanceof Error
            ? err.message
            : "Could not create candidate.",
      );
      setSubmitting(false);
    }
  }

  return (
    <>
      <Header email={email || undefined} isAdmin={isAdmin} />
      <main className="mx-auto max-w-[1320px] px-4 pb-16 pt-8 sm:px-6 lg:px-10">
        <nav aria-label="Breadcrumb" className="flex items-center gap-2 text-[13px] text-tu-slate">
          <Link href="/organisations" className="hover:text-tu-ink">Home</Link>
          <span aria-hidden="true">/</span>
          <span className="font-semibold text-tu-ink">New candidate</span>
        </nav>
        <h1 className="mt-3">Add a new candidate</h1>
        <p className="mt-2 text-sm text-tu-slate">
          Describe the candidate in plain English. The matcher reads
          everything below to score and rank trustee roles for them.
          Write naturally — synonyms and phrasing variations are fine.
        </p>

        {error ? (
          <div className="mt-4 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-800">
            <p className="font-medium">Could not create candidate</p>
            <p className="mt-1">{error}</p>
          </div>
        ) : null}

        <div className="mt-6 grid grid-cols-1 items-start gap-8 lg:grid-cols-[minmax(0,1fr)_340px]">
        <form onSubmit={handleSubmit} className="flex min-w-0 flex-col gap-6">
          {/* ============== 1. Who they are ============== */}
          <section className="card p-6 sm:p-7">
            <h2 className="m-0">1. Who they are</h2>
            <div className="mt-4 flex flex-col gap-4">
              {/* Task #138 — Organisation picker. Sits as the FIRST
                  field because researcher mental model is "which
                  cohort is this for?" before "what's their name?". */}
              <Field label="Organisation" required>
                <select
                  value={organisationId}
                  onChange={(e) => setOrganisationId(e.target.value)}
                  className={`${inputClass} bg-white`}
                  required
                >
                  <option value="" disabled>
                    {orgsLoaded ? "Choose an organisation…" : "Loading organisations…"}
                  </option>
                  {orgs.map((o) => (
                    <option key={o.id} value={o.id}>
                      {o.name}
                    </option>
                  ))}
                </select>
                {orgsLoaded && orgs.length === 0 ? (
                  <p className="mt-2 rounded-lg bg-tu-wash px-3 py-2 text-[13px] leading-5 text-tu-onWash">
                    Every candidate belongs to an organisation.{" "}
                    <Link href="/organisations?create=1" className="font-semibold underline underline-offset-2">
                      Create your first organisation
                    </Link>{" "}
                    first.
                  </p>
                ) : null}
              </Field>
              <Field label="Name" required>
                <input
                  type="text"
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  className={inputClass}
                  placeholder="e.g. Alex Smith"
                />
              </Field>
              {/* Task #179 — Headline field removed from the form (Jane Doe
                  doesn't want a separate "about them" / headline
                  paragraph). DB column + matcher prompt reference are
                  preserved; we just submit headline:"" for new
                  candidates. Existing candidates' headlines still render
                  on the detail page (CandidateBrief.tsx) when present. */}
            </div>
          </section>

          {/* ============== 2. About them ============== */}
          <section className="card p-6 sm:p-7">
            <h2 className="m-0">2. About them</h2>
            <p className="mt-1 text-sm text-tu-slate">
              The full picture Claude reads when evaluating roles. The
              more specific this is, the faster the matcher runs and
              the sharper the results. A broad brief like
              <em> &ldquo;arts&rdquo;</em> scans thousands of charities;
              a specific niche like <em>&ldquo;theatre, performing-arts
              education&rdquo;</em> scans hundreds. Cast as narrow a
              net as is honest to the candidate.
            </p>

            <h3 className="mt-4 text-sm font-medium">Quick facts</h3>
            <p className="mt-1 text-xs text-tu-slate">
              Short answers — appear at the top of the candidate page and
              drive the matcher behind the scenes. Comma-separated rows
              accept multiple values.
            </p>
            <div className="mt-3 flex flex-col gap-4">
              {FACT_LABELS.map(({ key, label, placeholder, hint }) => {
                // Task #179 — these are textareas now (3 rows, vertical
                // resize). Bigger fields make multi-keyword briefs easier
                // for Jane Doe to read while typing. Keyword preview still
                // shown because every field is comma-separated.
                const isCommaList = true;
                return (
                  <div
                    key={key}
                    className="grid grid-cols-1 gap-2 sm:grid-cols-[140px_1fr]"
                  >
                    <span className="pt-2 text-sm font-medium text-tu-ink">{label}</span>
                    <div>
                      <textarea
                        rows={3}
                        value={facts[key]}
                        onChange={(e) => setFacts({ ...facts, [key]: e.target.value })}
                        className={`${inputClass} w-full resize-y min-h-[80px]`}
                        placeholder={placeholder}
                      />
                      {hint ? (
                        <p className="mt-1 text-xs text-tu-slate">{hint}</p>
                      ) : null}
                      {isCommaList && facts[key] ? (
                        <KeywordPreview value={facts[key]} />
                      ) : null}
                    </div>
                  </div>
                );
              })}

              {/* Task #180 — Role titles to exclude as a multi-select
                  dropdown. Renders predefined ticks + custom chips.
                  Submitted as the flat avoid_role_titles list. */}
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-[140px_1fr]">
                <span className="pt-2 text-sm font-medium text-tu-ink">
                  Role titles to exclude
                </span>
                <div>
                  <RoleTitlesExclusionPicker
                    selected={avoidPredefined}
                    onChangeSelected={setAvoidPredefined}
                    customs={avoidCustoms}
                    onChangeCustoms={setAvoidCustoms}
                  />
                  <p className="mt-1 text-xs text-tu-slate">
                    Tick role titles to exclude; add custom ones below.
                    Any role whose title contains one of these terms is
                    dropped before the matcher reads it. For broader
                    exclusions use Strict criteria.
                  </p>
                </div>
              </div>
            </div>

            {/* ============== Strict criteria callout ==============
                Sits at the bottom of "About them" so the researcher
                sees it AFTER she's described the candidate. Visually
                distinct (amber accent) because Sonnet treats whatever
                lands here as a hard 0/10 rule — the styling matches
                the cognitive weight of the data. */}
            <div className="mt-6 rounded-lg border border-amber-200 bg-amber-50/60 p-5">
              <div className="flex items-baseline justify-between gap-3">
                <h3 className="text-sm font-semibold text-tu-ink">
                  Strict criteria
                </h3>
                <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-900">
                  Optional · hard rule
                </span>
              </div>
              <p className="mt-2 text-sm text-tu-slate">
                Hard rules the matcher must respect. Write them in
                plain English — the matcher reads this verbatim and
                scores any role that violates a rule <strong>0/10</strong>
                . Powerful but optional; leave blank if you don&rsquo;t
                have any.
              </p>
              <textarea
                value={strictCriteria}
                onChange={(e) => setStrictCriteria(e.target.value)}
                className={`${inputClass} mt-3 block w-full min-h-[110px] resize-y`}
                placeholder={
                  "Only roles in Essex, not anywhere else.\n" +
                  "Must be remote-friendly.\n" +
                  "No religious organisations."
                }
              />
              <p className="mt-2 text-xs text-tu-slate">
                Tip: one rule per line keeps the matcher precise.
              </p>
            </div>

          </section>

          {/* ============== Submit ============== */}
          <div className="flex items-center justify-end gap-3">
            <a href="/candidates" className="text-sm font-medium text-tu-slate hover:text-tu-ink">
              Cancel
            </a>
            <button
              type="submit"
              disabled={submitting}
              className="btn-primary"
            >
              {submitting ? "Creating + searching recruiter websites…" : "Create candidate"}
            </button>
          </div>
        </form>
        <BriefGuide />
        </div>
      </main>
    </>
  );
}

// --- Role-titles exclusion picker (task #180) ---
//
// Inline component so the markup stays close to where it's used. Two
// pieces of state are passed in from the parent (predefined ticks +
// custom additions) and the picker just renders + edits them. On
// submit the parent flattens both into the avoid_role_titles list.

interface RoleTitlesExclusionPickerProps {
  selected: string[];
  onChangeSelected: (next: string[]) => void;
  customs: string[];
  onChangeCustoms: (next: string[]) => void;
}

function RoleTitlesExclusionPicker({
  selected,
  onChangeSelected,
  customs,
  onChangeCustoms,
}: RoleTitlesExclusionPickerProps) {
  const [open, setOpen] = useState(false);
  const [customDraft, setCustomDraft] = useState("");

  const allExclusions = [...selected, ...customs];

  function toggle(role: string) {
    if (selected.includes(role)) {
      onChangeSelected(selected.filter((r) => r !== role));
    } else {
      onChangeSelected([...selected, role]);
    }
  }

  function addCustom() {
    const trimmed = customDraft.trim();
    if (!trimmed) return;
    if (
      PREDEFINED_AVOID_ROLES.some(
        (r) => r.toLowerCase() === trimmed.toLowerCase(),
      )
    ) {
      // If they typed a predefined value, just tick it instead of dupe.
      if (!selected.includes(trimmed)) onChangeSelected([...selected, trimmed]);
    } else if (
      !customs.some((c) => c.toLowerCase() === trimmed.toLowerCase())
    ) {
      onChangeCustoms([...customs, trimmed]);
    }
    setCustomDraft("");
  }

  function removeCustom(c: string) {
    onChangeCustoms(customs.filter((x) => x !== c));
  }

  const summary =
    allExclusions.length === 0
      ? "None excluded"
      : `${allExclusions.length} excluded · ${allExclusions
          .slice(0, 3)
          .join(", ")}${allExclusions.length > 3 ? " …" : ""}`;

  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className={`${inputClass} flex w-full items-center justify-between text-left`}
      >
        <span className={allExclusions.length === 0 ? "text-tu-slate" : ""}>
          {summary}
        </span>
        <span className="ml-2 text-tu-slate">{open ? "▲" : "▼"}</span>
      </button>

      {open ? (
        <div className="mt-2 rounded-md border border-tu-line bg-white p-3">
          {customs.length > 0 ? (
            <div className="mb-3 flex flex-wrap gap-2">
              {customs.map((c) => (
                <span
                  key={c}
                  className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-xs text-amber-900"
                >
                  {c}
                  <button
                    type="button"
                    onClick={() => removeCustom(c)}
                    className="text-amber-700 hover:text-amber-900"
                    aria-label={`Remove ${c}`}
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>
          ) : null}

          <ul className="grid grid-cols-1 gap-1 sm:grid-cols-2">
            {PREDEFINED_AVOID_ROLES.map((role) => (
              <li key={role}>
                <label className="flex cursor-pointer items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={selected.includes(role)}
                    onChange={() => toggle(role)}
                    className="h-4 w-4 rounded border-tu-line accent-tu-ink"
                  />
                  <span>{role}</span>
                </label>
              </li>
            ))}
          </ul>

          <div className="mt-3 flex items-center gap-2">
            <input
              type="text"
              value={customDraft}
              onChange={(e) => setCustomDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  addCustom();
                }
              }}
              className={`${inputClass} flex-1`}
              placeholder="Add custom (e.g. Patron, Ambassador)"
            />
            <button
              type="button"
              onClick={addCustom}
              className="btn-secondary"
            >
              + Add
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}


// --- Form primitives ---

const inputClass =
  "rounded-md border border-tu-lineStrong bg-white px-3 py-2.5 text-[15px] leading-[22px] text-tu-ink transition-colors hover:border-tu-ink";

interface FieldProps {
  label: string;
  hint?: string;
  required?: boolean;
  children: React.ReactNode;
}

function Field({ label, hint, required, children }: FieldProps) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-sm font-medium text-tu-ink">
        {label}
        {required ? <span className="text-red-600"> *</span> : null}
      </span>
      {children}
      {hint ? <span className="text-xs text-tu-slate">{hint}</span> : null}
    </label>
  );
}

// Next.js 15 prerender requires components using useSearchParams()
// to be wrapped in a Suspense boundary so the static-prerender step
// can bail out and let the client hydrate. Same pattern as /verify.
export default function NewCandidatePage() {
  return (
    <Suspense
      fallback={
        <main className="flex min-h-screen items-center justify-center">
          <p className="text-tu-slate">Loading…</p>
        </main>
      }
    >
      <NewCandidateForm />
    </Suspense>
  );
}
