// Reach-style card for a single match. Mobile-first: stacks vertically on
// small screens, becomes a horizontal row at md+.

import { Score } from "./AdvertisedMatchCard";
import MatchFeedback from "./MatchFeedback";
import ShortlistButton from "./ShortlistButton";
import { closingPhrase, formatIncome } from "@/lib/format";
import type {
  FeedbackMatchType,
  FeedbackRating,
  MatchRow,
} from "@/lib/types";

interface MatchCardProps {
  match: MatchRow;
  // Feedback wiring is OPTIONAL — passing `feedback={null}` and an
  // `onFeedbackChange` shows the thumbs strip; omitting both hides
  // it. Lets the same card render in tests / partial-data / preview
  // contexts without needing the feedback API plumbing.
  feedback?: { rating: FeedbackRating | null; comment: string | null };
  onFeedbackChange?: (args: {
    charityNumber: string;
    matchType: FeedbackMatchType;
    rating: FeedbackRating | null;
    comment: string | null;
  }) => Promise<void>;
}

function StatusPill({ status }: { status: string }) {
  // Map closing_status to a chip. Words always accompany the colour.
  const styles: Record<string, { klass: string; label: string }> = {
    open: { klass: "chip-success", label: "Open" },
    expired: { klass: "chip-danger", label: "Closed" },
    "no date": { klass: "chip", label: "No closing date" },
    unparseable: { klass: "chip-warning", label: "Check closing date" },
  };
  const entry = styles[status] || styles["no date"];
  return (
    <span className={entry.klass}>
      <span className="chip-dot" />
      {entry.label}
    </span>
  );
}

// Task #169 — vacancy-evidence chip.
// Shows at a glance whether the matcher found a LIVE vacancy on the
// charity's site or just generic governance language. Helps the
// researcher spot the "perfect fit but no current opening" trap
// (Jane Doe's Surrey Wildlife Trust example). Renders nothing for older
// cached matches that pre-date the field (vacancy_evidence missing
// or unrecognised value).
function VacancyEvidenceChip({ value }: { value?: string }) {
  const styles: Record<string, { klass: string; label: string; title: string }> = {
    live: {
      klass: "chip-success",
      label: "Live vacancy",
      title:
        "Specific current trustee vacancy found on the charity's website.",
    },
    implied: {
      klass: "chip-warning",
      label: "Governance only",
      title:
        "No specific current vacancy — only general governance text (AGM elections, standing invitations to apply).",
    },
    none: {
      klass: "chip",
      label: "No vacancy info",
      title: "No trustee or vacancy information found on the charity's website.",
    },
  };
  const entry = value ? styles[value] : undefined;
  if (!entry) return null;
  return (
    <span
      title={entry.title}
      className={entry.klass}
    >
      <span className="chip-dot" />
      {entry.label}
    </span>
  );
}

// Map a register source (CCEW / OSCR / CCNI) to the user-facing label
// for the link to that charity's official record. Defaults to the
// England-and-Wales label for legacy rows that pre-date the
// register_source column.
function registerLinkLabel(source?: string): string {
  switch ((source || "").toUpperCase()) {
    case "OSCR":
      return "OSCR record";
    case "CCNI":
      return "Charity Commission NI";
    case "CCEW":
    default:
      return "Charity Commission";
  }
}

export default function MatchCard({
  match,
  feedback,
  onFeedbackChange,
}: MatchCardProps) {
  const hasEvidence = (match.has_evidence || "").toLowerCase() === "true";
  const closing = match.closing_status || "no date";
  const registerLabel = registerLinkLabel(match.register_source);

  const closesText = closingPhrase(match.closing_date);
  const income = formatIncome(match.latest_income);

  return (
    <article className="card flex animate-fade-up gap-4 p-5 transition-shadow duration-200 hover:shadow-lift sm:gap-5 sm:p-6">
      <div className="pt-0.5">
        {match.match_score ? <Score score={match.match_score} /> : null}
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-3">
        <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
          <div className="min-w-0 flex-1 basis-[280px]">
            <h3 className="m-0 text-[17px] font-semibold leading-6 text-tu-ink">{match.charity_name}</h3>
            <p className="m-0 mt-0.5 text-sm font-medium leading-5 text-tu-slate">
              {[match.role_summary, income].filter(Boolean).join(" · ") || "Charity website"}
            </p>
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            <ShortlistButton
              item={{
                match_key: match.registered_charity_number || "",
                match_type: "unadvertised",
                title: match.charity_name,
                organisation: "Charity website",
                url: match.evidence_url || match.charity_commission_url || null,
                score: match.match_score ? parseInt(match.match_score, 10) || null : null,
                closing_date: match.closing_date || null,
              }}
            />
            {match.evidence_url ? (
              <a
                href={match.evidence_url}
                target="_blank"
                rel="noopener noreferrer"
                className="btn-secondary btn-sm"
              >
                Charity website
                <svg viewBox="0 0 24 24" aria-hidden="true" className="h-4 w-4 fill-none stroke-current stroke-[1.75]">
                  <path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </a>
            ) : null}
          </div>
        </div>

        {match.evidence_quote ? (
          <blockquote className="m-0 border-l-[3px] border-tu-yellow bg-tu-sunken/70 py-2.5 pl-4 pr-4 text-sm leading-[22px] text-tu-ink">
            &ldquo;{match.evidence_quote}&rdquo;
            {match.evidence_url ? (
              <cite className="mt-1 block truncate font-mono text-xs not-italic text-tu-slate">
                {match.evidence_url.replace(/^https?:\/\/(www\.)?/, "")}
              </cite>
            ) : null}
          </blockquote>
        ) : null}

        {match.match_rationale ? (
          <details className="text-sm">
            <summary className="cursor-pointer select-none text-[13px] font-semibold text-tu-slate transition-colors hover:text-tu-ink">
              Why this charity
            </summary>
            <p className="mt-2 max-w-[76ch] leading-[22px] text-tu-ink">{match.match_rationale}</p>
          </details>
        ) : null}

        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-tu-line pt-3 text-[13px] text-tu-slate">
          <VacancyEvidenceChip value={match.vacancy_evidence} />
          {hasEvidence ? <StatusPill status={closing} /> : null}
          {closesText ? <span>{closesText}</span> : null}
          {match.registered_charity_number ? (
            match.charity_commission_url ? (
              <a
                href={match.charity_commission_url}
                target="_blank"
                rel="noopener noreferrer"
                className="data underline-offset-2 hover:text-tu-ink hover:underline"
                title={registerLabel}
              >
                Reg. {match.registered_charity_number}
              </a>
            ) : (
              <span className="data">Reg. {match.registered_charity_number}</span>
            )
          ) : null}
          {onFeedbackChange ? (
            <div className="ml-auto">
              <MatchFeedback
                charityNumber={match.registered_charity_number || ""}
                matchType="unadvertised"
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
