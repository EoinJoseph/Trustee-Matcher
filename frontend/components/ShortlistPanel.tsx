"use client";

import { useState } from "react";

import { shortlistAsText, useShortlist } from "@/lib/shortlist";

/** Side panel on the candidate page: the roles chosen to put forward. */
export default function ShortlistPanel({ candidateName }: { candidateName: string }) {
  const sl = useShortlist();
  const [copied, setCopied] = useState<"ok" | "fail" | null>(null);
  if (!sl) return null;
  const { items } = sl;

  async function copy() {
    try {
      await navigator.clipboard.writeText(shortlistAsText(candidateName, items));
      setCopied("ok");
    } catch {
      setCopied("fail");
    }
    setTimeout(() => setCopied(null), 2500);
  }

  const first = candidateName.split(" ")[0] || candidateName;

  return (
    <section className="card flex flex-col gap-4 p-6" aria-labelledby="shortlist-heading">
      <div className="flex items-center justify-between gap-3">
        <h2 id="shortlist-heading" className="text-xl">Shortlist</h2>
        <span className={items.length ? "chip-brand" : "chip"}>
          {items.length} {items.length === 1 ? "role" : "roles"}
        </span>
      </div>

      {items.length === 0 ? (
        <p className="m-0 rounded-[10px] bg-tu-sunken px-4 py-3 text-sm leading-[22px] text-tu-slate">
          Star a match with <span className="font-semibold text-tu-ink">Shortlist</span> to
          build the list you&rsquo;ll put forward to {first}.
        </p>
      ) : (
        <ol className="m-0 flex list-none flex-col gap-3 p-0">
          {items.map((i) => (
            <li key={`${i.match_type}::${i.match_key}`} className="group flex animate-fade-up items-start justify-between gap-3">
              <span className="min-w-0 text-sm leading-5">
                {i.url ? (
                  <a href={i.url} target="_blank" rel="noopener noreferrer" className="font-semibold text-tu-ink hover:underline">
                    {i.title}
                  </a>
                ) : (
                  <span className="font-semibold">{i.title}</span>
                )}
                {i.organisation ? <span className="block truncate text-tu-slate">{i.organisation}</span> : null}
              </span>
              <span className="flex shrink-0 items-center gap-1">
                {i.score !== null ? <span className="data text-tu-ink">{i.score * 10}%</span> : null}
                <button
                  type="button"
                  onClick={() => sl.remove(i.match_key, i.match_type)}
                  className="rounded p-1 text-tu-subtle opacity-60 transition hover:bg-tu-sunken hover:text-tu-ink group-hover:opacity-100"
                  aria-label={`Remove ${i.title} from the shortlist`}
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true" className="h-4 w-4 fill-none stroke-current stroke-[1.75]">
                    <path d="M18 6 6 18M6 6l12 12" strokeLinecap="round" />
                  </svg>
                </button>
              </span>
            </li>
          ))}
        </ol>
      )}

      {items.length > 0 ? (
        <button type="button" onClick={copy} className="btn-secondary w-full" aria-live="polite">
          <svg viewBox="0 0 24 24" aria-hidden="true" className="h-4 w-4 fill-none stroke-current stroke-[1.75]">
            <rect x="8" y="8" width="14" height="14" rx="2" />
            <path d="M4 16V4a2 2 0 0 1 2-2h12" />
          </svg>
          {copied === "ok"
            ? "Copied. Paste it into your email"
            : copied === "fail"
              ? "Couldn't copy. Select the list instead"
              : `Copy for an email to ${first}`}
        </button>
      ) : null}
      {sl.error ? <p className="m-0 text-[13px] text-tu-danger">{sl.error}</p> : null}
    </section>
  );
}
