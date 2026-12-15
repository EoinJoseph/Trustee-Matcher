// Candidate edit form — simplified researcher-facing version.
//
// Shape mirrors the new-candidate form (see ../new/page.tsx for the
// design rationale). The two pages share the same 4-section / ~10-field
// natural-language model. The only differences here:
//   - Pre-populates from the existing candidate brief on mount.
//   - Submits via PUT rather than POST.
//   - Shows a "re-score now?" prompt after saving rather than
//     auto-redirecting, because most edits change what the matcher
//     would return.

"use client";

import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import BriefGuide from "@/components/BriefGuide";
import Header from "@/components/Header";
import {
  ApiError,
  getCandidateBrief,
  getCurrentUser,
  triggerMatchRun,
  updateCandidate,
} from "@/lib/api";
import { KeywordPreview, parseKeywords } from "@/lib/keywordInput";
import type { CandidateBriefData } from "@/lib/types";

const parseCsv = parseKeywords;

// Same fixed labels as the new-candidate form. Keep these aligned —
// candidates created via the new form populate cleanly into the
// edit form because the labels round-trip exactly. See new/page.tsx
// for design rationale on the 7-fact single-source-of-truth shape.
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

// Task #180 — predefined role-title options for the exclusion picker.
// Order matches new/page.tsx so the two forms feel identical.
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

// Legacy → slim mapping. Old candidates have facts with the OLD 7
// labels; on load we concatenate them into the new 4 slim fields so
// the researcher sees their existing data populated. On save, only
// the new 4 labels are written, so the first edit migrates a
// candidate's facts_json to the slim shape permanently.
const LEGACY_LABEL_MAP: Record<string, string> = {
  // OLD label (lowercase) → NEW key in FACT_LABELS
  "looking for": "interests",
  "interests / causes": "interests",
  "interests/causes": "interests",
  "brings": "skills",
  "lives in": "geography",
  "will travel to": "geography",
  "wider regions": "geography",
  // 20 May 2026 — "Where they can attend" renamed to
  // "Locations they want roles"; route existing candidates' data
  // into the new slot transparently.
  "where they can attend": "geography",
  "avoid": "avoid",
  // 20 May 2026 — "Avoid" renamed to "Role titles to exclude".
  // Pre-rename data lives under the "Avoid" key; the direct-match
  // loop above will catch new-label entries, this catches old ones.
  "role titles to exclude": "avoid",
};

// Narrative sections (Motivation / Working style / Personal) were
// removed 19 May 2026 — researcher feedback that those fields
// were consistently left blank. Existing candidates' section data
// stays in sections_json and renders on the candidate detail page;
// editing just doesn't surface them anymore.
const SECTION_HEADINGS: { key: string; heading: string; placeholder: string }[] = [];

// Inverse of the backend's `_kw_list_to_regex` — extract the
// original keyword list from a compiled `\b(?:foo|bar|...)\b`
// pattern. The empty-list sentinel `$.^` returns "". Multi-word
// keywords use `\s+` or `[\s-]*` between words; we substitute
// back to a single space.
function extractKeywords(pattern: string | undefined): string {
  if (!pattern) return "";
  if (pattern === "$.^") return "";
  const match = pattern.match(/^\\b\(\?:(.+?)\)\\b$/);
  if (!match) return "";
  return match[1]
    .split("|")
    .map((s) => s.replace(/\\s\+/g, " ").replace(/\[\\s-\]\*/g, " "))
    .join(", ");
}

interface MatcherProfile {
  avoid_role_titles?: string[];
  matcher?: {
    shortlist_filter?: {
      name_keywords?: string;
      geo_keywords?: string;
    };
    geography?: {
      reachable?: string;
      near_home?: string;
      travel_cities?: string;
    };
    scoring?: {
      primary_cause?: { pattern?: string };
      secondary_cause?: { pattern?: string };
      focus_area?: { pattern?: string };
      skill_keywords?: { pattern?: string };
    };
  };
}

