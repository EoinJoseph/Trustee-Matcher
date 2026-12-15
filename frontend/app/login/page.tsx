// Login page — researcher enters their TU email and we send them a magic link.

"use client";

import { useState } from "react";
import Image from "next/image";
import { requestMagicLink } from "@/lib/api";

type Status = "idle" | "submitting" | "sent" | "error";

export default function LoginPage() {
  const [email, setEmail] = useState("");
  const [status, setStatus] = useState<Status>("idle");
  const [errorMsg, setErrorMsg] = useState<string>("");

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!email) return;

    setStatus("submitting");
    setErrorMsg("");
    try {
      await requestMagicLink(email);
      setStatus("sent");
    } catch (err) {
      setStatus("error");
      setErrorMsg(
        err instanceof Error
          ? err.message
          : "Something went wrong. Please try again.",
      );
    }
  }

  return (
    <main className="flex min-h-screen flex-wrap bg-tu-mist">
      <section className="relative flex min-h-[320px] flex-1 basis-[480px] flex-col justify-between gap-12 overflow-hidden bg-tu-night p-8 text-tu-onNight sm:p-14">
        <div className="relative z-10 flex items-center gap-3">
          <Image
            src="/logo.jpg"
            alt="Trustees Unlimited"
            width={56}
            height={56}
            className="h-14 w-14 rounded-full"
            unoptimized
            priority
          />
          <span className="flex flex-col">
            <span className="font-display text-xl font-bold leading-6">Trustee Matcher</span>
            <span className="text-[13px] text-tu-onNightMuted">by Trustees Unlimited</span>
          </span>
        </div>
        {/* The TU disc, scaled up as the one decorative shape. */}
        <div
          aria-hidden
          className="absolute -right-40 -top-36 hidden h-[520px] lg:block w-[520px] animate-[fade-up_900ms_cubic-bezier(0.2,0.7,0.2,1)_both] rounded-full bg-tu-yellow"
        />
        <div className="relative z-10 flex max-w-[460px] flex-col gap-5">
          <p className="m-0 font-display text-4xl font-extrabold leading-[1.04] tracking-[-0.03em] sm:text-[56px]">
            The right board for every candidate.
          </p>
          <p className="m-0 text-base leading-[26px] text-tu-onNightMuted">
            Advertised roles from recruiter websites and unadvertised
            vacancies from UK charities, ranked for each candidate.
          </p>
          <dl className="m-0 mt-4 grid grid-cols-3 gap-px overflow-hidden rounded-xl bg-white/10">
            {[
              ["20+", "recruiter websites"],
              ["200k+", "UK charities"],
              ["Daily", "fresh roles"],
            ].map(([v, l]) => (
              <div key={l} className="flex flex-col gap-0.5 bg-tu-night px-4 py-3">
                <dd className="m-0 font-display text-2xl font-extrabold tabular-nums text-tu-onNight">{v}</dd>
                <dt className="text-[12px] text-tu-onNightMuted">{l}</dt>
              </div>
            ))}
          </dl>
        </div>
      </section>

      <section className="grid flex-1 basis-[420px] place-items-center px-6 py-14">
        <div className="card flex w-full max-w-[440px] animate-fade-up flex-col gap-6 p-8 shadow-lift sm:p-10">
          <div className="flex flex-col gap-2">
            <h1 className="m-0 text-[28px] leading-[34px] md:text-[28px] md:leading-[34px]">Sign in</h1>
            <p className="m-0 text-[15px] leading-6 text-tu-slate">
              Use your Trustees Unlimited email. We&rsquo;ll send you a
              link that signs you in.
            </p>
          </div>

          {status === "sent" ? (
            <div className="card flex flex-col gap-2 p-6">
              <span className="chip-success self-start"><span className="chip-dot" />Link sent</span>
              <p className="m-0 font-semibold text-tu-ink">Check your inbox.</p>
              <p className="m-0 text-sm leading-[22px] text-tu-slate">
                If <span className="font-medium text-tu-ink">{email}</span> is
                on an allowed domain, a sign-in link is on its way. It expires
                in 15 minutes.
              </p>
            </div>
          ) : (
            <form onSubmit={handleSubmit} className="flex flex-col gap-4">
              <div className="flex flex-col gap-2">
                <label htmlFor="email" className="text-[13px] font-semibold">
                  Email
                </label>
                <input
                  id="email"
                  type="email"
                  autoComplete="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@trustees-unlimited.co.uk"
                  className="h-12 rounded-md border border-tu-lineStrong bg-white px-3 text-[15px]"
                  disabled={status === "submitting"}
                />
              </div>
              <button
                type="submit"
                disabled={status === "submitting" || !email}
                className="btn-primary h-12 text-[15px]"
              >
                {status === "submitting" ? "Sending…" : "Send sign-in link"}
              </button>
              {errorMsg ? (
                <p className="m-0 text-sm text-red-700">{errorMsg}</p>
              ) : null}
              <p className="m-0 text-[13px] text-tu-subtle">
                The link works once and expires after 15 minutes.
              </p>
            </form>
          )}
        </div>
      </section>
    </main>
  );
}
