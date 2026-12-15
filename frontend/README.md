# Trustee Matcher Frontend

Next.js + Tailwind frontend for the Trustees Unlimited Step on Board
matching tool. Pairs with the FastAPI backend in `../backend/`.

## First-time setup

```powershell
cd frontend
npm install
```

Takes 1-2 minutes; pulls Next.js, React 19, Tailwind, TypeScript.

## Run in dev

In one terminal — backend:

```powershell
# from the project root
cd backend
uvicorn app.main:app --reload --port 8000
```

In another terminal — frontend:

```powershell
cd frontend
npm run dev
```

Frontend is now at <http://localhost:3000>. The backend is at
<http://localhost:8000>. The frontend's API client (in `lib/api.ts`)
is configured to talk to <http://localhost:8000> by default — override
with `NEXT_PUBLIC_API_URL` env var if your backend runs elsewhere.

## What ships in M1.0

- `/login` — researcher enters TU email, magic link sent via Resend
- `/verify?token=...` — magic-link landing page, sets session cookie
- `/candidates` — list of candidates (just Robin for now)
- `/candidates/robin` — card-list of Robin's matches with filter pills
  (open / rolling / expired) and score-or-name sort

## Project layout

```
frontend/
├── app/                  # Next.js 15 App Router pages
│   ├── layout.tsx        # root layout, body styles
│   ├── page.tsx          # auto-redirects based on session
│   ├── login/            # magic-link request
│   ├── verify/           # magic-link consumption
│   └── candidates/       # candidate list + per-candidate matches
├── components/
│   ├── Header.tsx        # branded header with sign-out button
│   └── MatchCard.tsx     # the Reach-style card
├── lib/
│   ├── api.ts            # typed API client (cookie auth)
│   └── types.ts          # shared TypeScript types
├── public/
│   └── logo.jpg          # TU yellow circle logo
└── tailwind.config.ts    # `tu-yellow` / `tu-ink` brand palette
```

## Brand palette (Tailwind tokens)

- `tu-yellow` — `#FFD400`, primary brand
- `tu-yellowDark` — `#E6BE00`, hover/active state
- `tu-ink` — `#0F0F0F`, body text
- `tu-slate` — `#3A3A3A`, muted text
- `tu-mist` — `#F4F4F2`, soft surfaces
- `tu-line` — `#E5E5E0`, dividers

Use as standard Tailwind classes: `bg-tu-yellow`, `text-tu-ink`,
`border-tu-line`, etc.

## Production build

```powershell
npm run build
npm run start
```

Will be deployed to Fly.io alongside the backend (separate apps,
shared DB) — see `docs/m1_plan.md`.
