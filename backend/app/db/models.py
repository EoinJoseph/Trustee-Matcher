"""
ORM models — the schema source of truth.

Currently one table, `candidates`, holding the brief and matcher
config for each Step on Board candidate. M1.0 hardcoded "robin"
across the codebase; this is where multi-candidate support starts.

Adding a model:
    1. Define the class here, inheriting from Base.
    2. Run `alembic revision --autogenerate -m "..."` from the
       project root to generate a migration.
    3. Inspect the generated migration before committing — autogen
       isn't perfect for things like enum changes or column renames.
    4. `alembic upgrade head` to apply locally.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Project-wide declarative base. Every model inherits from this."""


def _utcnow() -> datetime:
    """Default factory for timestamp columns."""
    return datetime.now(timezone.utc)


class Organisation(Base):
    """A cohort the researcher works with (e.g. "Google", "Barclays").

    Each candidate belongs to exactly one organisation. Researchers
    land on /organisations after login; click an org -> see its
    candidates -> click candidate -> existing per-candidate page.

    A special "unassigned" org seeded by the migration acts as the
    default landing place for candidates whose researcher hasn't
    classified them yet (and for the canonical seeded candidates
    Robin / Casey).

    Task #138 (21 May 2026).
    """

    __tablename__ = "organisations"

    # Slug used in URLs (/organisations/google) — same convention as
    # candidates.id. Human-friendly, stable across renames.
    id: Mapped[str] = mapped_column(String(64), primary_key=True)

    # Display name shown in headers + the org list. Editable.
    name: Mapped[str] = mapped_column(String(200), nullable=False)

    # Optional hex colour used as the org banner / chip on cards.
    # Logo image upload is a future iteration — colour-only is fast
    # for v1 and looks polished if the researcher picks a brand-ish
    # hex (e.g. Google blue #4285F4).
    logo_color: Mapped[Optional[str]] = mapped_column(
        String(7), nullable=True,
    )

    # Optional base64-encoded logo image. Data URL format
    # ("data:image/png;base64,..."). Replaces the coloured chip
    # on the org card when set. Capped at ~280KB at the API layer
    # (200KB binary + ~40% base64 overhead). TEXT in Postgres has
    # no size penalty for the NULL-default majority of rows.
    logo_image: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True,
    )

    # Researcher who owns this organisation (4 Nov 2026, per-user
    # workspaces). NULL = legacy shared row, visible to everyone until
    # `scripts/assign_owner.py` gives it an owner. Unassigned stays NULL.
    owner_email: Mapped[Optional[str]] = mapped_column(
        String(320), nullable=True, index=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow,
    )

    def __repr__(self) -> str:
        return f"<Organisation id={self.id!r} name={self.name!r}>"


# Auto-seed the "unassigned" placeholder org after the table is
# created. Critical for tests that use Base.metadata.create_all
# (no migrations) — without this row, every candidate insert
# fails the FK constraint because the default server-side value
# "unassigned" references a row that doesn't exist.
@event.listens_for(Organisation.__table__, "after_create")
def _seed_unassigned_organisation(target, connection, **kw):
    """Insert the 'unassigned' row when the organisations table is
    first created. Idempotent across both Postgres (production) and
    SQLite (tests) — re-runs are safe.

    NOTE: `created_at` MUST be supplied explicitly because the column
    is NOT NULL with only a Python-side default (Mapped[datetime] +
    default=_utcnow — no server_default). Without it, the INSERT
    fails the NOT NULL constraint silently under INSERT OR IGNORE
    and the row never lands, which broke 91 tests until we noticed
    (#144).
    """
    dialect_name = connection.dialect.name
    if dialect_name == "postgresql":
        connection.exec_driver_sql(
            "INSERT INTO organisations (id, name, logo_color, created_at) "
            "VALUES ('unassigned', 'Unassigned', '#9CA3AF', NOW()) "
            "ON CONFLICT (id) DO NOTHING"
        )
    else:
        # SQLite (tests) and friends.
        connection.exec_driver_sql(
            "INSERT OR IGNORE INTO organisations "
            "(id, name, logo_color, created_at) "
            "VALUES ('unassigned', 'Unassigned', '#9CA3AF', CURRENT_TIMESTAMP)"
        )


