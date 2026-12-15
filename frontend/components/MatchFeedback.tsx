// Thumbs-up / thumbs-down feedback strip rendered at the bottom of
// each match card. Lets a researcher record their view on a match and
// optionally attach a free-text reason.
//
// Wiring:
// - The parent page fetches all feedback for the candidate once on
//   load and passes the looked-up rating (or undefined) to each card,
//   plus a single onChange callback that handles the API mutation.
// - The component is presentational + manages its own "comment box
//   open?" state. It does NOT manage server state — that's the
//   parent's job, so optimistic UI and reload-after-write live in
//   one place.
// - Clicking the same thumb a second time clears the rating.

"use client";

import { useState } from "react";

import type { FeedbackMatchType, FeedbackRating } from "@/lib/types";

interface MatchFeedbackProps {
  charityNumber: string;
  matchType: FeedbackMatchType;
  // Current researcher's rating on this match, if any. Pre-fills the
  // button states on render and lets us treat re-clicks as toggles.
  rating: FeedbackRating | null;
  comment: string | null;
  onChange: (
    args: {
      charityNumber: string;
      matchType: FeedbackMatchType;
      // null means "clear my rating" → DELETE on the API.
      rating: FeedbackRating | null;
      comment: string | null;
    },
  ) => Promise<void>;
  // Compact: no "Good match…?" label (used inline in match card footers).
  compact?: boolean;
}

