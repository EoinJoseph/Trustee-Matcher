// Top header with TU branding and a logout button when signed in.
// Server component by default — but accepts the user as a prop so the
// containing page decides whether to fetch /api/auth/me.

"use client";

import Image from "next/image";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import {
  type CostSummary,
  getCostSummary,
  getGeneralFeedbackUnreadCount,
  logout,
} from "@/lib/api";
import FeedbackButton from "@/components/FeedbackButton";
import TourButton from "@/components/TourButton";
import SourcesPanel from "@/components/SourcesPanel";

interface HeaderProps {
  email?: string;
  // Whether the signed-in user is on the ADMIN_EMAILS allow-list.
  // Drives the admin-only header affordances (general feedback
  // badge + link). Pages pass `user.is_admin` from /api/auth/me
  // straight through.
  isAdmin?: boolean;
}

// UK VAT on Anthropic API spend. The cost log records pre-VAT USD
// (which is what Anthropic's API response objects report as the
// billed amount); VAT is added on the invoice. Researchers care
// about what the credit card actually pays, so we surface the
// VAT-included figure as the primary number with the pre-VAT
// breakdown in the tooltip. A future "no VAT for this org" toggle
// would override this constant per-deploy.
const VAT_MULTIPLIER = 1.20;

export default function Header({ email, isAdmin }: HeaderProps) {
  const router = useRouter();
  const pathname = usePathname() || "";
  const onOrgs = pathname.startsWith("/organisations") || pathname.startsWith("/candidates");
  const onRoles = pathname.startsWith("/roles");
  const onFeedback = pathname.startsWith("/admin/feedback");
  // Today's API spend chip. Quietly fetched once on mount; failures
  // silently hide the chip rather than disrupt the rest of the
  // header (e.g. when the endpoint is admin-only and the current
  // researcher isn't in the allow-list).
  const [cost, setCost] = useState<CostSummary | null>(null);
  // Sources panel visibility — opens the drawer with the
  // registered scrapers list + the Suggest button. Available on
  // every page where the Header is rendered, not just the
  // candidate matches view.
  const [showSources, setShowSources] = useState(false);
  // Admin-only: pending general-feedback items. Polled every 60s
  // while the page is open. Null until first fetch finishes;
  // 0 hides the badge.
  const [feedbackUnread, setFeedbackUnread] = useState<number | null>(null);

  useEffect(() => {
    if (!email) return;

    let cancelled = false;
    const refetch = () => {
      getCostSummary()
        .then((s) => {
          if (!cancelled) setCost(s);
        })
        .catch(() => {
          // Endpoint not available or not admin — that's fine, the
          // chip just won't render. Cost transparency is a nice-to-have,
          // not load-bearing.
        });
    };

    // Initial fetch on mount.
    refetch();

    // Periodic refresh while the page stays open. 60s is a sweet
    // spot — fast enough that a researcher watching costs during a
    // long Sonnet run sees the chip move every minute, slow enough
    // that the endpoint isn't getting hammered. The chip updates
    // mid-run so the researcher can spot a runaway spend in real
    // time rather than waiting until the run finishes.
    const id = setInterval(refetch, 60_000);

    // Also refetch when the tab regains focus — common when the
    // researcher tabs away to do something else and comes back to
    // check progress.
    const onVisible = () => {
      if (document.visibilityState === "visible") refetch();
    };
    document.addEventListener("visibilitychange", onVisible);

    return () => {
      cancelled = true;
      clearInterval(id);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [email]);

  // Admin feedback badge — poll the unread count while the header
  // is mounted. 60s mirrors the cost chip's cadence: fast enough
  // that a researcher's mid-session feedback shows up promptly,
  // slow enough that the endpoint isn't getting hammered. Skipped
  // entirely for non-admins so the network tab stays quiet for
  // regular researchers.
  useEffect(() => {
    if (!email || !isAdmin) return;
    let cancelled = false;
    const refetch = () => {
      getGeneralFeedbackUnreadCount()
        .then((r) => {
          if (!cancelled) setFeedbackUnread(r.count);
        })
        .catch(() => {
          // Non-blocking — leave previous count in place.
        });
    };
    refetch();
    const id = setInterval(refetch, 60_000);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [email, isAdmin]);

  async function handleLogout() {
    try {
      await logout();
    } finally {
      // Whether the API call succeeded or not, clear the user's view.
      router.push("/login");
      router.refresh();
    }
  }

  const navLink = (active: boolean) =>
    `rounded-md px-3 py-2 text-sm font-medium transition-colors ${
      active
        ? "bg-white/10 text-tu-onNight"
        : "text-tu-onNightMuted hover:bg-white/5 hover:text-tu-onNight"
    }`;

  return (
    <>
    <header className="sticky top-0 z-30 bg-tu-night text-tu-onNight">
      <div className="mx-auto flex h-[68px] max-w-[1320px] items-center gap-3 px-4 sm:gap-6 sm:px-6 lg:px-10">
        <Link href="/" className="flex shrink-0 items-center gap-3">
          <Image
            src="/logo.jpg"
            alt="Trustees Unlimited"
            width={40}
            height={40}
            className="h-10 w-10 rounded-full"
            unoptimized
            priority
          />
          <span className="hidden font-display text-[17px] font-bold tracking-[-0.01em] sm:inline">
            Trustee Matcher
          </span>
        </Link>

        {email ? (
          <>
            <nav aria-label="Main" className="hidden items-center gap-1 md:flex">
              <Link
                href="/organisations"
                aria-current={onOrgs ? "page" : undefined}
                className={navLink(onOrgs)}
              >
                Home
              </Link>
              <Link
                href="/roles"
                aria-current={onRoles ? "page" : undefined}
                className={navLink(onRoles)}
              >
                All roles
              </Link>
              <button
                type="button"
                onClick={() => setShowSources(true)}
                className={navLink(showSources)}
                title="See which sources the matcher is pulling from"
              >
                Sources
              </button>
              {isAdmin ? (
                <Link
                  href="/admin/feedback"
                  aria-current={onFeedback ? "page" : undefined}
                  className={`relative ${navLink(onFeedback)}`}
                  title="Researcher feedback inbox"
                >
                  Feedback
                  {feedbackUnread && feedbackUnread > 0 ? (
                    <span
                      className="ml-2 inline-flex h-5 min-w-[1.25rem] items-center justify-center rounded-full bg-tu-yellow px-1.5 text-[11px] font-bold leading-none text-tu-ink"
                      aria-label={`${feedbackUnread} new feedback items`}
                    >
                      {feedbackUnread > 99 ? "99+" : feedbackUnread}
                    </span>
                  ) : null}
                </Link>
              ) : null}
            </nav>

            <div className="ml-auto flex items-center gap-1 text-[13px] sm:gap-4">
              {cost ? (
                <span
                  title={
                    `Today: £${(cost.today.gbp * VAT_MULTIPLIER).toFixed(2)} ` +
                    `incl. VAT (£${cost.today.gbp.toFixed(2)} ex VAT, ` +
                    `${cost.today.calls} API call` +
                    `${cost.today.calls === 1 ? "" : "s"}).\n` +
                    `All time: £${(cost.all_time.gbp * VAT_MULTIPLIER).toFixed(2)} ` +
                    `incl. VAT (£${cost.all_time.gbp.toFixed(2)} ex VAT, ` +
                    `${cost.all_time.calls} call` +
                    `${cost.all_time.calls === 1 ? "" : "s"}).\n\n` +
                    (cost.by_owner
                      ? "By researcher (all time, incl. VAT):\n" +
                        Object.entries(cost.by_owner.all_time)
                          .map(([who, v]) => `  ${who}: £${(v.gbp * VAT_MULTIPLIER).toFixed(2)}`)
                          .join("\n") +
                        "\n\n"
                      : "") +
                    `Estimate only — uses published Anthropic rates ` +
                    `with 20% UK VAT applied. For exact billing see ` +
                    `the Anthropic Console.`
                  }
                  className="hidden rounded-full border border-white/15 px-3 py-1.5 font-mono text-xs font-medium tabular-nums text-tu-onNight sm:inline"
                >
                  £{(cost.today.gbp * VAT_MULTIPLIER).toFixed(2)} today
                  <span className="mx-1.5 text-tu-onNightMuted">·</span>
                  £{(cost.all_time.gbp * VAT_MULTIPLIER).toFixed(2)} total
                </span>
              ) : null}
              <span
                title={email}
                className="hidden h-8 w-8 place-items-center rounded-full bg-tu-yellow font-display text-[12px] font-extrabold uppercase text-tu-ink lg:grid"
              >
                {email
                  .split("@")[0]
                  .split(/[._-]/)
                  .filter(Boolean)
                  .slice(0, 2)
                  .map((w) => w[0])
                  .join("")}
              </span>
              <button
                type="button"
                onClick={() => setShowSources(true)}
                className="rounded-md px-3 py-2 text-sm font-medium text-tu-onNightMuted hover:bg-white/5 hover:text-tu-onNight md:hidden"
              >
                Sources
              </button>
              <TourButton />
              <FeedbackButton email={email} />
              <button
                type="button"
                onClick={handleLogout}
                className="whitespace-nowrap rounded-md px-3 py-2 text-sm font-medium text-tu-onNightMuted transition-colors hover:bg-white/5 hover:text-tu-onNight"
              >
                Sign out
              </button>
            </div>
          </>
        ) : null}
      </div>
    </header>
    {showSources && (
      <SourcesPanel
        open={showSources}
        onClose={() => setShowSources(false)}
      />
    )}
    {/* Floating "Send feedback" FAB — rendered globally on every
        authed page so researchers always have one click to send
        unstructured feedback. */}
    </>
  );
}
