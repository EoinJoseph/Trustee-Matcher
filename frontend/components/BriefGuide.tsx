// Side panel on the new and edit candidate forms (3 Nov 2026 redesign):
// how to write a brief the matcher reads well, and what happens next.

export default function BriefGuide() {
  return (
    <aside className="flex flex-col gap-4 lg:sticky lg:top-[92px]">
      <section className="card p-6">
        <p className="eyebrow m-0">Writing a sharp brief</p>
        <ul className="m-0 mt-3 flex list-none flex-col gap-3 p-0 text-sm leading-6 text-tu-slate">
          <li><b className="font-semibold text-tu-ink">Causes:</b> short terms, the more specific the better. &lsquo;Youth mental health&rsquo; beats &lsquo;health&rsquo;.</li>
          <li><b className="font-semibold text-tu-ink">Skills:</b> what they genuinely bring. Roles asking for skills they don&rsquo;t have are hidden.</li>
          <li><b className="font-semibold text-tu-ink">Locations:</b> name every place they&rsquo;d travel to. Remote roles always count.</li>
          <li><b className="font-semibold text-tu-ink">Strict criteria:</b> anything that must never appear, one rule per line.</li>
        </ul>
      </section>
      <section className="overflow-hidden rounded-2xl bg-tu-night p-6 text-tu-onNight">
        <p className="m-0 text-[12px] font-medium uppercase tracking-[0.08em] text-tu-onNightMuted">What happens next</p>
        <ol className="m-0 mt-4 flex list-none flex-col gap-4 p-0">
          {[
            ["Recruiter websites", "Matched straight away, usually within a few minutes."],
            ["Charity websites", "Run it from the candidate page when you're ready. It scans UK charities' own websites."],
            ["Shortlist", "Star the best roles and copy the list to send on."],
          ].map(([t, d], i) => (
            <li key={t} className="flex gap-3">
              <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-tu-yellow font-display text-[12px] font-extrabold text-tu-ink">{i + 1}</span>
              <span className="flex flex-col">
                <span className="text-sm font-semibold">{t}</span>
                <span className="text-[13px] leading-5 text-tu-onNightMuted">{d}</span>
              </span>
            </li>
          ))}
        </ol>
      </section>
    </aside>
  );
}
