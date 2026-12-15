"use client";

import { useShortlist } from "@/lib/shortlist";
import type { ShortlistInput } from "@/lib/api";

/** Star toggle on a match card. Renders nothing outside a ShortlistProvider. */
export default function ShortlistButton({ item }: { item: ShortlistInput }) {
  const sl = useShortlist();
  if (!sl || !item.match_key) return null;
  const on = sl.has(item.match_key, item.match_type);
  return (
    <button
      type="button"
      onClick={() => sl.toggle(item)}
      aria-pressed={on}
      className={
        on
          ? "btn-sm btn border-tu-yellowDark bg-tu-wash text-tu-onWash hover:bg-tu-wash"
          : "btn-secondary btn-sm"
      }
      title={on ? "Remove from this candidate's shortlist" : "Add to this candidate's shortlist"}
    >
      <svg
        viewBox="0 0 24 24"
        aria-hidden="true"
        className={`h-4 w-4 stroke-current stroke-[1.75] transition-transform duration-200 ${on ? "scale-110 fill-current" : "fill-none"}`}
      >
        <path d="m12 2 3.1 6.3 6.9 1-5 4.9 1.2 6.8-6.2-3.2-6.2 3.2L7 14.2 2 9.3l6.9-1Z" strokeLinejoin="round" />
      </svg>
      {on ? "Shortlisted" : "Shortlist"}
    </button>
  );
}