export default function EditCandidatePage() {
  const router = useRouter();
  const params = useParams();
  const candidateId = decodeURIComponent(params.candidateId as string);

  const [email, setEmail] = useState<string | null>(null);
  const [isAdmin, setIsAdmin] = useState<boolean>(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [unknownCandidate, setUnknownCandidate] = useState(false);
  const [showRerunPrompt, setShowRerunPrompt] = useState(false);
  const [triggeringRerun, setTriggeringRerun] = useState(false);

  // Identity
  const [name, setName] = useState("");
  const [headline, setHeadline] = useState("");

  // Quick facts + narrative sections, keyed by stable slug.
  const [facts, setFacts] = useState<Record<string, string>>(() =>
    Object.fromEntries(FACT_LABELS.map((f) => [f.key, ""])),
  );
  const [sections, setSections] = useState<Record<string, string>>(() =>
    Object.fromEntries(SECTION_HEADINGS.map((s) => [s.key, ""])),
  );

  // Task #180 — Role titles to exclude split into "predefined ticked"
  // + "custom additions". On load we split the candidate's existing
  // avoid_role_titles into these two buckets (predefined values are
  // those matching PREDEFINED_AVOID_ROLES case-insensitively; the rest
  // are custom). On save we flatten back into a single string list.
  const [avoidPredefined, setAvoidPredefined] = useState<string[]>([]);
  const [avoidCustoms, setAvoidCustoms] = useState<string[]>([]);

  // Strict criteria — mirrors new/page.tsx (added 20 May 2026).
  // Stored as a fact with the well-known label "Strict criteria";
  // backend's brief_format.py elevates it to a STRICT CRITERIA
  // block at the top of the Sonnet prompt with hard-rule framing.
  const [strictCriteria, setStrictCriteria] = useState("");
  // Preserves narrative content the researcher created BEFORE the
  // 19 May 2026 form slim that removed the narrative inputs. On save
  // we re-emit this verbatim so we don't silently wipe Robin's
  // Motivation / Working style / Personal paragraphs.
  const [originalSections, setOriginalSections] = useState<
    { heading: string; body: string }[]
  >([]);

  // Initial load — current user + candidate's existing data.
  useEffect(() => {
    Promise.all([getCurrentUser(), getCandidateBrief(candidateId)])
      .then(([u, brief]: [{ email: string; is_admin?: boolean }, CandidateBriefData]) => {
        setEmail(u.email);
        setIsAdmin(Boolean(u.is_admin));
        setName(brief.name);
        setHeadline(brief.headline);

        // Map existing facts into our fixed slots by case-insensitive
        // label match. Any fact with a label outside the fixed five
        // gets silently dropped on next save — fine for our seeded
        // candidates (Robin / Casey use these exact labels) and a
        // small migration cost for any test candidates with custom
        // labels.
        const factsMap = Object.fromEntries(
          FACT_LABELS.map((f) => [f.key, ""]),
        );
        // Two-pass: first try a direct (new-label) match, then a
        // legacy-label match. Same fact field can collect values from
        // multiple old labels via comma concatenation (e.g. the old
        // separate "Lives in" + "Will travel to" + "Wider regions"
        // all merge into the new single "Where they can attend").
        // Strict-criteria synonyms recognised by the backend. Mirror
        // here so we route those fact values into the dedicated
        // textarea state instead of letting them get silently dropped
        // as an unmatched label.
        const STRICT_LABELS = new Set([
          "strict criteria", "must / must not", "must-haves",
          "must haves", "hard rules", "researcher requirements",
        ]);
        for (const f of brief.facts) {
          const labelLower = f.label.toLowerCase();
          if (STRICT_LABELS.has(labelLower)) {
            setStrictCriteria(f.value);
            continue;
          }
          const directSlot = FACT_LABELS.find(
            (s) => s.label.toLowerCase() === labelLower,
          );
          if (directSlot) {
            factsMap[directSlot.key] = f.value;
            continue;
          }
          const legacyKey = LEGACY_LABEL_MAP[labelLower];
          if (legacyKey && f.value) {
            const existing = factsMap[legacyKey];
            factsMap[legacyKey] = existing
              ? `${existing}, ${f.value}`
              : f.value;
          }
        }
        setFacts(factsMap);

        const sectionsMap = Object.fromEntries(
          SECTION_HEADINGS.map((s) => [s.key, ""]),
        );
        for (const s of brief.sections) {
          const slot = SECTION_HEADINGS.find(
            (sl) => sl.heading.toLowerCase() === s.heading.toLowerCase(),
          );
          if (slot) sectionsMap[slot.key] = s.body;
        }
        setSections(sectionsMap);
        // 19 May 2026 — narrative sections were dropped from the form,
        // but candidates created before that have content in
        // `brief.sections` that we don't want to silently overwrite on
        // save. Stash the original payload so handleSubmit can pass
        // it through verbatim when SECTION_HEADINGS is empty.
        setOriginalSections(brief.sections || []);

        // Migration shim: candidates created on the OLD form had data
        // in the matcher profile's keyword slots (separate causes /
        // skills / livesArea / serveRegions / travelCities / avoidTitles
        // fields). The NEW form keeps all of that in `facts` instead.
        //
        // So if any of the new facts are empty BUT the corresponding
        // matcher profile slot has data, migrate the keywords back
        // into the facts. Researcher sees their old data in the new
        // form, can edit, and on save we re-derive cleanly.
        const profile = brief.matcher_profile as MatcherProfile | null;
        if (profile) {
          const m = profile.matcher;
          // Same precedence as the old form: primary_cause wins over
          // shortlist_filter.name_keywords (they were usually identical
          // anyway).
          const legacyInterests =
            extractKeywords(m?.scoring?.primary_cause?.pattern) ||
            extractKeywords(m?.shortlist_filter?.name_keywords);
          const legacyBrings = extractKeywords(m?.scoring?.skill_keywords?.pattern);
          const legacyLives = extractKeywords(m?.geography?.near_home);
          const legacyTravels = extractKeywords(m?.geography?.travel_cities);
          // Wider regions = whatever's in `reachable` that isn't already
          // in near_home or travel_cities (best-effort split — researcher
          // can edit either side).
          const reachableAll = extractKeywords(m?.geography?.reachable);
          const nearHomeKw = parseCsv(legacyLives);
          const travelKw = parseCsv(legacyTravels);
          const reachableExtras = parseCsv(reachableAll).filter(
            (k) => !nearHomeKw.includes(k) && !travelKw.includes(k),
          );
          const legacyRegions = reachableExtras.join(", ");
          const legacyAvoid = (profile.avoid_role_titles || []).join(", ");

          // Only fill from legacy if the new fact is empty. Means a
          // candidate that's been edited on the new form (and has
          // explicit facts.interests etc) won't get clobbered.
          // Map the matcher-profile keyword slots into the new 4
          // slim fields. Geography fields all merge into the single
          // "geography" key — concatenate so nothing is lost.
          if (!factsMap.interests && legacyInterests) factsMap.interests = legacyInterests;
          if (!factsMap.skills && legacyBrings) factsMap.skills = legacyBrings;
          const geoBits = [legacyLives, legacyTravels, legacyRegions].filter(Boolean);
          if (!factsMap.geography && geoBits.length > 0) {
            factsMap.geography = geoBits.join(", ");
          }
          if (!factsMap.avoid && legacyAvoid) factsMap.avoid = legacyAvoid;
          setFacts({ ...factsMap });
        }

        // Task #180 — populate the exclusion picker. Prefer the
        // structured avoid_role_titles list from the matcher profile;
        // fall back to comma-splitting the (legacy) facts.avoid string.
        const profileForAvoid = brief.matcher_profile as MatcherProfile | null;
        const rawAvoid: string[] = profileForAvoid?.avoid_role_titles
          ? [...profileForAvoid.avoid_role_titles]
          : parseCsv(factsMap.avoid || "");
        const predef: string[] = [];
        const custom: string[] = [];
        for (const item of rawAvoid) {
          const trimmed = item.trim();
          if (!trimmed) continue;
          const matchPredef = PREDEFINED_AVOID_ROLES.find(
            (p) => p.toLowerCase() === trimmed.toLowerCase(),
          );
          if (matchPredef) {
            if (!predef.includes(matchPredef)) predef.push(matchPredef);
          } else if (!custom.some((c) => c.toLowerCase() === trimmed.toLowerCase())) {
            custom.push(trimmed);
          }
        }
        setAvoidPredefined(predef);
        setAvoidCustoms(custom);

        setLoading(false);
      })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        if (err instanceof ApiError && err.status === 404) {
          setUnknownCandidate(true);
        } else {
          setError(
            err instanceof Error ? err.message : "Could not load candidate.",
          );
        }
        setLoading(false);
      });
  }, [candidateId, router]);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      // Quick-facts → array of {label, value} (only non-empty rows).
      // Strict criteria is prepended so it sits first in facts_json
      // and brief_format.py's first-match-wins extractor picks it
      // up cleanly. Empty strict-criteria text means the fact row
      // is omitted entirely (won't render a blank section on the
      // candidate page or in the Sonnet prompt).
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
      // If the form has any narrative inputs left, derive sectionsPayload
      // from them. Otherwise pass through the original sections we
      // preserved at load time so we don't silently wipe pre-19-May
      // narrative content.
      const sectionsPayload = SECTION_HEADINGS.length > 0
        ? SECTION_HEADINGS
            .map(({ key, heading }) => ({ heading, body: sections[key].trim() }))
            .filter((s) => s.body)
        : originalSections;

      // Derive all matcher keyword fields from the facts, exactly
      // the same mapping as the new-candidate form. Single source of
      // truth — the facts above ARE the matcher config.
      // Slim form derivation (#83/#84) — same shape as new/page.tsx.
      // Single geography field gets dumped into all three backend
      // geo buckets (near_home, travel_cities, reachable). Matcher
      // dedups on intake.
      const interestsList = parseCsv(facts.interests || "");
      const skillsList = parseCsv(facts.skills || "");
      const geoList = parseCsv(facts.geography || "");
      // Task #180 — avoid list = predefined ticked + custom additions.
      const avoidList = Array.from(
        new Set(
          [...avoidPredefined, ...avoidCustoms]
            .map((s) => s.trim())
            .filter(Boolean),
        ),
      );

      await updateCandidate(candidateId, {
        name: name.trim(),
        headline: headline.trim(),
        facts: factsPayload,
        sections: sectionsPayload,
        filter_name_keywords: interestsList,
        filter_geo_keywords: geoList,
        reachable_keywords: geoList,
        near_home_keywords: geoList,
        travel_city_keywords: geoList,
        primary_cause_keywords: interestsList,
        skill_keywords: skillsList,
        avoid_role_titles: avoidList,
      });

      // Show the re-run prompt rather than redirect immediately —
      // most edits change what the matcher would return.
      setShowRerunPrompt(true);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? `${err.detail} (status ${err.status})`
          : err instanceof Error
            ? err.message
            : "Could not update candidate.",
      );
      setSubmitting(false);
    }
  }

  async function handleRerunYes() {
    setTriggeringRerun(true);
    try {
      await triggerMatchRun(candidateId, "advertised");
    } catch {
      // Even if the trigger fails, redirect — the candidate page
      // will surface any error from a subsequent status fetch.
    }

    // Redirect to the candidate page immediately. The candidate page's
    // mount-time rejoin pattern (useEffect that checks for in-flight
    // runs) detects the freshly-started run and shows the live
    // progress bar. No need to poll here — we'd just be hiding the
    // progress UI behind a "Re-scoring…" button for up to 30 seconds,
    // and with the semantic ranker live a real advertised run can
    // take 5-15 minutes, well past any sane poll cap.
    //
    // ?tab=advertised — the user just clicked "re-score advertised",
    // so land them on the advertised tab where they can watch the
    // run progress. Without this, they'd land on whatever the
    // default tab is and have to switch manually, which broke the
    // "logical next step" expectation Eoin flagged.
    router.push(`/candidates/${encodeURIComponent(candidateId)}?tab=advertised`);
  }

  function handleRerunNo() {
    // No re-score, just back to the candidate. Advertised is the
    // default tab so no explicit query param needed.
    router.push(`/candidates/${encodeURIComponent(candidateId)}`);
  }

  if (loading) {
    return (
      <main className="flex min-h-screen items-center justify-center">
        <p className="text-tu-slate">Loading…</p>
      </main>
    );
  }

  if (unknownCandidate) {
    return (
      <>
        <Header email={email || undefined} isAdmin={isAdmin} />
        <main className="mx-auto max-w-3xl px-4 pb-16 pt-8 sm:px-6 lg:px-8">
          <div className="rounded-lg border border-red-200 bg-red-50 p-6 text-sm text-red-800">
            <p className="font-medium">Unknown candidate</p>
            <p className="mt-1">
              We couldn&rsquo;t find a candidate with the id{" "}
              <code className="rounded bg-white px-1 py-0.5">{candidateId}</code>.
              They may have been deleted.
            </p>
            <a
              href="/candidates"
              className="mt-3 inline-block text-tu-slate underline hover:text-tu-ink"
            >
              ← Back to candidates
            </a>
          </div>
        </main>
      </>
    );
  }

  if (showRerunPrompt) {
    return (
      <>
        <Header email={email || undefined} isAdmin={isAdmin} />
        <main className="mx-auto max-w-3xl px-4 py-12 sm:px-6 lg:px-8">
          <div className="card p-6">
            <h1 className="text-xl">Saved.</h1>
            <p className="mt-2 text-sm text-tu-slate">
              Re-score recruiter website matches now? Takes a couple of seconds, no
              API spend. (Source data isn&rsquo;t re-scraped — we only re-rank
              against what we already have.)
            </p>
            <div className="mt-4 flex items-center gap-3">
              <button
                type="button"
                onClick={handleRerunYes}
                disabled={triggeringRerun}
                className="btn-primary"
              >
                {triggeringRerun ? "Re-scoring…" : "Yes, re-score now"}
              </button>
              <button
                type="button"
                onClick={handleRerunNo}
                disabled={triggeringRerun}
                className="text-sm font-medium text-tu-slate hover:text-tu-ink disabled:opacity-50"
              >
                No, take me back
              </button>
            </div>
          </div>
        </main>
      </>
    );
  }

  return (
    <>
      <Header email={email || undefined} isAdmin={isAdmin} />
      <main className="mx-auto max-w-[1320px] px-4 pb-16 pt-8 sm:px-6 lg:px-10">
        <nav aria-label="Breadcrumb" className="flex items-center gap-2 text-[13px] text-tu-slate">
          <a href="/organisations" className="hover:text-tu-ink">Home</a>
          <span aria-hidden="true">/</span>
          <a href={`/candidates/${encodeURIComponent(candidateId)}`} className="hover:text-tu-ink">
            {name || "Candidate"}
          </a>
          <span aria-hidden="true">/</span>
          <span className="font-semibold text-tu-ink">Edit</span>
        </nav>
        <h1 className="mt-3">Edit candidate</h1>
        <p className="mt-2 text-sm text-tu-slate">
          Updating any field below will affect what the matcher returns next.
          After saving you&rsquo;ll be asked whether to re-score now.
        </p>

        {error ? (
          <div className="mt-4 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-800">
            <p className="font-medium">Could not save changes</p>
            <p className="mt-1">{error}</p>
          </div>
        ) : null}

        <div className="mt-6 grid grid-cols-1 items-start gap-8 lg:grid-cols-[minmax(0,1fr)_340px]">
        <form onSubmit={handleSubmit} className="flex min-w-0 flex-col gap-6">
          {/* ============== 1. Who they are ============== */}
          <section className="card p-6 sm:p-7">
            <h2 className="m-0">1. Who they are</h2>
            <div className="mt-4 flex flex-col gap-4">
              <Field label="Name" required>
                <input
                  type="text"
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  className={inputClass}
                />
              </Field>
              {/* Task #179 — Headline field UI removed. State preserved
                  so existing candidates' headlines round-trip back to
                  the backend untouched on save (no silent wipe). New
                  candidates with no headline simply post an empty
                  string. */}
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
              education&rdquo;</em> scans hundreds.
            </p>

            <h3 className="mt-4 text-sm font-medium">Quick facts</h3>
            <p className="mt-1 text-xs text-tu-slate">
              Short answers — appear at the top of the candidate page and
              drive the matcher behind the scenes. Comma-separated rows
              accept multiple values.
            </p>
            <div className="mt-3 flex flex-col gap-4">
              {FACT_LABELS.map(({ key, label, placeholder, hint }) => {
                // Task #179 — textareas (3 rows, vertical resize) so
                // longer comma-separated briefs are readable while typing.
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

              {/* Task #180 — Role titles to exclude as a multi-select. */}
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
                distinct (amber accent + left rule) because Sonnet
                treats whatever lands here as a hard 0/10 rule — the
                styling matches the cognitive weight of the data. */}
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
            <a
              href={`/candidates/${encodeURIComponent(candidateId)}`}
              className="text-sm font-medium text-tu-slate hover:text-tu-ink"
            >
              Cancel
            </a>
            <button
              type="submit"
              disabled={submitting}
              className="btn-primary"
            >
              {submitting ? "Saving…" : "Save changes"}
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
// Inline copy of the same picker used on /candidates/new/page.tsx.
// Lives here rather than in a shared component file because the two
// forms are the only consumers and keeping the markup close to its
// caller makes future edits obvious. If a third form ever needs it,
// promote this to components/RoleTitlesExclusionPicker.tsx.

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