class Candidate(Base):
    """A Step on Board candidate the matcher runs sweeps for.

    Fields map closely to the `candidate_robin.md` brief structure
    so a researcher reading the doc can see the same shape in the DB.
    Free-form prose lives in `headline` and `sections_json`; the
    matcher consumes the structured `geography_json` /
    `causes_json` / `avoid_role_titles_json` blobs which are kept
    JSON for now (a normalised relational layout would be premature
    at one row).
    """

    __tablename__ = "candidates"

    # The slug used in URLs and as the foreign key from matches —
    # human-readable so URLs stay friendly (/candidates/robin).
    id: Mapped[str] = mapped_column(String(64), primary_key=True)

    # Display name shown in headers and links.
    name: Mapped[str] = mapped_column(String(200), nullable=False)

    # One-paragraph summary shown above the fold on the matches page.
    headline: Mapped[str] = mapped_column(Text, nullable=False)

    # Structured key-value facts shown without expanding the brief —
    # list of {"label": str, "value": str} dicts. Order matters and
    # is preserved by JSON serialisation.
    facts_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)

    # The expandable formal brief — list of {"heading": str, "body": str}
    # dicts. Same shape as the M1.0 hardcoded TSX block.
    sections_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)

    # Filesystem path (relative to project root) where the matcher
    # writes this candidate's UNADVERTISED matches CSV. Keeping the
    # path on the row means each candidate can have their own CSV
    # without any naming conventions baked into other code paths.
    # M1.2/M1.3 may move rows themselves into the DB; this column
    # gracefully retires then.
    matches_csv_path: Mapped[str] = mapped_column(String(500), nullable=False)

    # Filesystem path for the ADVERTISED matches CSV (Reach / NCVO /
    # Third Sector / ArtsJobs aggregator). Schema differs from the
    # unadvertised CSV — role_title, time_commitment, source,
    # match_reasons rather than charity_name + evidence_quote — so
    # the frontend renders the two differently. Nullable: a candidate
    # might not have advertised matches generated yet.
    advertised_matches_csv_path: Mapped[Optional[str]] = mapped_column(
        String(500), nullable=True,
    )

    # The full matcher config — geography keywords, cause/skill scoring
    # keywords, classifications, avoid_role_titles, plus the Claude-
    # facing narrative blob (interests, preferences, geography, etc.).
    # Stored as one JSON dict mirroring the shape of the legacy
    # built-in candidate dicts in `app/matcher/main.py` so the matcher
    # pipeline doesn't have to know whether it's looking at a
    # hardcoded built-in candidate or a researcher-created one.
    #
    # Nullable for the M1.1 phase 1-3 rows that pre-date this column;
    # those candidates fall back to the in-memory main.py registry.
    # New form-created candidates always populate this.
    matcher_profile_json: Mapped[Optional[dict]] = mapped_column(
        JSON, nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow,
    )

    # M1.1.5 — soft-archive timestamp. NULL = active, NOT NULL =
    # archived (hidden from the default candidates list, recoverable
    # via the unarchive endpoint, eligible for hard delete via the
    # admin endpoint). Two-step archive→delete prevents accidental
    # data loss the way Slack/GitHub/Gmail do for the same reason.
    archived_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True,
    )

    # Task #138 — every candidate belongs to exactly one organisation
    # (cohort). Backfill on migration assigns existing candidates to
    # the "unassigned" placeholder. ondelete=SET NULL at the DB level
    # is paired with application-level reassignment to "unassigned"
    # in the delete-org endpoint, so SET NULL is just a safety net.
    organisation_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("organisations.id", ondelete="SET NULL"),
        nullable=False,
        index=True,
        server_default="unassigned",
    )

    # Researcher who owns this candidate (4 Nov 2026). Only they and
    # admins can see it. NULL = legacy shared row (see Organisation).
    owner_email: Mapped[Optional[str]] = mapped_column(
        String(320), nullable=True, index=True,
    )

    # Activity (27 Nov 2026, app/core/activity.py). Set when the owner
    # opens, creates, edits or restores the candidate. Not opened for 7
    # days: the daily refresh skips them (no AI spend). 14 days: they're
    # auto-archived and archived_reason is "inactive".
    last_opened_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    archived_reason: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True,
    )
    # The open before the current one, so the candidate page can badge
    # roles found since the researcher last looked (app/core/new_matches.py).
    prev_opened_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    def __repr__(self) -> str:
        return f"<Candidate id={self.id!r} name={self.name!r}>"


