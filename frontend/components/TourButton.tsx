// "Watch the tour" button in the top bar (27 Nov 2026). Opens a modal
// that plays the 75-second product tour from public/tour/. The video is
// rendered from frontend/tour/tour.html by frontend/tour/render.js.

"use client";

import { useEffect, useState } from "react";

export default function TourButton() {
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label="Watch the tour"
        title="Watch a 75-second tour of the Trustee Matcher"
        className="inline-flex items-center gap-2 whitespace-nowrap rounded-md px-3 py-2 text-sm font-medium text-tu-onNightMuted transition-colors hover:bg-white/5 hover:text-tu-onNight"
      >
        <svg viewBox="0 0 24 24" className="h-4 w-4" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2">
          <circle cx="12" cy="12" r="9.5" />
          <path d="M10 8.5v7l6-3.5z" fill="currentColor" stroke="none" />
        </svg>
        <span className="hidden sm:inline">Tour</span>
      </button>

      {open ? (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
          role="dialog"
          aria-modal="true"
          aria-label="Trustee Matcher tour"
          onClick={() => setOpen(false)}
        >
          <div
            className="w-full max-w-5xl overflow-hidden rounded-card bg-tu-ink shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between px-4 py-3">
              <span className="font-display text-sm font-bold text-tu-onNight">Trustee Matcher tour</span>
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="rounded-md px-2 py-1 text-sm text-tu-onNightMuted hover:bg-white/10 hover:text-tu-onNight"
              >
                Close
              </button>
            </div>
            <video
              src="/tour/trustee-matcher-tour.mp4"
              poster="/tour/poster.jpg"
              controls
              autoPlay
              playsInline
              className="block aspect-video w-full bg-black"
            />
          </div>
        </div>
      ) : null}
    </>
  );
}
