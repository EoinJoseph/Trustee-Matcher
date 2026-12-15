// Card for an advertised trustee role — pulled from public job
// boards (Reach / NCVO / Third Sector / ArtsJobs). Schema is
// different from the unadvertised cards: role_title is the
// headline (each charity may post multiple distinct roles),
// time_commitment and location matter for the researcher's first
// scan, and the score reasons are a free-text breakdown rather
// than a Claude-rationale paragraph.

import MatchFeedback from "./MatchFeedback";
import ShortlistButton from "./ShortlistButton";
import { closingPhrase } from "@/lib/format";
import type {
  AdvertisedMatchRow,
  FeedbackMatchType,
  FeedbackRating,
} from "@/lib/types";

interface AdvertisedMatchCardProps {
  match: AdvertisedMatchRow;
  // Same opt-in pattern as MatchCard. The advertised CSV doesn't
  // carry a registered_charity_number column directly; we use the
  // role_url as the stable identity (one row per role, not per
  // charity — a charity might have multiple advertised roles open).
  feedback?: { rating: FeedbackRating | null; comment: string | null };
  onFeedbackChange?: (args: {
    charityNumber: string;
    matchType: FeedbackMatchType;
    rating: FeedbackRating | null;
    comment: string | null;
  }) => Promise<void>;
  // Days from today to the parsed closing_date. The parent (AdvertisedView)
  // computes this for the closing-soon filter (task #168) and passes the
  // result here so we don't double-parse. null = no date / unparseable —
  // render the existing plain "Closing: ..." line. 0..6 = closing-soon —
  // render an amber pill next to the date so the researcher sees the
  // urgency at a glance even with the toggle on.
  daysUntilClosing?: number | null;
}

export function Score({ score }: { score: string }) {
  const n = parseInt(score, 10);
  if (isNaN(n)) return null;
  const pct = Math.max(0, Math.min(100, n * 10));
  // Ring: brand yellow for strong (8+), ink for good (6-7), grey below.
  const stroke = n >= 8 ? "#FECF05" : n >= 6 ? "#111110" : "#B9B8B0";
  const r = 24;
  const c = 2 * Math.PI * r;
  return (
    <span
      title={`Match score ${n}/10 (${pct}%), where 100% is a perfect fit.`}
      className="relative inline-grid h-[60px] w-[60px] shrink-0 animate-score-pop place-items-center"
    >
      <svg viewBox="0 0 60 60" aria-hidden="true" className="absolute inset-0 h-full w-full -rotate-90">
        <circle cx="30" cy="30" r={r} fill="none" stroke="#EFEFEA" strokeWidth="5" />
        <circle
          cx="30"
          cy="30"
          r={r}
          fill="none"
          stroke={stroke}
          strokeWidth="5"
          strokeLinecap="round"
          strokeDasharray={`${(c * pct) / 100} ${c}`}
        />
      </svg>
      <span className="relative font-display text-[17px] font-extrabold tabular-nums tracking-[-0.02em] text-tu-ink">
        {pct}
        <span className="text-[10px] font-bold">%</span>
      </span>
    </span>
  );
}

function sourceLabel(source?: string): string | null {
  if (!source) return null;
  switch (source.toLowerCase()) {
    case "reach":
      return "Reach";
    case "ncvo":
      return "NCVO";
    case "thirdsector":
      return "Third Sector Jobs";
    case "artsjobs":
      return "Arts Jobs";
    case "gatenby_sanderson":
      return "GatenbySanderson";
    case "workincharities":
      return "WorkInCharities";
    default:
      // "campbell_tickell" → "Campbell Tickell"
      return source
        .replace(/[_-]+/g, " ")
        .replace(/\b\w/g, (c) => c.toUpperCase());
  }
}