class MatchFeedback(Base):
    """A researcher's thumbs-up / thumbs-down on a single match.

    Captures structured feedback so the matcher gets better through
    real use. Each row is one rating from one researcher on one
    (candidate, charity) pair, optionally with a free-text note.

    Why a separate table rather than a column on the match row:
    - Match rows currently live in CSVs on disk, not the DB. Adding
      feedback as a column would force matches-into-DB work first.
    - Feedback is its own entity — multiple researchers may
      eventually rate the same match independently, and we want the
      history of a researcher revising their view, not just the
      latest state. Keeping it relational from day one means we
      don't repaint later.
    - Lets us join on (candidate_id, charity_number) when we
      eventually do put match rows in the DB; the feedback table
      doesn't need to move.

    Identity:
    - `charity_number` — the registered_charity_number from the
      matches CSV. Stable across matcher runs and URL rewrites.
    - `match_type` — "advertised" or "unadvertised". An advertised
      role at the same charity is a different match than an
      unadvertised one, so the unique constraint includes it.
    - `user_email` — which researcher rated it. Magic-link auth
      gives us email as the stable identity; no separate user table
      yet.

    Unique constraint on (user_email, candidate_id, charity_number,
    match_type) means each researcher gets exactly one rating per
    match. POSTing a new rating for the same key updates the
    existing row rather than creating a duplicate.
    """

    __tablename__ = "match_feedback"
    __table_args__ = (
        UniqueConstraint(
            "user_email",
            "candidate_id",
            "charity_number",
            "match_type",
            name="uq_match_feedback_user_candidate_charity_type",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    # The researcher who left the rating. Email is our stable identity
    # under magic-link auth (no users table yet); keep as a plain string
    # so an email change in future doesn't cascade-break old feedback.
    user_email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)

    # FK to candidates.id. ON DELETE behaviour is left to the application
    # layer for now — we don't expect candidate deletion in normal flow.
    candidate_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("candidates.id"),
        nullable=False,
        index=True,
    )

    # The match's stable identity. For unadvertised rows this is the
    # registered_charity_number (CCEW / OSCR / CCNI — short strings).
    # For advertised rows we use the role's URL since the advertised
    # CSV doesn't carry a charity number directly. The column is
    # widened to 500 so URLs fit; in the unadvertised case we still
    # only ever store ~7-char numbers.
    charity_number: Mapped[str] = mapped_column(String(500), nullable=False)

    # M1.1 phase 5c — soft FK to the corresponding `matches` row. The
    # value mirrors `matches.id` when feedback is left while the match
    # exists in the DB; it's set to NULL by the FK when the matcher
    # re-runs and deletes the old match (the feedback row survives —
    # we don't want researcher feedback to disappear because the match
    # got re-scored). Old M1.0/M1.1-phase-1-4 rows have NULL
    # forever — they pre-date the matches table; they keep their
    # string-keyed identity (charity_number + match_type) intact for
    # backwards-compatible joining.
    match_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("matches.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # "advertised" or "unadvertised". Stored as a plain string rather
    # than an enum so adding new match-source types later (e.g.
    # "exec_search") doesn't need a migration.
    match_type: Mapped[str] = mapped_column(String(32), nullable=False)

    # "up" or "down". Same reasoning as match_type — plain string,
    # easy to extend (e.g. a future "maybe" tier) without a migration.
    rating: Mapped[str] = mapped_column(String(16), nullable=False)

    # Optional free-text note from the researcher explaining the
    # rating. Worth far more than the thumb itself for diagnosing
    # gaps later, so we always offer the field even though it's
    # not required.
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow,
    )

    def __repr__(self) -> str:
        return (
            f"<MatchFeedback id={self.id} "
            f"user={self.user_email!r} "
            f"candidate={self.candidate_id!r} "
            f"charity={self.charity_number!r} "
            f"type={self.match_type!r} rating={self.rating!r}>"
        )


# ---------------------------------------------------------------------
# M1.1 phase 5 — match rows + match runs in the DB
# ---------------------------------------------------------------------
#
# Up to phase 4 the matcher pipeline wrote per-candidate CSV files in
# `outputs/` and the API endpoint read them back at request time. That
# served us through M1.0 and the early M1.1 work, but it has three
# limitations the launch-prep work has to address:
#
#   1. Fly's container filesystem is ephemeral. A redeploy or a
#      restart wipes anything written outside a volume. Without
#      DB-backed matches every researcher would lose their state on
#      every release.
#   2. The `match_feedback` FK can't reference a match_id while
#      matches are CSV rows. Every feedback row keys on the string
#      `charity_number`, which is fragile if the matcher ever changes
#      a charity's identity field.
#   3. We can't query across runs ("which charities have we never
#      matched against any candidate?", "what was the cost of last
#      week's runs?") without re-reading every CSV every time.
#
# This phase introduces two tables — `matches` (one row per match)
# and `match_runs` (one row per matcher invocation, for audit + cost
# tracking). The matcher itself still writes CSVs for now (debug
# artifact, easy to diff when something goes wrong); a follow-up
# commit moves the writer side over once the read side has bedded in.

