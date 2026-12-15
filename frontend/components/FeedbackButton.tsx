// Floating "Send feedback" FAB — rendered globally inside <Header>
// so every authed page surfaces the same control in the same spot.
//
// Hidden when there's no signed-in user (login / verify pages don't
// have an email to attribute feedback to, so showing the button would
// just produce 401s when submitted).
//
// The modal posts to /api/feedback/general with the current
// pathname + candidate slug captured automatically — researchers
// don't need to describe where they were.

"use client";

import { useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";

import { ApiError, submitGeneralFeedback } from "@/lib/api";

interface FeedbackButtonProps {
  // Only rendered when an email is present (i.e. the researcher is
  // signed in). The parent decides whether to show it.
  email: string;
}

// Best-effort: pull a candidate slug from "/candidates/<slug>" or
// "/candidates/<slug>/<anything>" so we can attach the feedback to
// the candidate the researcher was looking at. Returns null for
// other paths (org list, admin, etc.).
function inferCandidateIdFromPath(pathname: string | null): string | null {
  if (!pathname) return null;
  const match = pathname.match(/^\/candidates\/([^/]+)/);
  if (!match) return null;
  const slug = match[1];
  // Skip the static '/candidates/new' route which isn't a candidate id.
  if (slug === "new") return null;
  return slug;
}

export default function FeedbackButton({ email }: FeedbackButtonProps) {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Toast-style success indicator. Auto-clears after 2.5s so the
  // researcher gets a quick "yes it went through" without needing
  // to dismiss it manually.
  const [showToast, setShowToast] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  // Auto-focus the textarea when the modal opens — small QoL win,
  // researcher can start typing immediately.
  useEffect(() => {
    if (open && textareaRef.current) {
      textareaRef.current.focus();
    }
  }, [open]);

  // Auto-dismiss the success toast.
  useEffect(() => {
    if (!showToast) return;
    const id = setTimeout(() => setShowToast(false), 2500);
    return () => clearTimeout(id);
  }, [showToast]);

  // Close on Escape — standard modal behaviour.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  function reset() {
    setText("");
    setError(null);
    setSubmitting(false);
  }

  function handleClose() {
    setOpen(false);
    reset();
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = text.trim();
    if (!trimmed) {
      setError("Add a few words before sending.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await submitGeneralFeedback({
        text: trimmed,
        page_url: pathname || null,
        candidate_id: inferCandidateIdFromPath(pathname),
      });
      // Success — close modal, fire toast, reset state.
      setOpen(false);
      reset();
      setShowToast(true);
    } catch (err) {
      setSubmitting(false);
      if (err instanceof ApiError) {
        setError(err.detail || `Couldn't send (${err.status}). Try again.`);
      } else {
        setError("Couldn't send. Try again in a moment.");
      }
    }
  }

  if (!email) return null;

  return (
    <>
      {/* Lives in the top bar (3 Nov 2026). It used to float bottom-right
          and covered match-card buttons while scrolling. */}
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label="Send feedback"
        title="Send feedback to Eoin"
        className="inline-flex items-center gap-2 whitespace-nowrap rounded-md px-3 py-2 text-sm font-medium text-tu-onNightMuted transition-colors hover:bg-white/5 hover:text-tu-onNight"
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          className="h-4 w-4"
          aria-hidden="true"
        >
          <path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z" />
        </svg>
        <span className="hidden sm:inline">Send feedback</span>
      </button>

      {/* Modal */}
      {open && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
          onClick={handleClose}
          role="dialog"
          aria-modal="true"
          aria-labelledby="feedback-modal-title"
        >
          <div
            className="w-full max-w-md rounded-lg bg-white p-6 shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <h2
              id="feedback-modal-title"
              className="text-lg font-semibold text-tu-ink"
            >
              Send feedback
            </h2>
            <p className="mt-1 text-sm text-tu-slate">
              What&apos;s on your mind? Bugs, missing features, surprises,
              anything we should know.
            </p>
            <form onSubmit={handleSubmit} className="mt-4">
              <textarea
                ref={textareaRef}
                value={text}
                onChange={(e) => {
                  setText(e.target.value);
                  if (error) setError(null);
                }}
                rows={6}
                maxLength={5000}
                placeholder="Type your feedback…"
                className="w-full rounded-md border border-tu-lineStrong bg-white px-3 py-2 text-sm text-tu-ink"
                disabled={submitting}
              />
              <p className="mt-1 text-xs text-tu-slate">
                Eoin will see this when he next logs in.
              </p>
              {error && (
                <p className="mt-2 text-sm text-red-600" role="alert">
                  {error}
                </p>
              )}
              <div className="mt-4 flex justify-end gap-2">
                <button
                  type="button"
                  onClick={handleClose}
                  disabled={submitting}
                  className="btn-secondary btn-sm"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={submitting || !text.trim()}
                  className="btn-primary btn-sm"
                >
                  {submitting ? "Sending…" : "Send"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Success toast — bottom-right, mirrors FAB position so the
          researcher's eyes are already there. Auto-dismisses. */}
      {showToast && (
        <div
          className="fixed bottom-6 right-6 z-50 rounded-md bg-tu-ink px-4 py-2 text-sm font-medium text-white shadow-lg"
          role="status"
        >
          Thanks, we&apos;ll take a look.
        </div>
      )}
    </>
  );
}