export default function AdvertisedMatchCard({
  match,
  feedback,
  onFeedbackChange,
  daysUntilClosing = null,
}: AdvertisedMatchCardProps) {
  const title = match.role_title || "Trustee role";
  const source = sourceLabel(match.source);

  // Advertised rows don't have a registered_charity_number — the
  // role_url is the natural stable key (one URL per advertised role).
  // Falling back to the title+charity_name composite if URL is missing
  // is good enough for the rare scrape that didn't capture a URL.
  const feedbackKey =
    match.role_url ||
    `${match.source || "unknown"}::${title}::${match.charity_name || ""}`;

  const closingSoon =
    daysUntilClosing !== null && daysUntilClosing >= 0 && daysUntilClosing < 14;
  const closingLabel =
    daysUntilClosing === 0
      ? "Closes today"
      : daysUntilClosing === 1
        ? "Closes tomorrow"
        : `Closes in ${daysUntilClosing} days`;

  const closesText = closingPhrase(match.closing_date);

  return (
    <article className="card group flex animate-fade-up gap-4 p-5 transition-shadow duration-200 hover:shadow-lift sm:gap-5 sm:p-6">
      <div className="pt-0.5">
        {match.match_score ? <Score score={match.match_score} /> : null}
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-3">
        <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
          <div className="min-w-0 flex-1 basis-[280px]">
            <h3 className="m-0 text-[17px] font-semibold leading-6 text-tu-ink">
              {match.is_new ? (
                <span
                  className="mr-2 inline-block -translate-y-px rounded-full bg-tu-yellow px-2 py-0.5 align-middle text-[11px] font-bold uppercase tracking-[0.06em] text-tu-ink"
                  title="A close match (80%+) found since you last looked"
                >
                  New
                </span>
              ) : null}
              {title}
            </h3>
            <p className="m-0 mt-0.5 text-sm font-medium leading-5 text-tu-slate">
              {[match.charity_name, match.location].filter(Boolean).join(" · ")}
            </p>
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            <ShortlistButton
              item={{
                match_key: feedbackKey,
                match_type: "advertised",
                title,
                organisation: match.charity_name || null,
                url: match.role_url || null,
                score: match.match_score ? parseInt(match.match_score, 10) || null : null,
                closing_date: match.closing_date || null,
              }}
            />
            {match.role_url ? (
              <a
                href={match.role_url}
                target="_blank"
                rel="noopener noreferrer"
                className="btn-secondary btn-sm"
              >
                View role
                <svg viewBox="0 0 24 24" aria-hidden="true" className="h-4 w-4 fill-none stroke-current stroke-[1.75]">
                  <path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </a>
            ) : null}
          </div>
        </div>

        {match.match_reasons ? (
          <p className="m-0 max-w-[76ch] text-sm leading-[22px] text-tu-ink">{match.match_reasons}</p>
        ) : null}

        {match.description ? (
          <details className="text-sm">
            <summary className="cursor-pointer select-none text-[13px] font-semibold text-tu-slate transition-colors hover:text-tu-ink">
              Full advert
            </summary>
            <p className="mt-2 max-w-[76ch] whitespace-pre-line rounded-[10px] bg-tu-sunken px-4 py-3 leading-[22px] text-tu-ink">
              {match.description}
            </p>
          </details>
        ) : null}

        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-tu-line pt-3 text-[13px] text-tu-slate">
          {closesText ? (
            closingSoon ? (
              <span className="chip-warning" title={`Closing date: ${match.closing_date}`}>
                <span className="chip-dot" />
                {closingLabel}
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5">
                <svg viewBox="0 0 24 24" aria-hidden="true" className="h-4 w-4 fill-none stroke-current stroke-[1.75]">
                  <path d="M8 2v4M16 2v4M3 10h18M5 4h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
                {closesText}
              </span>
            )
          ) : null}
          {match.time_commitment ? <span>{match.time_commitment}</span> : null}
          {source ? <span className="chip">{source}</span> : null}
          {match.charity_url ? (
            <a href={match.charity_url} target="_blank" rel="noopener noreferrer" className="font-medium text-tu-ink underline-offset-2 hover:underline">
              Charity site
            </a>
          ) : null}
          {onFeedbackChange ? (
            <div className="ml-auto">
              <MatchFeedback
                charityNumber={feedbackKey}
                matchType="advertised"
                rating={feedback?.rating ?? null}
                comment={feedback?.comment ?? null}
                onChange={onFeedbackChange}
                compact
              />
            </div>
          ) : null}
        </div>
      </div>
    </article>
  );
}
