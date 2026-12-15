/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,

  // Emit a self-contained server bundle in `.next/standalone` that
  // ships with only the production node_modules it actually uses.
  // The Docker image copies that bundle directly instead of the
  // full node_modules tree — image size drops dramatically and
  // cold-start gets quicker.
  output: "standalone",

  // Proxy /api/* requests to the backend.
  //
  // Why: in dev the frontend runs on :3000 and the backend on :8000.
  // Browsers treat those as cross-origin which means CORS preflight
  // dances, third-party cookie restrictions, and "credentials: include"
  // edge cases. Routing API calls through Next.js means the browser
  // sees same-origin requests — no CORS, no cookie quirks.
  //
  // The destination URL is read from BACKEND_URL at build/dev time
  // (NOT exposed to the browser — Next.js does the proxying server-side).
  // Defaults to http://localhost:8000 for local dev. Override in prod
  // by setting BACKEND_URL on the Fly frontend app to the backend's
  // internal Fly URL.
  // Old bookmarks land on /candidates — everyone (Eoin, Jane Doe,
  // Ashleigh) saved that URL from M1.0/M1.1 when /candidates was
  // the landing page. Task #138 promoted /organisations to the
  // landing page, but old bookmarks would still drop people on
  // the flat candidates list and they'd never discover orgs.
  //
  // Server-side 307 redirect at the Next.js layer happens BEFORE
  // any JS loads — no flash of the old page, instant bounce.
  //
  // IMPORTANT: source: "/candidates" matches ONLY the exact path.
  // Per-candidate routes like /candidates/casey are NOT affected
  // (the dynamic [candidateId] page still works), because Next.js
  // redirect sources are exact-match unless you use ":path*".
  async redirects() {
    return [
      {
        source: "/candidates",
        destination: "/organisations",
        permanent: false, // 307 — let us undo this without browser-cache pain
      },
    ];
  },

  async rewrites() {
    // Production fallback: the public backend URL on Fly. Even when
    // Next.js's standalone build bakes the rewrites() result at build
    // time (BACKEND_URL env var isn't set during `npm run build` inside
    // the Docker builder stage), we want the baked-in default to be
    // the production backend, not localhost. Saw this on launch day
    // (15 May 2026): magic-link send returned 500 because the frontend
    // was trying to proxy to localhost:8000 inside the Fly container.
    //
    // For local dev: set BACKEND_URL=http://localhost:8000 in
    // frontend/.env.local — that override wins because it's read at
    // build/start time before the fallback applies.
    const backendUrl =
      process.env.BACKEND_URL || "https://step-on-board-api.fly.dev";
    return [
      {
        source: "/api/:path*",
        destination: `${backendUrl}/api/:path*`,
      },
    ];
  },
};

module.exports = nextConfig;