class MatchRun(Base):
    """One invocation of the matcher pipeline.

    Created by the matcher at the start of a run, finalised at the end
    with totals and any error message. Each `Match` row points back at
    the run that produced it so we can reconstruct what happened in a
    given session — useful for cost reporting, drift investigations,
    and just answering "when was this last refreshed."

    Backfilled CSV rows have `match_run_id = NULL` because they
    pre-date this table and we can't reconstruct run metadata from
    the CSV alone.
    """

    __tablename__ = "match_runs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    # FK to candidates.id — the candidate the matcher was run against.
    candidate_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("candidates.id"),
        nullable=False,
        index=True,
    )

    # "advertised" | "unadvertised" — which side of the matcher this
    # was. Refresh runs typically produce one of each; we record them
    # as separate rows so we can query the most recent of either type
    # without parsing run-level mode flags.
    mode: Mapped[str] = mapped_column(String(32), nullable=False)

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow,
    )

    # Nullable until the run finishes. A still-NULL completed_at after
    # a long gap means the run was killed mid-stream (Fly redeploy,
    # OOM, etc.).
    completed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # Aggregate counters populated at the end of the run. Nullable
    # because (a) backfilled / in-flight rows won't have them and
    # (b) some pipelines (the unadvertised one) only know one of the
    # values until they finish.
    total_charities: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True,
    )
    total_evaluated: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True,
    )
    total_matched: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True,
    )

    # API cost in USD. Floats are fine for "rough cost" — accounting-
    # grade precision lives in `outputs/api_cost_log.csv`. Nullable
    # because backfilled / failed runs won't know.
    api_cost_usd: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True,
    )

    # Captured error message when the run died mid-flight. NULL on
    # successful completions and on still-running rows.
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow,
    )

    def __repr__(self) -> str:
        return (
            f"<MatchRun id={self.id} candidate={self.candidate_id!r} "
            f"mode={self.mode!r} started={self.started_at.isoformat()}>"
        )


class Match(Base):
    """A single match — advertised or unadvertised — for a candidate.

    Replaces the per-candidate CSVs as the source of truth. The CSV
    files still exist as a debug / export artifact while the matcher
    writer side migrates over, but the API reads from this table.

    Schema choice — single table with a `match_type` discriminator,
    rather than separate `advertised_matches` / `unadvertised_matches`
    tables. Rationale:

    - Both types share the fields we filter on most: candidate_id,
      match_score, charity_name, closing_status. Querying across them
      with one table is straightforward.
    - The fields that diverge (evidence_quote on unadvertised vs.
      role_url on advertised) live in `payload_json` — we don't need
      to query them, just round-trip them to the frontend exactly as
      the matcher produced them.
    - The m1_plan calls for one `matches` table specifically.
    - `match_feedback` already keys on `match_type` so it composes
      cleanly with this discriminator.

    Identity:
    - For UNADVERTISED rows, the natural identity is
      `registered_charity_number` (CCEW / OSCR / CCNI number,
      ~7 chars, stable across runs).
    - For ADVERTISED rows, the natural identity is `role_url`
      (the URL of the role on the source job board).
    - Stored uniformly in `match_key` so the unique constraint is
      simple: (candidate_id, match_type, match_key).

    Backfill:
    - On first read of a candidate's matches, if no DB rows exist
      for that (candidate_id, match_type) pair AND the CSV file
      exists, the API ingests the CSV into rows on demand (see
      `app.matches_backfill`). Idempotent: re-running is a no-op
      because the unique constraint catches duplicates.
    """

    __tablename__ = "matches"
    __table_args__ = (
        UniqueConstraint(
            "candidate_id",
            "match_type",
            "match_key",
            name="uq_matches_candidate_type_key",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    # FK to candidates.id.
    candidate_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("candidates.id"),
        nullable=False,
        index=True,
    )

    # "advertised" | "unadvertised" — same vocabulary as match_feedback,
    # so a future FK lines up cleanly.
    match_type: Mapped[str] = mapped_column(String(32), nullable=False)

    # Stable identity field. registered_charity_number for unadvertised,
    # role_url for advertised. 500 chars to fit URLs comfortably; the
    # numeric charity-number case still only ever uses ~7.
    match_key: Mapped[str] = mapped_column(String(500), nullable=False)

    # FK back to the run that produced this match. Nullable for rows
    # backfilled from CSVs that pre-date the match_runs table (the
    # bulk of M0/M1.0/M1.1-phase-1-4 history).
    match_run_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("match_runs.id"),
        nullable=True,
        index=True,
    )

    # ----- Queryable scalars (the things we filter / sort by) -----

    # Charity / role name surfaced in card listings. Always populated;
    # the matcher always knows this even when it's "no match".
    charity_name: Mapped[str] = mapped_column(String(500), nullable=False)

    # The Claude / heuristic score, 0-10. Nullable because some rows
    # (the "scanned but found nothing" tail of the unadvertised CSV)
    # legitimately have no score.
    match_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Unadvertised-only — did the scanner find vacancy evidence?
    # Nullable for advertised rows (where every row IS the evidence).
    has_evidence: Mapped[Optional[bool]] = mapped_column(
        Boolean, nullable=True,
    )

    # Date filter: "open" / "expired" / "no date" / "unparseable" for
    # unadvertised; advertised rows can also have a closing-date column
    # so we surface it too. Nullable for everything.
    closing_status: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True,
    )

    # ----- Round-trip blob -----

    # The full original row from the matcher, as a dict. The frontend
    # consumes this directly — same shape it had when reading the CSV,
    # so the migration is API-shape-preserving. Anything we don't
    # promote to a scalar column lives here.
    payload_json: Mapped[dict] = mapped_column(JSON, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow,
    )

    def __repr__(self) -> str:
        return (
            f"<Match id={self.id} candidate={self.candidate_id!r} "
            f"type={self.match_type!r} key={self.match_key!r} "
            f"score={self.match_score}>"
        )


