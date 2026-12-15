// Shared helpers for the keyword text inputs on the candidate
// new/edit forms.
//
// The same logic was previously inlined in both pages; centralising
// it means the parser and the visible preview stay in sync (one
// source of truth for "what does the matcher actually receive").

import React from "react";

// Researcher-typed keyword string → cleaned array. Splits on
// commas, semicolons, and newlines — but NOT plain spaces, because
// "open data" / "performing arts" / "young people" are legitimate
// multi-word keywords.
//
// Real bug this fixes: a researcher typed "wildlife, animals
// cybersecurity" (comma between the first two, space between the
// second and third). The old comma-only parser produced
// ["wildlife", "animals cybersecurity"] — turning the third keyword
// into a two-word phrase regex (`animals\s+cybersecurity`) that
// matched nothing. The pill preview underneath the input now
// surfaces this immediately.
export function parseKeywords(value: string): string[] {
  return value
    .split(/[,;\n]/)
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
}

// Tiny wrapper component — renders the parsed keywords as a row of
// small grey pills directly under the input. The visual feedback
// is what actually catches researcher typos: as soon as they see
// "animals cybersecurity" rendered as a single big pill, they
// notice the missing comma and fix it.
//
// Empty string → renders nothing (no clutter on a fresh form).
export function KeywordPreview({
  value,
  emptyHint,
}: {
  value: string;
  // Optional hint to render when the input is empty (e.g.
  // "Add comma-separated keywords above"). Omit for a clean
  // no-op when empty.
  emptyHint?: string;
}) {
  const keywords = parseKeywords(value);
  if (keywords.length === 0) {
    if (!emptyHint) return null;
    return (
      <p className="mt-1 text-[11px] italic text-tu-slate">{emptyHint}</p>
    );
  }
  return (
    <div className="mt-1 flex flex-wrap gap-1" aria-live="polite">
      <span className="text-[11px] uppercase tracking-wide text-tu-slate">
        Parsed:
      </span>
      {keywords.map((kw, i) => (
        <span
          key={`${kw}-${i}`}
          className="rounded-full border border-tu-line bg-tu-mist px-2 py-0.5 text-[11px] text-tu-ink"
          title={kw.includes(" ") ? `Multi-word phrase: "${kw}"` : kw}
        >
          {kw}
        </span>
      ))}
    </div>
  );
}