export default function MatchFeedback({
  charityNumber,
  matchType,
  rating,
  comment,
  onChange,
  compact = false,
}: MatchFeedbackProps) {
  const [commentOpen, setCommentOpen] = useState(false);
  const [draftComment, setDraftComment] = useState(comment ?? "");
  const [saving, setSaving] = useState(false);

  // Don't render the strip at all if we don't have a stable identity
  // for the row — without charity_number we can't address a feedback
  // row in the API, so the buttons would be useless. Better to hide
  // them than to show non-functional ones.
  if (!charityNumber) {
    return null;
  }

  const setRating = async (next: FeedbackRating) => {
    if (saving) return;
    setSaving(true);
    try {
      // Clicking the same thumb a second time clears the rating.
      const newRating = rating === next ? null : next;
      await onChange({
        charityNumber,
        matchType,
        rating: newRating,
        comment: newRating === null ? null : (comment ?? null),
      });
    } finally {
      setSaving(false);
    }
  };

  const saveComment = async () => {
    if (saving) return;
    if (!rating) {
      // Comment without a thumb makes no sense in our model — both
      // get persisted as one row keyed on the rating presence.
      // Nudge the user to pick a thumb first rather than silently
      // failing.
      return;
    }
    setSaving(true);
    try {
      await onChange({
        charityNumber,
        matchType,
        rating,
        comment: draftComment.trim() || null,
      });
      setCommentOpen(false);
    } finally {
      setSaving(false);
    }
  };

  const thumbBase =
    "inline-flex h-8 w-8 items-center justify-center rounded-full border text-base transition-colors disabled:opacity-50";
  const thumbUpActive =
    rating === "up"
      ? "border-green-300 bg-green-100 text-green-800"
      : "border-tu-line bg-white text-tu-slate hover:bg-tu-mist";
  const thumbDownActive =
    rating === "down"
      ? "border-red-300 bg-red-100 text-red-800"
      : "border-tu-line bg-white text-tu-slate hover:bg-tu-mist";

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        {compact ? null : (
          <span className="text-[13px] text-tu-slate">Good match for this candidate?</span>
        )}

        <button
          type="button"
          aria-label="Good match"
          title="Good match"
          aria-pressed={rating === "up"}
          onClick={() => setRating("up")}
          disabled={saving}
          className={`${thumbBase} ${thumbUpActive}`}
        >
          {/* Thumbs up glyph — Heroicons-style outline path. */}
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth={1.8}
            className="h-4 w-4"
            aria-hidden="true"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              d="M6.633 10.5c.806 0 1.533-.446 2.031-1.08a9.041 9.041 0 0 1 2.861-2.4c.723-.384 1.35-.956 1.653-1.715a4.498 4.498 0 0 0 .322-1.672V2.75A.75.75 0 0 1 14.25 2a2.25 2.25 0 0 1 2.25 2.25c0 1.152-.26 2.243-.723 3.218-.266.558.107 1.282.725 1.282h3.126c1.026 0 1.945.694 2.054 1.715.045.422.068.85.068 1.285a11.95 11.95 0 0 1-2.649 7.521c-.388.482-.987.729-1.605.729H13.48c-.483 0-.964-.078-1.423-.23l-3.114-1.04a4.501 4.501 0 0 0-1.423-.23H5.904M14.25 9h2.25M5.904 18.5c.083.205.173.405.27.602.197.4-.078.898-.523.898h-.908c-.889 0-1.713-.518-1.972-1.368a12 12 0 0 1-.521-3.507c0-1.553.295-3.036.831-4.398C3.387 9.953 4.167 9.5 5 9.5h1.053c.472 0 .745.556.5.96a8.958 8.958 0 0 0-1.302 4.665c0 1.194.232 2.333.654 3.375Z"
            />
          </svg>
        </button>

        <button
          type="button"
          aria-label="Not a good match"
          title="Not a good match"
          aria-pressed={rating === "down"}
          onClick={() => setRating("down")}
          disabled={saving}
          className={`${thumbBase} ${thumbDownActive}`}
        >
          {/* Thumbs down glyph — vertically mirrored from the up. */}
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth={1.8}
            className="h-4 w-4"
            aria-hidden="true"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              d="M7.5 15h2.25m8.024-9.75c.011.05.028.1.052.148.591 1.2.924 2.55.924 3.977a8.96 8.96 0 0 1-.999 4.125m.023-8.25c-.076-.365.183-.75.575-.75h.908c.889 0 1.713.518 1.972 1.368.339 1.11.521 2.287.521 3.507 0 1.553-.295 3.036-.831 4.398-.306.774-1.086 1.227-1.918 1.227h-1.053c-.472 0-.745-.556-.5-.96a8.95 8.95 0 0 0 .303-.54m.023-8.25H16.48a4.5 4.5 0 0 1-1.423-.23l-3.114-1.04a4.5 4.5 0 0 0-1.423-.23H6.504c-.618 0-1.217.247-1.605.729A11.95 11.95 0 0 0 2.25 12c0 .434.023.863.068 1.285.072.668.45 1.245 1.012 1.605l1.305.836c.426.272.681.745.681 1.252V18.75a2.25 2.25 0 0 0 2.25 2.25.75.75 0 0 0 .75-.75v-1.5c0-.575.108-1.144.322-1.672.304-.76.93-1.33 1.653-1.715a9.04 9.04 0 0 0 2.86-2.4c.498-.634 1.226-1.08 2.032-1.08h.384"
            />
          </svg>
        </button>

        {rating ? (
          <button
            type="button"
            onClick={() => {
              setDraftComment(comment ?? "");
              setCommentOpen((v) => !v);
            }}
            className="ml-2 text-sm font-medium text-tu-ink underline-offset-4 hover:underline"
          >
            {comment ? "Edit note" : "Add note"}
          </button>
        ) : null}

        {comment && !commentOpen ? (
          <span className="ml-1 max-w-md truncate text-xs italic text-tu-slate">
            &ldquo;{comment}&rdquo;
          </span>
        ) : null}
      </div>

      {commentOpen ? (
        <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-end">
          <textarea
            value={draftComment}
            onChange={(e) => setDraftComment(e.target.value)}
            rows={2}
            maxLength={2000}
            placeholder="Why this rating? (Optional, but really helps tune the matcher.)"
            className="w-full rounded-md border border-tu-lineStrong bg-white px-3 py-2 text-sm"
          />
          <div className="flex gap-2">
            <button
              type="button"
              onClick={saveComment}
              disabled={saving}
              className="btn-primary btn-sm"
            >
              Save
            </button>
            <button
              type="button"
              onClick={() => setCommentOpen(false)}
              disabled={saving}
              className="btn-ghost btn-sm"
            >
              Cancel
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
