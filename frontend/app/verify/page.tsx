// Verify page — the magic-link URL points here. Pulls the token from the
// query string, calls the backend's /api/auth/verify which sets the session
// cookie, then redirects to /candidates.
//
// Next.js 14+ requires any client component using useSearchParams() to be
// wrapped in a <Suspense> boundary so the static prerender step doesn't
// blow up. The page is split into a thin outer component (the Suspense
// wrapper) and an inner component (does the actual verify work). See
// https://nextjs.org/docs/messages/missing-suspense-with-csr-bailout

"use client";

import { Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { verifyMagicLink } from "@/lib/api";

function VerifyInner() {
  const router = useRouter();
  const params = useSearchParams();
  const token = params.get("token");

  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!token) {
      setError("Sign-in link is missing its token. Please request a new one.");
      return;
    }
    verifyMagicLink(token)
      .then(() => {
        router.replace("/candidates");
      })
      .catch((err) => {
        setError(
          err instanceof Error
            ? err.message
            : "This sign-in link is invalid or has expired.",
        );
      });
  }, [token, router]);

  return (
    <div className="w-full max-w-sm rounded-xl border border-tu-line bg-white p-6 text-center shadow-sm">
      {error ? (
        <>
          <h1 className="mb-2">Sign-in failed</h1>
          <p className="mb-4 text-sm text-tu-slate">{error}</p>
          <a
            href="/login"
            className="btn-primary"
          >
            Request a new link
          </a>
        </>
      ) : (
        <>
          <h1 className="mb-2">Signing you in…</h1>
          <p className="text-sm text-tu-slate">One moment.</p>
        </>
      )}
    </div>
  );
}

export default function VerifyPage() {
  return (
    <main className="flex min-h-screen items-center justify-center px-4 py-12">
      <Suspense
        fallback={
          <div className="w-full max-w-sm rounded-xl border border-tu-line bg-white p-6 text-center shadow-sm">
            <h1 className="mb-2">Signing you in…</h1>
            <p className="text-sm text-tu-slate">One moment.</p>
          </div>
        }
      >
        <VerifyInner />
      </Suspense>
    </main>
  );
}