class ConsumedMagicLink(Base):
    """Replay-protection record for magic-link tokens that have been
    consumed by `/api/auth/verify`.

    The threat model: magic-link tokens are HMAC-signed with a 15-min
    TTL. Without this table, an attacker who intercepts the email link
    (or finds it in a shared inbox) can replay it within 15 minutes
    to gain access. Once a token's hash is recorded here, `/verify`
    refuses to honour it again.

    Why hash, not the raw token: defence in depth. If this table ever
    leaks (DB backup compromise, etc.), the hashes are useless on
    their own — they can't be turned into valid session tokens. We
    only need equality lookups, so a one-way hash is sufficient.

    Cleanup: rows older than 24h can be safely deleted (well past the
    15-min token TTL). Not a hot path so no FK / index optimisation
    needed beyond the primary key.
    """

    __tablename__ = "consumed_magic_links"

    # SHA-256 hex of the magic-link token. 64 chars — collisions
    # mathematically impossible at our scale.
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)

    # When the token was consumed. Used by the cleanup sweep + for
    # forensic "when was this email-link clicked" lookups.
    consumed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, index=True,
    )

    # When the token would have expired naturally. Lets the cleanup
    # sweep drop rows once the TTL has lapsed — past that point
    # there's no way to replay even if the row were missing.
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )

    def __repr__(self) -> str:
        return f"<ConsumedMagicLink hash={self.token_hash[:12]}…>"


class DoNotSeed(Base):
    """Tombstone record marking a candidate ID that must NOT be
    re-seeded by `app.db.seed.seed_all()` on backend startup.

    Why this exists: the seed module inserts the canonical built-in
    candidates (Robin, Casey) on every uvicorn lifespan boot. Before
    this table, the seed's only guard was "row already exists" — so
    if an admin hard-deleted a candidate, the next deploy / restart
    would re-insert them from the *_BRIEF dict. Researcher reported
    this on 19 May 2026: deleted Robin, redeployed, Robin
    reappeared.

    Design choice — separate tombstone table rather than a
    `deleted_at` soft-delete column on `candidates`:

    - Hard delete is genuinely the right semantic for admin removal
      (the row needs to go: matches, feedback, CSVs all cascade-
      cleaned). A soft-delete column would leave a zombie row in
      `candidates` that every read query has to filter, forever.
    - This table is a tombstone: the candidate is gone, but we
      remember that it WAS deleted on purpose, so the seed knows
      to leave it alone.
    - Easy override path: if Eoin ever wants Robin back from the
      seed defaults, he just deletes the tombstone row — next
      startup re-seeds him from scratch.

    Populated by:
    - `DELETE /api/candidates/{id}` (hard delete admin endpoint) —
      inserts a tombstone right before deleting the candidate row.

    Read by:
    - `app.db.seed._upsert` — checks for a tombstone before
      inserting from a *_BRIEF dict.
    """

    __tablename__ = "do_not_seed"

    # The candidate.id that must never be re-seeded. Matches the
    # primary key type/length on candidates.id so a future FK is
    # cheap if we ever want one. We don't add the FK now because
    # the whole point is the candidates row is GONE.
    candidate_id: Mapped[str] = mapped_column(String(64), primary_key=True)

    # Server-side timestamp recording when the tombstone was placed.
    # Useful for audit ("when did Eoin actually delete Robin?")
    # and for any future "auto-expire tombstones after N months"
    # sweep, though no such sweep is planned.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow,
    )

    # The admin email that triggered the delete. Captured so the
    # tombstone is self-explanatory — if a future researcher
    # discovers a missing seed they can see who removed it and
    # ask. Nullable for safety (tombstones written by tooling
    # without an auth context).
    deleted_by: Mapped[Optional[str]] = mapped_column(
        String(320), nullable=True,
    )

    def __repr__(self) -> str:
        return (
            f"<DoNotSeed candidate_id={self.candidate_id!r} "
            f"deleted_by={self.deleted_by!r}>"
        )


