// "About <candidate>" panel for the matches page.
//
// Sits between the page title and the filter pills, gives reviewers
// (TU stakeholders, returning researchers) the why-these-matches
// context up-front. Always-visible summary of headline + facts;
// expandable formal-brief sections.
//
// M1.0 had Robin's brief hardcoded inside this file. M1.1 moves
// the data to the backend (`GET /api/candidates/{id}`) so adding a
// new candidate is a database insert, not a frontend deploy.

"use client";

import { useEffect, useState } from "react";

import { ApiError, getCandidateBrief } from "@/lib/api";
import type { CandidateBriefData } from "@/lib/types";

interface CandidateBriefProps {
  candidateId: string;
}

export default function CandidateBrief({ candidateId }: CandidateBriefProps) {
  const [brief, setBrief] = useState<CandidateBriefData | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getCandidateBrief(candidateId)
      .then((data) => {
        if (!cancelled) setBrief(data);
      })
      .catch((err: unknown) => {
        // 404 means "no brief for this candidate yet" — silently hide
        // the panel rather than nag the user. Anything else is a real
        // error and we want it visible (auth, server down, etc.) so
        // the researcher knows the rest of the page might be off.
        if (err instanceof ApiError && err.status === 404) {
          if (!cancelled) setBrief(null);
          return;
        }
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Could not load brief.");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [candidateId]);

  if (error) {
    return (
      <aside className="rounded-card border border-red-200 bg-red-50 p-4 text-sm text-red-800">
        Couldn&rsquo;t load the candidate brief: {error}
      </aside>
    );
  }

  if (!brief) {
    // Loading or 404: render nothing. The matches load independently.
    return null;
  }

  const hasHeadline = Boolean(brief.headline && brief.headline.trim());
  const isStrict = (label: string) =>
    /strict|criteria|hard rules|must-haves|deal-breakers/i.test(label);
  const isChipList = (label: string) =>
    /cause|interest|exclude|avoid|role titles/i.test(label);
  const strict = brief.facts.filter((f) => isStrict(f.label) && f.value.trim());
  const facts = brief.facts.filter((f) => !isStrict(f.label) && f.value.trim());
  const splitList = (v: string) =>
    v.split(/[,;\n]+/).map((x) => x.trim()).filter(Boolean);

  return (
    <aside className="card flex flex-col gap-5 p-6" aria-labelledby="brief-heading">
      <div className="flex items-center justify-between gap-3">
        <h2 id="brief-heading" className="text-xl">Brief</h2>
        <a
          href={`/candidates/${encodeURIComponent(candidateId)}/edit`}
          className="text-[13px] font-semibold text-tu-ink underline-offset-4 hover:underline"
        >
          Edit
        </a>
      </div>

      {hasHeadline ? (
        <p className="m-0 text-sm leading-[22px] text-tu-ink">{brief.headline}</p>
      ) : null}

      {facts.map((f) => (
        <div key={f.label} className="flex flex-col gap-2">
          <p className="eyebrow m-0">{f.label}</p>
          {isChipList(f.label) && splitList(f.value).length > 1 ? (
            <div className="flex flex-wrap gap-1.5">
              {splitList(f.value).map((v) => (
                <span key={v} className={/exclude|avoid/i.test(f.label) ? "chip border border-tu-line bg-transparent" : "chip"}>
                  {v}
                </span>
              ))}
            </div>
          ) : (
            <p className="m-0 whitespace-pre-line text-sm leading-[22px] text-tu-ink">{f.value}</p>
          )}
        </div>
      ))}

      {strict.map((f) => (
        <div key={f.label} className="flex flex-col gap-1 rounded-[10px] bg-tu-wash px-4 py-3 text-tu-onWash">
          <p className="m-0 text-[11px] font-semibold uppercase leading-4 tracking-[0.08em]">Strict criteria</p>
          <p className="m-0 whitespace-pre-line text-sm leading-[22px]">{f.value}</p>
        </div>
      ))}
    </aside>
  );
}
