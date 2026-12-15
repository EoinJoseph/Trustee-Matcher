// Root route — redirects to /organisations if signed in, /login if not.
// Task #138 made /organisations the landing page (was /candidates).
// /candidates still works as a fallback flat-list view.
// Done client-side because we need the cookie context.

"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { getCurrentUser } from "@/lib/api";

export default function HomePage() {
  const router = useRouter();

  useEffect(() => {
    getCurrentUser()
      .then(() => router.replace("/organisations"))
      .catch(() => router.replace("/login"));
  }, [router]);

  return (
    <main className="flex min-h-screen items-center justify-center">
      <p className="text-tu-slate">Loading…</p>
    </main>
  );
}