class SourceRecommendation(Base):
    """Researcher-submitted suggestion for a new source / feedback
    on an existing pipeline.

    Powers the 4-week-after-deploy feedback loop: as researchers use
    the matcher in anger, they'll spot sources we don't cover ("we
    always check XYZ board, you don't") or gaps in result quality
    ("unadvertised results miss small-charity Surrey-based orgs").
    Each submission lands here; admin export endpoint pulls them
    all so Eoin can iterate.

    Fields:
    - `pipeline_type` — "advertised" or "unadvertised". Pre-set by
      the UI based on which tab the researcher was viewing when
      they hit the Suggest button.
    - `source_name` — optional name of the source being suggested
      (e.g. "Goodman Masson"). Blank for general feedback.
    - `source_url` — optional URL pointing at the source's
      live-roles page. Blank for general feedback.
    - `comment` — free-text. Where the actual signal lives.
    - `user_email` — researcher's email, auto-captured from the
      auth context.
    - `created_at` — set server-side.

    Why no FK to candidates: recommendations are pipeline-level
    feedback, not candidate-level. A researcher saying "we should
    scrape X" applies across all candidates.
    """

    __tablename__ = "source_recommendations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # Auto-captured from the auth dependency. Stored so admin export
    # can attribute submissions; useful for follow-up conversations
    # ("Jane Doe, can you tell me more about Pinpoint Resourcing?").
    user_email: Mapped[str] = mapped_column(String(254), nullable=False, index=True)

    # "advertised" or "unadvertised". Enum-shaped but stored as
    # plain string for migration simplicity; the API validates the
    # value before insert.
    pipeline_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)

    # Optional: the source name + URL the researcher is recommending.
    # Either both blank (= general feedback on the pipeline) or both
    # populated (= concrete source suggestion). The API doesn't enforce
    # this — the comment field carries the meaning either way.
    source_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    source_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)

    # The free-text feedback. Required — without it there's no signal.
    comment: Mapped[str] = mapped_column(Text, nullable=False)

    # Server-side timestamp. Used for sorting in admin export.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, index=True,
    )

    def __repr__(self) -> str:
        return (
            f"<SourceRecommendation id={self.id} "
            f"pipeline={self.pipeline_type} "
            f"by={self.user_email}>"
        )


# ---------------------------------------------------------------------
# Task #96 (20 May 2026) — UK charity registers in Postgres
# ---------------------------------------------------------------------
#
# Before this work, `filter_charities.py` loaded ~1.1 GB of CCEW JSON
# files into pandas DataFrames on every unadvertised run. That cost:
#   - 1-3 min wall-clock on the load + filter phase before any Sonnet
#     call fired (researcher stares at a silent progress bar).
#   - ~800 MB RAM peak during the pandas filtering, which capped the
#     Fly machine at shared-cpu-2x / 4GB and limited unadvertised
#     scoring concurrency to 4 (Playwright memory headroom).
#
# Moving the registers into Postgres lets us:
#   - Replace the load+filter phase with a single SQL query (returns
#     in ~5 sec instead of 1-3 min).
#   - Free the 800 MB RAM peak, enabling higher Playwright concurrency
#     (4 → 6-8) and eventually a smaller VM (back to shared-cpu-1x).
#   - Support multi-researcher concurrency cleanly (a single Postgres
#     index serves many concurrent filter queries; pandas-per-pipeline
#     doesn't).
#
# Schema choice — three tables mirroring the CCEW publicextract files:
#   - charity_register             (one row per organisation_number)
#   - charity_classification       (M2M: charity × What/Who/How code)
#   - charity_area_of_operation    (M2M-ish: charity × geographic area)
#
# OSCR (Scotland) and CCNI (Northern Ireland) data lives in
# charity_register too with a `register_source` discriminator column,
# so the filter query can target a single source or all three.
#
# Indexing:
#   - charity_register has a partial index on (linked_charity_number,
#     charity_registration_status, latest_income) WHERE linked = 0,
#     which is the hot path for the "active + main + small" filter.
#   - GIN trigram indexes on charity_name + charity_activities +
#     geographic_area_description, since filter_charities matches
#     these with regex (`~*` operator).
#
# Ingestion: one-off via `scripts/import_charity_register.py`. Idempotent
# (UPSERT by primary key) so re-running with a fresh CCEW JSON dump
# updates the rows without duplicating. Runs in ~3-5 min for the
# CCEW data on a Fly Postgres instance.

