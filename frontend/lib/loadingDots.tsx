// Tiny animated "Refreshing…" indicator — one, two, three dots
// cycling every ~400ms. Used in places where the relative-time
// label would otherwise show a stale "12 mins ago" while a
// refresh is actually in progress.
//
// Pure React state (no CSS keyframes) so it works the same in
// dev and prod builds without any extra Tailwind config.

"use client";

import { useEffect, useState } from "react";

export function LoadingDots({ label = "Loading" }: { label?: string }) {
  const [dots, setDots] = useState(".");

  useEffect(() => {
    const id = setInterval(() => {
      setDots((d) => (d.length >= 3 ? "." : d + "."));
    }, 400);
    return () => clearInterval(id);
  }, []);

  return (
    <span aria-live="polite">
      {label}
      <span className="inline-block min-w-[1em] text-left">{dots}</span>
    </span>
  );
}
