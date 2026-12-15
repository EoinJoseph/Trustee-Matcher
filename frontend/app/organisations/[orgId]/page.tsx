// Organisation detail page (task #138).
//
// Shows the candidates inside a single organisation. Each row is
// a card with the candidate's name + headline, plus the
// Archive/Delete quick actions that exist on the flat candidates
// list page (task #117). Clicking a card navigates into the
// existing per-candidate page.

"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import type React from "react";
import { useEffect, useRef, useState } from "react";

import Header from "@/components/Header";
import {
  ApiError,
  archiveCandidate,
  deleteCandidate,
  deleteOrganisation,
  getCurrentUser,
  getOrganisation,
  unarchiveCandidate,
  updateOrganisation,
} from "@/lib/api";
import type { OrganisationDetail } from "@/lib/api";
import { ownerName } from "@/lib/format";

const DEFAULT_CHIP_COLOR = "#9CA3AF";
const UNASSIGNED_ORG_ID = "unassigned";

type CandidateRow = OrganisationDetail["candidates"][number];
type Tab = "active" | "archived";

function truncate(text: string, max = 140): string {
  if (text.length <= max) return text;
  return text.slice(0, max).trimEnd() + "…";
}

// Readable text colour on an organisation's chosen colour.
function inkOn(hex: string): string {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return "#111110";
  const n = parseInt(m[1], 16);
  const [r, g, b] = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((c) => {
    const x = c / 255;
    return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.18 ? "#111110" : "#F4F3EE";
}

function formatArchivedDate(iso: string): string {
  try {
    return new Date(iso).toLocaleDateString("en-GB", {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  } catch {
    return iso;
  }
}

export default function OrganisationDetailPage() {
  const router = useRouter();
  const params = useParams();
  const orgId = (params?.orgId as string) || "";

  const [email, setEmail] = useState<string | null>(null);
  const [isAdmin, setIsAdmin] = useState<boolean>(false);
  const [org, setOrg] = useState<OrganisationDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [rowActionInFlight, setRowActionInFlight] = useState<string | null>(
    null,
  );
  const [pendingDelete, setPendingDelete] = useState<CandidateRow | null>(
    null,
  );
  const [rowActionError, setRowActionError] = useState<string | null>(null);

  // Task #155 — Active / Archived tab toggle. Default to Active so the
  // common case (researcher checking who's still being worked on) is
  // one fewer click. Filtering happens client-side because
  // OrganisationDetail already returns ALL candidates and the rows are
  // small — no need for a backend round-trip per tab switch.
  const [tab, setTab] = useState<Tab>("active");

  // Edit-org inline form state. Toggled by an Edit button in the
  // header — name + colour, hitting Save calls PATCH. 'unassigned'
  // can't be edited via this UI (we hide the button) so the seed
  // row signal stays obvious.
  const [editing, setEditing] = useState(false);
  const [editName, setEditName] = useState("");
  const [editColor, setEditColor] = useState(DEFAULT_CHIP_COLOR);
  // Optional base64 data URL for the edit form. Mirrors the create
  // form on /organisations. `editLogoTouched` tracks whether the
  // user has changed the field this edit session — only then do we
  // send `logo_image` in the PATCH payload (PATCH semantics: omit
  // -> leave unchanged).
  const [editLogoImage, setEditLogoImage] = useState<string | null>(null);
  const [editLogoTouched, setEditLogoTouched] = useState(false);
  const [editLogoError, setEditLogoError] = useState<string | null>(null);
  // Drag-and-drop UX state for the logo drop zone. Mirrors the
  // create form on /organisations.
  const [editIsDragging, setEditIsDragging] = useState(false);
  const editFileInputRef = useRef<HTMLInputElement>(null);
  const [savingEdit, setSavingEdit] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);

  // Delete-org confirm modal state. Backend reassigns candidates to
  // 'unassigned' automatically; the modal copy mirrors that promise
  // so the researcher knows nothing gets lost.
  const [pendingOrgDelete, setPendingOrgDelete] = useState(false);
  const [orgDeleting, setOrgDeleting] = useState(false);
  const [orgDeleteError, setOrgDeleteError] = useState<string | null>(null);

  useEffect(() => {
    if (!orgId) return;
    Promise.all([getCurrentUser(), getOrganisation(orgId)])
      .then(([user, detail]) => {
        setEmail(user.email);
        setIsAdmin(Boolean(user.is_admin));
        setOrg(detail);
      })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        if (err instanceof ApiError && err.status === 404) {
          setError(`Organisation "${orgId}" not found.`);
          return;
        }
        setError(
          err instanceof Error
            ? err.message
            : "Could not load organisation.",
        );
      });
  }, [orgId, router]);

  async function handleArchive(candidateId: string) {
    setRowActionError(null);
    setRowActionInFlight(candidateId);
    const previous = org;
    setOrg((prev) =>
      prev
        ? { ...prev, candidates: prev.candidates.filter((c) => c.id !== candidateId) }
        : prev,
    );
    try {
      await archiveCandidate(candidateId);
    } catch (err) {
      setOrg(previous);
      setRowActionError(
        err instanceof Error
          ? `Couldn't archive: ${err.message}`
          : "Couldn't archive that candidate.",
      );
    } finally {
      setRowActionInFlight(null);
    }
  }

  async function handleUnarchive(candidateId: string) {
    setRowActionError(null);
    setRowActionInFlight(candidateId);
    try {
      await unarchiveCandidate(candidateId);
      // Refresh the list so the unarchived row visibly appears with
      // its archived banner removed.
      const refreshed = await getOrganisation(orgId);
      setOrg(refreshed);
    } catch (err) {
      setRowActionError(
        err instanceof Error
          ? `Couldn't restore: ${err.message}`
          : "Couldn't restore that candidate.",
      );
    } finally {
      setRowActionInFlight(null);
    }
  }

  async function handleDeleteConfirmed(candidate: CandidateRow) {
    setRowActionError(null);
    setRowActionInFlight(candidate.id);
    const previous = org;
    setOrg((prev) =>
      prev
        ? { ...prev, candidates: prev.candidates.filter((c) => c.id !== candidate.id) }
        : prev,
    );
    try {
      if (candidate.archived_at == null) {
        await archiveCandidate(candidate.id);
      }
      await deleteCandidate(candidate.id);
      setPendingDelete(null);
    } catch (err) {
      setOrg(previous);
      const msg =
        err instanceof ApiError && err.status === 403
          ? "You don't have permission to delete candidates."
          : err instanceof Error
            ? `Couldn't delete: ${err.message}`
            : "Couldn't delete that candidate.";
      setRowActionError(msg);
      setPendingDelete(null);
    } finally {
      setRowActionInFlight(null);
    }
  }

  function startEditing() {
    if (!org) return;
    setEditName(org.name);
    setEditColor(org.logo_color || DEFAULT_CHIP_COLOR);
    setEditLogoImage(org.logo_image || null);
    setEditLogoTouched(false);
    setEditLogoError(null);
    setEditError(null);
    setEditing(true);
  }

  function cancelEditing() {
    setEditing(false);
    setEditError(null);
    setEditLogoError(null);
    setEditLogoTouched(false);
  }

  function handleEditLogoFileChange(
    e: React.ChangeEvent<HTMLInputElement>,
  ) {
    const file = e.target.files?.[0];
    if (!file) return;
    if (file.size > 200 * 1024) {
      setEditLogoError("Image is too large (max 200KB).");
      e.target.value = "";
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      setEditLogoImage(reader.result as string);
      setEditLogoTouched(true);
      setEditLogoError(null);
    };
    reader.onerror = () => {
      setEditLogoError("Could not read that file.");
    };
    reader.readAsDataURL(file);
  }

  // Drag-and-drop handler for the edit form. Mirrors
  // handleEditLogoFileChange (200KB cap, FileReader -> data URL)
  // AND sets editLogoTouched so the PATCH payload includes
  // logo_image when the user drops a new file.
  function handleEditLogoDrop(e: React.DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setEditIsDragging(false);
    const file = e.dataTransfer.files?.[0];
    if (!file) return;
    if (file.size > 200 * 1024) {
      setEditLogoError("Image is too large (max 200KB).");
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      setEditLogoImage(reader.result as string);
      setEditLogoTouched(true);
      setEditLogoError(null);
    };
    reader.onerror = () => {
      setEditLogoError("Could not read that file.");
    };
    reader.readAsDataURL(file);
  }

  async function handleSaveEdit(e: React.FormEvent) {
    e.preventDefault();
    if (!org) return;
    const name = editName.trim();
    if (!name) {
      setEditError("Name can't be empty.");
      return;
    }
    setSavingEdit(true);
    setEditError(null);
    try {
      // Only include logo_image in the PATCH if the user touched
      // the field this session — backend treats omission as
      // "leave unchanged" via `model_fields_set`. An empty string
      // explicitly clears.
      const payload: {
        name: string;
        logo_color: string;
        logo_image?: string | null;
      } = { name, logo_color: editColor };
      if (editLogoTouched) {
        payload.logo_image = editLogoImage ?? "";
      }
      await updateOrganisation(org.id, payload);
      const refreshed = await getOrganisation(org.id);
      setOrg(refreshed);
      setEditing(false);
      setEditLogoTouched(false);
    } catch (err) {
      setEditError(
        err instanceof ApiError
          ? `${err.detail} (${err.status})`
          : err instanceof Error
            ? err.message
            : "Could not update organisation.",
      );
    } finally {
      setSavingEdit(false);
    }
  }

  async function handleDeleteOrgConfirmed() {
    if (!org) return;
    setOrgDeleting(true);
    setOrgDeleteError(null);
    try {
      await deleteOrganisation(org.id);
      router.replace("/organisations");
    } catch (err) {
      setOrgDeleteError(
        err instanceof ApiError
          ? `${err.detail} (${err.status})`
          : err instanceof Error
            ? err.message
            : "Could not delete organisation.",
      );
      setOrgDeleting(false);
    }
  }

  if (email === null && error === null) {
    return (
      <main className="flex min-h-screen items-center justify-center">
        <p className="text-tu-slate">Loading…</p>
      </main>
    );
  }

  return (
    <>
      <Header email={email || undefined} isAdmin={isAdmin} />
      <main className="mx-auto max-w-[1320px] px-4 pb-16 pt-8 sm:px-6 lg:px-10">
        <nav aria-label="Breadcrumb" className="flex items-center gap-2 text-[13px] text-tu-slate">
          <Link href="/organisations" className="hover:text-tu-ink">Home</Link>
          {org ? (
            <>
              <span aria-hidden="true">/</span>
              <span className="font-semibold text-tu-ink">{org.name}</span>
            </>
          ) : null}
        </nav>

        {error ? (
          <div className="mt-4 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-800">
            {error}
          </div>
        ) : null}

        {org ? (
          <>
            {editing ? (
              <form
                onSubmit={handleSaveEdit}
                className="mt-4 mb-6 card p-4 shadow-sm"
              >
                <div className="flex flex-wrap items-end gap-3">
                  <div className="flex-1 min-w-[200px]">
                    <label className="block text-xs font-medium text-tu-slate">
                      Organisation name
                    </label>
                    <input
                      type="text"
                      value={editName}
                      onChange={(e) => setEditName(e.target.value)}
                      required
                      autoFocus
                      className="mt-1 w-full rounded-md border border-tu-lineStrong px-3 py-2 text-sm shadow-sm"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-tu-slate">
                      Colour
                    </label>
                    <input
                      type="color"
                      value={editColor}
                      onChange={(e) => setEditColor(e.target.value)}
                      className="mt-1 h-10 w-16 cursor-pointer rounded-md border border-tu-line bg-white"
                    />
                  </div>
                  <div className="flex-1 min-w-[220px]">
                    <label className="block text-xs font-medium text-tu-slate">
                      Logo image (optional)
                    </label>
                    {/* Drag-and-drop zone — mirrors the create form on
                        /organisations. Click-to-browse still works via
                        the hidden input referenced by editFileInputRef. */}
                    <div
                      onDragOver={(e) => {
                        e.preventDefault();
                        setEditIsDragging(true);
                      }}
                      onDragLeave={(e) => {
                        e.preventDefault();
                        setEditIsDragging(false);
                      }}
                      onDrop={handleEditLogoDrop}
                      onClick={() => editFileInputRef.current?.click()}
                      className={`relative mt-1 cursor-pointer rounded-lg border-2 border-dashed px-4 py-6 text-center transition-colors ${
                        editIsDragging
                          ? "border-tu-yellow bg-tu-yellow/10"
                          : "border-tu-line bg-white hover:bg-tu-mist/50"
                      }`}
                    >
                      <input
                        ref={editFileInputRef}
                        type="file"
                        accept="image/png,image/jpeg,image/gif,image/webp,image/svg+xml"
                        onChange={handleEditLogoFileChange}
                        className="hidden"
                      />
                      {editLogoImage ? (
                        <div className="flex items-center justify-center gap-4">
                          {/* eslint-disable-next-line @next/next/no-img-element */}
                          <img
                            src={editLogoImage}
                            alt="Logo preview"
                            className="h-16 w-16 rounded border border-tu-line bg-white object-contain"
                          />
                          <div className="text-left">
                            <p className="text-sm font-medium text-tu-ink">
                              Logo selected
                            </p>
                            <p className="text-xs text-tu-slate">
                              Click or drop to replace
                            </p>
                            <button
                              type="button"
                              onClick={(e) => {
                                // Stop click from re-opening the file
                                // picker on the parent drop zone.
                                e.stopPropagation();
                                setEditLogoImage(null);
                                // Touched=true so PATCH clears the logo
                                // on the backend (omit -> leave unchanged).
                                setEditLogoTouched(true);
                                setEditLogoError(null);
                              }}
                              className="mt-1 text-xs text-red-700 hover:underline"
                            >
                              Remove logo
                            </button>
                          </div>
                        </div>
                      ) : (
                        <div className="text-tu-slate">
                          <p className="text-sm font-medium text-tu-ink">
                            {editIsDragging
                              ? "Drop the logo here"
                              : "Drop logo here or click to browse"}
                          </p>
                          <p className="mt-1 text-xs">
                            PNG, JPG, GIF, WebP, or SVG · max 200KB
                          </p>
                        </div>
                      )}
                    </div>
                    {editLogoError ? (
                      <p className="mt-1 text-xs text-red-700">{editLogoError}</p>
                    ) : null}
                  </div>
                  <button
                    type="submit"
                    disabled={savingEdit || !editName.trim()}
                    className="rounded-md bg-tu-ink px-4 py-2 text-sm font-semibold text-white shadow-sm transition-colors hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {savingEdit ? "Saving…" : "Save"}
                  </button>
                  <button
                    type="button"
                    onClick={cancelEditing}
                    disabled={savingEdit}
                    className="btn-secondary"
                  >
                    Cancel
                  </button>
                </div>
                {editError ? (
                  <p className="mt-2 text-sm text-red-700">{editError}</p>
                ) : null}
              </form>
            ) : (
              <section className="card mb-8 mt-5 flex animate-fade-up flex-wrap items-center gap-6 p-6 sm:p-8">
                {org.logo_image ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    src={org.logo_image}
                    alt=""
                    className="h-[72px] w-[72px] shrink-0 rounded-2xl border border-tu-line bg-white object-contain p-1"
                  />
                ) : (
                  <span
                    aria-hidden
                    className="grid h-[72px] w-[72px] shrink-0 place-items-center rounded-2xl font-display text-2xl font-extrabold"
                    style={{
                      backgroundColor: org.logo_color || DEFAULT_CHIP_COLOR,
                      color: inkOn(org.logo_color || DEFAULT_CHIP_COLOR),
                    }}
                  >
                    {org.name
                      .split(/\s+/)
                      .filter((w) => /^[A-Za-z]/.test(w))
                      .slice(0, 2)
                      .map((w) => w[0].toUpperCase())
                      .join("")}
                  </span>
                )}
                <div className="flex min-w-0 flex-1 flex-col gap-2">
                  <p className="eyebrow m-0">Organisation</p>
                  <h1 className="m-0 truncate">{org.name}</h1>
                  <p className="m-0 flex flex-wrap gap-x-5 gap-y-1 text-sm text-tu-slate">
                    <span>
                      <b className="font-semibold text-tu-ink tabular-nums">
                        {org.candidates.filter((c) => c.archived_at == null).length}
                      </b>{" "}
                      active
                    </span>
                    <span>
                      <b className="font-semibold text-tu-ink tabular-nums">
                        {org.candidates.filter((c) => c.archived_at != null).length}
                      </b>{" "}
                      archived
                    </span>
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Link
                    href={`/candidates/new?org=${encodeURIComponent(org.id)}`}
                    className="btn-primary"
                  >
                    New candidate
                  </Link>
                  {org.id !== UNASSIGNED_ORG_ID ? (
                    <>
                      <button type="button" onClick={startEditing} className="btn-secondary">
                        Edit
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setOrgDeleteError(null);
                          setPendingOrgDelete(true);
                        }}
                        className="btn-ghost text-tu-danger"
                      >
                        Delete
                      </button>
                    </>
                  ) : null}
                </div>
              </section>
            )}

            {rowActionError ? (
              <div className="mb-3 rounded-md border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">
                {rowActionError}
              </div>
            ) : null}

            {/* Task #155 — Active / Archived tab toggle. Mirrors the
                pattern from the old /candidates flat list. The count
                badge in the org header above shows the TOTAL across
                both tabs; the count next to each tab below is the
                per-tab count so the user sees which bucket has rows. */}
            {(() => {
              const activeCands = org.candidates.filter(
                (c) => c.archived_at == null,
              );
              const archivedCands = org.candidates.filter(
                (c) => c.archived_at != null,
              );
              const visible = tab === "active" ? activeCands : archivedCands;
              return (
                <>
                  <div className="mb-5 flex items-center gap-6 border-b border-tu-line" role="tablist">
                    <button
                      type="button"
                      onClick={() => setTab("active")}
                      role="tab"
                      aria-selected={tab === "active"}
                      className={`relative -mb-px inline-flex items-center gap-2 pb-3 text-[15px] font-semibold transition-colors ${
                        tab === "active"
                          ? "text-tu-ink after:absolute after:inset-x-0 after:bottom-0 after:h-[3px] after:rounded-t after:bg-tu-yellow"
                          : "text-tu-slate hover:text-tu-ink"
                      }`}
                    >
                      Active
                      <span className="rounded-full bg-tu-sunken px-1.5 text-xs leading-[18px] text-tu-slate">{activeCands.length}</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => setTab("archived")}
                      role="tab"
                      aria-selected={tab === "archived"}
                      className={`relative -mb-px inline-flex items-center gap-2 pb-3 text-[15px] font-semibold transition-colors ${
                        tab === "archived"
                          ? "text-tu-ink after:absolute after:inset-x-0 after:bottom-0 after:h-[3px] after:rounded-t after:bg-tu-yellow"
                          : "text-tu-slate hover:text-tu-ink"
                      }`}
                    >
                      Archived
                      <span className="rounded-full bg-tu-sunken px-1.5 text-xs leading-[18px] text-tu-slate">{archivedCands.length}</span>
                    </button>
                  </div>

                  {visible.length === 0 && tab === "active" ? (
                    <div className="card flex flex-col items-center gap-4 px-6 py-14 text-center">
                      <span className="grid h-14 w-14 place-items-center rounded-full bg-tu-yellow">
                        <svg viewBox="0 0 24 24" aria-hidden="true" className="h-7 w-7 fill-none stroke-tu-ink stroke-[1.75]">
                          <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM19 8v6M22 11h-6" strokeLinecap="round" strokeLinejoin="round" />
                        </svg>
                      </span>
                      <div className="flex max-w-[420px] flex-col gap-1">
                        <h3 className="m-0 text-lg">No candidates yet</h3>
                        <p className="m-0 text-sm leading-6 text-tu-slate">
                          Add the first candidate for {org.name} and the matcher will start ranking trustee roles for them.
                        </p>
                      </div>
                      <Link href={`/candidates/new?org=${encodeURIComponent(org.id)}`} className="btn-primary">
                        New candidate
                      </Link>
                    </div>
                  ) : visible.length === 0 && tab === "archived" ? (
                    <p className="card m-0 px-6 py-10 text-center text-sm text-tu-slate">
                      Nothing archived. Archived candidates are kept here, out of the way, until you restore or delete them.
                    </p>
                  ) : (
                    <ul className="card flex flex-col overflow-hidden">
                      {visible.map((c) => {
                  const isPending = rowActionInFlight === c.id;
                  return (
                    <li key={c.id}>
                      <div className="group border-b border-tu-line px-6 py-4 transition-colors last:border-b-0 hover:bg-tu-mist">
                        <div className="flex items-center justify-between gap-4">
                          <Link
                            href={`/candidates/${encodeURIComponent(c.id)}`}
                            className="flex min-w-0 flex-1 items-center gap-4"
                          >
                            <span
                              aria-hidden
                              className="grid h-10 w-10 shrink-0 place-items-center rounded-full font-display text-sm font-bold"
                              style={{
                                backgroundColor: org.logo_color || "#EFEFEA",
                                color: org.logo_color ? inkOn(org.logo_color) : "#111110",
                              }}
                            >
                              {c.name
                                .split(/\s+/)
                                .slice(0, 2)
                                .map((w) => (w[0] || "").toUpperCase())
                                .join("")}
                            </span>
                            <div className="min-w-0 flex-1">
                              <div className="flex items-center gap-2">
                                <h2 className="m-0 font-sans text-base font-semibold leading-[22px] tracking-normal">
                                  {c.name}
                                </h2>
                                {c.archived_at ? (
                                  <span className="rounded-full bg-tu-mist px-2 py-0.5 text-xs font-medium text-tu-slate">
                                    Archived
                                    {c.archived_at
                                      ? ` · ${formatArchivedDate(c.archived_at)}`
                                      : ""}
                                  </span>
                                ) : null}
                              </div>
                              {isAdmin && c.owner_email ? (
                                <span className="mb-0.5 inline-block rounded-full bg-tu-wash px-2 py-0.5 text-[11px] font-semibold text-tu-onWash" title={c.owner_email}>
                                  {ownerName(c.owner_email)}
                                </span>
                              ) : null}
                              <p className="m-0 truncate text-[13px] text-tu-slate">
                                {truncate(c.headline) || "No headline yet"}
                              </p>
                            </div>
                            {c.updated_at ? (
                              <span className="hidden shrink-0 text-[13px] text-tu-subtle sm:block">
                                Updated {formatArchivedDate(c.updated_at)}
                              </span>
                            ) : null}
                          </Link>
                          <div className="flex shrink-0 items-center gap-2 transition-opacity md:opacity-0 md:focus-within:opacity-100 md:group-hover:opacity-100">
                            {c.archived_at == null ? (
                              <button
                                type="button"
                                onClick={() => handleArchive(c.id)}
                                disabled={isPending}
                                className="btn-secondary btn-sm"
                              >
                                {isPending ? "…" : "Archive"}
                              </button>
                            ) : (
                              <button
                                type="button"
                                onClick={() => handleUnarchive(c.id)}
                                disabled={isPending}
                                className="btn-secondary btn-sm"
                              >
                                {isPending ? "…" : "Restore"}
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => setPendingDelete(c)}
                              disabled={isPending}
                              className="btn-danger btn-sm"
                            >
                              Delete
                            </button>
                          </div>
                        </div>
                      </div>
                    </li>
                          );
                        })}
                      </ul>
                    )}
                </>
              );
            })()}
          </>
        ) : null}

        {pendingDelete ? (
          <ConfirmModal
            title={`Delete ${pendingDelete.name}?`}
            body={
              <>
                This permanently deletes{" "}
                <strong>{pendingDelete.name}</strong>, all their match
                history, and all feedback. It can&apos;t be undone. If
                you only want to hide them, use <strong>Archive</strong>{" "}
                instead.
              </>
            }
            confirmLabel={
              rowActionInFlight === pendingDelete.id ? "Deleting…" : "Delete"
            }
            confirmDisabled={rowActionInFlight === pendingDelete.id}
            onConfirm={() => handleDeleteConfirmed(pendingDelete)}
            onCancel={() => setPendingDelete(null)}
          />
        ) : null}

        {pendingOrgDelete && org ? (
          <ConfirmModal
            title={`Delete organisation "${org.name}"?`}
            body={
              <>
                This deletes the <strong>{org.name}</strong> organisation.{" "}
                {org.candidates.length > 0 ? (
                  <>
                    The{" "}
                    <strong>
                      {org.candidates.length}{" "}
                      {org.candidates.length === 1
                        ? "candidate"
                        : "candidates"}
                    </strong>{" "}
                    inside will move to <strong>Unassigned</strong>, not be
                    deleted. You can re-organise them afterwards.
                  </>
                ) : (
                  <>The organisation has no candidates, nothing to move.</>
                )}
                {orgDeleteError ? (
                  <span className="mt-2 block text-red-700">
                    {orgDeleteError}
                  </span>
                ) : null}
              </>
            }
            confirmLabel={orgDeleting ? "Deleting…" : "Delete organisation"}
            confirmDisabled={orgDeleting}
            onConfirm={handleDeleteOrgConfirmed}
            onCancel={() => {
              if (orgDeleting) return;
              setPendingOrgDelete(false);
              setOrgDeleteError(null);
            }}
          />
        ) : null}
      </main>
    </>
  );
}

function ConfirmModal({
  title,
  body,
  confirmLabel,
  confirmDisabled,
  onConfirm,
  onCancel,
}: {
  title: string;
  body: React.ReactNode;
  confirmLabel: string;
  confirmDisabled?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="w-full max-w-md rounded-lg bg-white p-6 shadow-xl">
        <h2 className="mb-3 text-lg font-semibold text-tu-ink">{title}</h2>
        <div className="mb-5 text-sm text-tu-ink">{body}</div>
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            disabled={confirmDisabled}
            className="btn-secondary"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={confirmDisabled}
            className="rounded-md bg-red-600 px-4 py-2 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