class CharityRegister(Base):
    """One row per UK charity organisation. The PK is
    `organisation_number` — a CCEW-internal ID that uniquely
    identifies each entity (a parent charity plus any linked
    sub-charities each get their own organisation_number).

    `registered_charity_number` + `linked_charity_number` together
    correspond to what humans usually call "the charity number" —
    `linked_charity_number = 0` means the parent (main) registration,
    `> 0` means a sub-charity under the parent.

    `register_source` discriminator lets a single table hold CCEW
    (England + Wales), OSCR (Scotland), and CCNI (Northern Ireland)
    rows side by side. The matcher filters on this so a researcher
    can opt into / out of specific registers per candidate.
    """

    __tablename__ = "charity_register"

    organisation_number: Mapped[int] = mapped_column(
        Integer, primary_key=True,
    )

    # Stable charity-number key + linked-charity discriminator (0 =
    # main, >0 = sub-charity under the parent registration).
    registered_charity_number: Mapped[int] = mapped_column(
        Integer, nullable=False, index=True,
    )
    linked_charity_number: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0,
    )

    charity_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # "Registered" / "Removed" / occasionally other values. The matcher
    # filters out "Removed" — historic registrations no longer relevant.
    charity_registration_status: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True,
    )

    # Income in pounds. Nullable because newly-registered charities
    # haven't filed their first return yet. The filter treats NULL as
    # "below the cap" (the charity is small enough to be worth scanning).
    latest_income: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True,
    )

    # Public-facing website. The unadvertised scan won't fire for
    # charities with NULL here.
    charity_contact_web: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True,
    )

    # Free-text description of the charity's activities. Searched
    # with regex alongside charity_name when matching cause keywords —
    # catches charities whose NAME doesn't mention the cause but
    # whose activities text does (e.g. "Children's Society" doesn't
    # contain "cyber" but its activities mention online safety).
    charity_activities: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True,
    )

    # Source register — "CCEW" / "OSCR" / "CCNI". Lets one query
    # constrain to a specific register or pull from all three.
    register_source: Mapped[str] = mapped_column(
        String(8), nullable=False, default="CCEW",
    )

    def __repr__(self) -> str:
        return (
            f"<CharityRegister org={self.organisation_number} "
            f"crn={self.registered_charity_number} "
            f"name={self.charity_name!r}>"
        )


class CharityClassification(Base):
    """CCEW's "What / Who / How" classification codes per charity.

    A charity can have multiple classifications. The matcher uses
    these to narrow the candidate-relevance shortlist (e.g. "give me
    charities with What=109 Arts AND Who=201 Young People").
    """

    __tablename__ = "charity_classification"

    # Composite PK: each (organisation, type, code) triple is unique.
    # `organisation_number` is the join key back to CharityRegister.
    organisation_number: Mapped[int] = mapped_column(
        Integer, primary_key=True,
    )
    classification_type: Mapped[str] = mapped_column(
        String(16), primary_key=True,
    )  # "What" / "Who" / "How"
    classification_code: Mapped[int] = mapped_column(
        Integer, primary_key=True,
    )

    # Denormalised charity number for query convenience (avoids a
    # join back to charity_register on the hot lookup path).
    registered_charity_number: Mapped[int] = mapped_column(
        Integer, nullable=False, index=True,
    )

    classification_description: Mapped[Optional[str]] = mapped_column(
        String(200), nullable=True,
    )

    def __repr__(self) -> str:
        return (
            f"<CharityClassification org={self.organisation_number} "
            f"{self.classification_type}={self.classification_code}>"
        )


