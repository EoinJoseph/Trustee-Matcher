// Search bar + pagination shell for the matches list.
//
// Pure UI helper — owns no state of its own; the parent owns
// `searchQuery` and `currentPage` so it can reset them on
// candidate change, on refresh, etc.
//
// Why client-side pagination + filter rather than server-side:
// the matches API returns the whole list (typically 50-200 rows)
// in one response. Network round-trip per page would just add
// latency to a researcher who's flicking through. The only
// cost is rendering all items into a list and hiding most —
// trivial at this volume.
//
// Search scope is up to the parent (different fields matter on
// advertised vs unadvertised); this component just shows the
// input and reports its value.

"use client";

import type { ReactNode } from "react";

export const PAGE_SIZE = 10;

interface SearchBarProps {
  query: string;
  onChange: (q: string) => void;
  placeholder?: string;
  resultCount: number;
  totalCount: number;
}

export function MatchSearchBar({
  query,
  onChange,
  placeholder = "Search by role title or charity name…",
  resultCount,
  totalCount,
}: SearchBarProps) {
  return (
    <div className="flex flex-col gap-1">
      <div className="relative">
        <input
          type="search"
          value={query}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          className="w-full rounded-md border border-tu-lineStrong bg-white px-3 py-2 text-sm"
        />
      </div>
      {query.trim() ? (
        <p className="text-xs text-tu-slate">
          Showing {resultCount} of {totalCount} matches.{" "}
          {resultCount === 0 ? (
            <span className="text-amber-700">
              Nothing matched — try fewer / different terms.
            </span>
          ) : null}
        </p>
      ) : null}
    </div>
  );
}

interface PaginationProps {
  current: number;
  totalPages: number;
  onChange: (page: number) => void;
}

export function Pagination({ current, totalPages, onChange }: PaginationProps) {
  if (totalPages <= 1) return null;

  // Show a window of page numbers around the current page so the
  // bar stays compact even at 20+ pages. Always include first +
  // last with an ellipsis when there's a gap.
  const pages = pageWindow(current, totalPages);

  return (
    <nav
      className="mt-4 flex items-center justify-center gap-1 text-sm"
      aria-label="Match list pagination"
    >
      <PageButton
        disabled={current <= 1}
        onClick={() => onChange(current - 1)}
        label="Previous page"
      >
        ←
      </PageButton>
      {pages.map((p, idx) =>
        p === null ? (
          <span
            key={`gap-${idx}`}
            className="px-2 text-tu-slate"
            aria-hidden="true"
          >
            …
          </span>
        ) : (
          <PageButton
            key={p}
            active={p === current}
            onClick={() => onChange(p)}
            label={`Page ${p}${p === current ? " (current)" : ""}`}
          >
            {p}
          </PageButton>
        ),
      )}
      <PageButton
        disabled={current >= totalPages}
        onClick={() => onChange(current + 1)}
        label="Next page"
      >
        →
      </PageButton>
    </nav>
  );
}

// Render a small window of page numbers around `current`, always
// including 1 and `total`. Returns nulls for ellipsis gaps.
// Examples (with the convention "·" = a real page, "…" = null):
//   current=1, total=3      → [1, 2, 3]
//   current=5, total=20     → [1, …, 4, 5, 6, …, 20]
//   current=1, total=20     → [1, 2, 3, …, 20]
//   current=20, total=20    → [1, …, 18, 19, 20]
function pageWindow(current: number, total: number): (number | null)[] {
  const window: (number | null)[] = [];
  const seen = new Set<number>();
  const add = (p: number) => {
    if (p < 1 || p > total || seen.has(p)) return;
    seen.add(p);
    window.push(p);
  };

  add(1);
  for (let p = current - 1; p <= current + 1; p++) add(p);
  add(total);

  // Sort + insert nulls where there's a gap > 1.
  const sorted = [...seen].sort((a, b) => a - b);
  const out: (number | null)[] = [];
  for (let i = 0; i < sorted.length; i++) {
    if (i > 0 && sorted[i] - sorted[i - 1] > 1) out.push(null);
    out.push(sorted[i]);
  }
  return out;
}

interface PageButtonProps {
  children: ReactNode;
  onClick: () => void;
  label: string;
  active?: boolean;
  disabled?: boolean;
}

function PageButton({ children, onClick, label, active, disabled }: PageButtonProps) {
  const base =
    "inline-flex h-8 min-w-[2rem] items-center justify-center rounded-md border px-2 text-sm font-medium transition-colors";
  const tone = active
    ? "border-tu-yellow bg-tu-yellow text-tu-ink"
    : "border-tu-line bg-white text-tu-ink hover:bg-tu-mist disabled:opacity-40 disabled:hover:bg-white";
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      aria-current={active ? "page" : undefined}
      className={`${base} ${tone}`}
    >
      {children}
    </button>
  );
}