class CharityAreaOfOperation(Base):
    """Geographic area(s) a charity operates in. A charity typically
    has multiple — e.g. "Throughout England And Wales" plus a specific
    county or city.

    The matcher uses regex on `geographic_area_description` to match
    a candidate's geography (surrey, london, uk-wide etc.).
    """

    __tablename__ = "charity_area_of_operation"

    # Composite PK — same (organisation, description) row should appear
    # only once even if CCEW sends duplicates on a fresh extract.
    organisation_number: Mapped[int] = mapped_column(
        Integer, primary_key=True,
    )
    geographic_area_description: Mapped[str] = mapped_column(
        String(500), primary_key=True,
    )

    # Denormalised for query convenience (same reasoning as
    # CharityClassification.registered_charity_number).
    registered_charity_number: Mapped[int] = mapped_column(
        Integer, nullable=False, index=True,
    )

    geographic_area_type: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True,
    )

    welsh_ind: Mapped[Optional[bool]] = mapped_column(
        Boolean, nullable=True,
    )

    def __repr__(self) -> str:
        return (
            f"<CharityAreaOfOperation org={self.organisation_number} "
            f"area={self.geographic_area_description!r}>"
        )



class GeneralFeedback(Base):
    """Free-text feedback inbox for researchers — bugs, feature
    requests, surprises, anything that doesn't fit the two narrower
    feedback surfaces.

    Distinct from `MatchFeedback` (thumbs-up/down on a specific match)
    and `SourceRecommendation` (source suggestions from the Sources
    panel). This is the catch-all "what's on your mind?" channel,
    submitted via a floating FAB on every authed page.

    Lifecycle:
    - `status='new'` — freshly submitted, counts towards the admin
      header badge.
    - `status='actioned'` — admin marked it done, drops out of the
      default admin inbox view.

    Hard delete is available via the admin DELETE endpoint for spam
    / accidents — no soft-delete column because actioned-and-kept is
    the normal "done" state and we don't want a third hidden state.
    """

    __tablename__ = "general_feedback"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    # Who submitted it. Captured from the auth context, not the
    # client. Email is our stable identity under magic-link auth.
    user_email: Mapped[str] = mapped_column(String(320), nullable=False)

    # The feedback itself. Required, capped at 5000 chars by the API
    # to prevent runaway payloads; the column is TEXT so a tighter
    # cap can be relaxed without a migration if a researcher ever
    # writes a war-and-peace bug report.
    text: Mapped[str] = mapped_column(Text, nullable=False)

    # The URL path the researcher was on when they hit submit
    # (e.g. "/candidates/casey"). Optional — gives the admin context
    # for "this comment is about X page" without making the
    # researcher describe where they were.
    page_url: Mapped[Optional[str]] = mapped_column(
        String(500), nullable=True,
    )

    # Optional FK to candidates.id — populated when the researcher
    # was on a candidate page when they submitted. ondelete=SET NULL
    # so deleting a candidate doesn't take their associated feedback
    # with it (the feedback might still be actionable: "the brief
    # form is confusing").
    candidate_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("candidates.id", ondelete="SET NULL"),
        nullable=True,
    )

    # Lifecycle marker. 'new' on insert (server default), 'actioned'
    # once the admin marks it done. Plain string for extension
    # without a migration — a future 'wontfix' / 'in_progress' tier
    # is a one-line change.
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="new", server_default="new", index=True,
    )

    # Admin's internal notes on the item. Optional — most feedback
    # gets actioned without needing a written response.
    admin_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow,
    )

    def __repr__(self) -> str:
        return (
            f"<GeneralFeedback id={self.id} "
            f"user={self.user_email!r} "
            f"status={self.status!r}>"
        )


class ShortlistItem(Base):
    """A role or charity a researcher has shortlisted for a candidate.

    Added 3 Nov 2026 with the redesign. The researcher's last step is
    curating the handful of roles to put forward; until now that lived
    in their head or a separate document. Shortlists are shared by the
    team (one per candidate), not per researcher, so a colleague
    picking up the candidate sees the same list.

    The match itself lives in CSV/`matches` rows that are rewritten on
    every run, so the item carries a snapshot of what the researcher
    saw (title, organisation, link, score) rather than a foreign key to
    a match row. `match_key` is the same stable key feedback uses: the
    role URL for recruiter-website roles, the charity number for
    charity-website matches.
    """

    __tablename__ = "shortlist_items"
    __table_args__ = (
        UniqueConstraint(
            "candidate_id",
            "match_key",
            "match_type",
            name="uq_shortlist_candidate_key_type",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    candidate_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("candidates.id"), nullable=False, index=True,
    )
    match_key: Mapped[str] = mapped_column(String(500), nullable=False)
    match_type: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    organisation: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    url: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    closing_date: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    added_by: Mapped[str] = mapped_column(String(320), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow,
    )
