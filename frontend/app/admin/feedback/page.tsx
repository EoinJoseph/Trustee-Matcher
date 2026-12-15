// Admin inbox for general feedback.
//
// Lists rows from /api/feedback/general newest first. Each row has
// inline controls to mark-as-actioned, add admin notes, and delete.
// Non-admins are redirected to /organisations rather than seeing the
// 403 from the API.

"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";

import Header from "@/components/Header";
import {
  ApiError,
  deleteGeneralFeedback,
  getCurrentUser,
  listGeneralFeedback,
  updateGeneralFeedback,
} from "@/lib/api";
import type {
  GeneralFeedbackFilter,
} from "@/lib/api";
import type { GeneralFeedbackRow } from "@/lib/types";

function formatRelative(iso: string): string {
  try {
    const then = new Date(iso).getTime();
    const now = Date.now();
    const seconds = Math.max(0, Math.round((now - then) / 1000));
    if (seconds < 60) return "just now";
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return `${minutes} min${minutes === 1 ? "" : "s"} ago`;
    const hours = Math.round(minutes / 60);
    if (hours < 24) return `${hours} hour${hours === 1 ? "" : "s"} ago`;
    const days = Math.round(hours / 24);
    if (days < 7) return `${days} day${days === 1 ? "" : "s"} ago`;
    return new Date(iso).toLocaleDateString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  } catch {
    return iso;
  }
}

export default function AdminFeedbackPage() {
  const router = useRouter();

  const [email, setEmail] = useState<string | null>(null);
  const [isAdmin, setIsAdmin] = useState<boolean>(false);
  const [rows, setRows] = useState<GeneralFeedbackRow[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  // "Show new only" toggle. Maps to filter=open (which the API
  // resolves to status='new'). When off we send filter=all.
  const [showNewOnly, setShowNewOnly] = useState<boolean>(true);

  // Per-row state — notes draft + delete-confirm + saving spinners.
  // Keyed by row id so multiple rows can be edited concurrently.
  const [notesDraft, setNotesDraft] = useState<Record<number, string>>({});
  const [notesOpen, setNotesOpen] = useState<Record<number, boolean>>({});
  const [savingRow, setSavingRow] = useState<Record<number, boolean>>({});
  const [confirmDelete, setConfirmDelete] = useState<number | null>(null);

  // 1. Auth + admin gate. Non-admin sign-in gets bounced to the
  //    landing page — the API would 403 anyway, but the redirect is
  //    friendlier than a flash of "Forbidden" on screen.
  useEffect(() => {
    getCurrentUser()
      .then((u) => {
        setEmail(u.email);
        const admin = Boolean(u.is_admin);
        setIsAdmin(admin);
        if (!admin) {
          router.replace("/organisations");
        }
      })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) {
          router.replace("/login");
          return;
        }
        setLoadError("Could not load user.");
      });
  }, [router]);

  // 2. Load feedback rows whenever the filter toggles (and once on
  //    mount once we confirm admin status). Skipped while we don't
  //    yet know admin status, OR if the user is non-admin.
  useEffect(() => {
    if (!isAdmin) return;
    let cancelled = false;
    const filter: GeneralFeedbackFilter = showNewOnly ? "open" : "all";
    setLoadError(null);
    listGeneralFeedback(filter)
      .then((resp) => {
        if (cancelled) return;
        setRows(resp.feedback);
        // Pre-fill the notes drafts so the textarea starts where the
        // admin left off last time.
        const drafts: Record<number, string> = {};
        for (const r of resp.feedback) {
          drafts[r.id] = r.admin_notes ?? "";
        }
        setNotesDraft(drafts);
      })
      .catch((err) => {
        if (cancelled) return;
        setLoadError(
          err instanceof Error ? err.message : "Could not load feedback.",
        );
      });
    return () => {
      cancelled = true;
    };
  }, [isAdmin, showNewOnly]);

  async function handleMarkActioned(id: number) {
    setSavingRow((s) => ({ ...s, [id]: true }));
    try {
      const updated = await updateGeneralFeedback(id, { status: "actioned" });
      setRows((rs) => {
        if (!rs) return rs;
        if (showNewOnly) {
          // Drop it out of the visible list since the filter is "new only".
          return rs.filter((r) => r.id !== id);
        }
        return rs.map((r) => (r.id === id ? updated : r));
      });
    } catch (err) {
      alert(
        err instanceof ApiError
          ? `Couldn't update: ${err.detail}`
          : "Couldn't update.",
      );
    } finally {
      setSavingRow((s) => ({ ...s, [id]: false }));
    }
  }

  async function handleMarkNew(id: number) {
    setSavingRow((s) => ({ ...s, [id]: true }));
    try {
      const updated = await updateGeneralFeedback(id, { status: "new" });
      setRows((rs) => (rs ? rs.map((r) => (r.id === id ? updated : r)) : rs));
    } catch (err) {
      alert(
        err instanceof ApiError
          ? `Couldn't update: ${err.detail}`
          : "Couldn't update.",
      );
    } finally {
      setSavingRow((s) => ({ ...s, [id]: false }));
    }
  }

  async function handleSaveNotes(id: number) {
    setSavingRow((s) => ({ ...s, [id]: true }));
    try {
      const updated = await updateGeneralFeedback(id, {
        admin_notes: notesDraft[id] ?? "",
      });
      setRows((rs) => (rs ? rs.map((r) => (r.id === id ? updated : r)) : rs));
      setNotesOpen((s) => ({ ...s, [id]: false }));
    } catch (err) {
      alert(
        err instanceof ApiError
          ? `Couldn't save notes: ${err.detail}`
          : "Couldn't save notes.",
      );
    } finally {
      setSavingRow((s) => ({ ...s, [id]: false }));
    }
  }

  async function handleDelete(id: number) {
    setSavingRow((s) => ({ ...s, [id]: true }));
    try {
      await deleteGeneralFeedback(id);
      setRows((rs) => (rs ? rs.filter((r) => r.id !== id) : rs));
      setConfirmDelete(null);
    } catch (err) {
      alert(
        err instanceof ApiError
          ? `Couldn't delete: ${err.detail}`
          : "Couldn't delete.",
      );
    } finally {
      setSavingRow((s) => ({ ...s, [id]: false }));
    }
  }

  // Render guard while we resolve admin status. Avoids a flash of
  // the page before the redirect fires for non-admins.
  if (!email) {
    return (
      <div className="min-h-screen bg-tu-mist">
        <Header email={undefined} isAdmin={false} />
        <main className="mx-auto max-w-[1320px] px-4 py-10 sm:px-6 lg:px-10">
          {loadError ? (
            <p className="text-sm text-red-600">{loadError}</p>
          ) : (
            <p className="text-sm text-tu-slate">Loading…</p>
          )}
        </main>
      </div>
    );
  }

  if (!isAdmin) {
    // The redirect from the auth effect will have fired; render a
    // tiny placeholder so React doesn't blank-screen during the
    // single tick before navigation.
    return null;
  }

  return (
    <div className="min-h-screen bg-tu-mist">
      <Header email={email} isAdmin={isAdmin} />
      <main className="mx-auto max-w-[1320px] px-4 py-8 sm:px-6 lg:px-10">
        <div className="mb-6 flex items-center justify-between">
          <div>
            <h1 className="text-2xl font-semibold text-tu-ink">
              Researcher feedback
            </h1>
            <p className="mt-1 text-sm text-tu-slate">
              Free-text feedback submitted via the &ldquo;Send feedback&rdquo;
              button. Match thumbs and source suggestions live elsewhere.
            </p>
          </div>
          <label className="flex items-center gap-2 text-sm text-tu-ink">
            <input
              type="checkbox"
              checked={showNewOnly}
              onChange={(e) => setShowNewOnly(e.target.checked)}
              className="h-4 w-4 rounded border-tu-line"
            />
            Show new only
          </label>
        </div>

        {loadError && (
          <div className="mb-4 rounded-md border border-red-200 bg-red-50 p-4 text-sm text-red-700">
            {loadError}
          </div>
        )}

        {rows === null && !loadError && (
          <p className="text-sm text-tu-slate">Loading feedback…</p>
        )}

        {rows && rows.length === 0 && (
          <div className="rounded-md border border-tu-line bg-white p-6 text-center text-sm text-tu-slate">
            {showNewOnly
              ? "No new feedback. Toggle the switch to see actioned items."
              : "No feedback yet. The button on every page will fill this up."}
          </div>
        )}

        {rows && rows.length > 0 && (
          <ul className="space-y-4">
            {rows.map((row) => {
              const isActioned = row.status === "actioned";
              const saving = !!savingRow[row.id];
              return (
                <li
                  key={row.id}
                  className="rounded-md border border-tu-line bg-white p-4 shadow-sm"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-tu-slate">
                        <span className="font-medium text-tu-ink">
                          {row.user_email}
                        </span>
                        <span>·</span>
                        <span title={new Date(row.created_at).toLocaleString()}>
                          {formatRelative(row.created_at)}
                        </span>
                        {row.page_url ? (
                          <>
                            <span>·</span>
                            <span className="truncate" title={row.page_url}>
                              {row.page_url}
                            </span>
                          </>
                        ) : null}
                        {row.candidate_name ? (
                          <>
                            <span>·</span>
                            <span className="rounded bg-tu-mist px-1.5 py-0.5">
                              {row.candidate_name}
                            </span>
                          </>
                        ) : null}
                      </div>
                      <p className="mt-2 whitespace-pre-wrap text-sm text-tu-ink">
                        {row.text}
                      </p>
                    </div>
                    <span
                      className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-medium ${
                        isActioned
                          ? "bg-green-100 text-green-800"
                          : "bg-tu-yellow text-tu-ink"
                      }`}
                    >
                      {isActioned ? "Actioned" : "New"}
                    </span>
                  </div>

                  {/* Existing saved notes (if any and not currently editing) */}
                  {row.admin_notes && !notesOpen[row.id] && (
                    <div className="mt-3 rounded-md bg-tu-mist p-3 text-sm text-tu-ink">
                      <p className="mb-1 text-xs font-semibold uppercase text-tu-slate">
                        Notes
                      </p>
                      <p className="whitespace-pre-wrap">{row.admin_notes}</p>
                    </div>
                  )}

                  {/* Expandable notes editor */}
                  {notesOpen[row.id] && (
                    <div className="mt-3">
                      <textarea
                        rows={3}
                        value={notesDraft[row.id] ?? ""}
                        onChange={(e) =>
                          setNotesDraft((d) => ({
                            ...d,
                            [row.id]: e.target.value,
                          }))
                        }
                        placeholder="Internal notes — why actioned, follow-up plan, etc."
                        className="w-full rounded-md border border-tu-lineStrong bg-white px-3 py-2 text-sm text-tu-ink"
                      />
                      <div className="mt-2 flex justify-end gap-2">
                        <button
                          type="button"
                          onClick={() => {
                            setNotesOpen((s) => ({ ...s, [row.id]: false }));
                            setNotesDraft((d) => ({
                              ...d,
                              [row.id]: row.admin_notes ?? "",
                            }));
                          }}
                          className="btn-secondary btn-sm"
                          disabled={saving}
                        >
                          Cancel
                        </button>
                        <button
                          type="button"
                          onClick={() => handleSaveNotes(row.id)}
                          className="btn-primary btn-sm"
                          disabled={saving}
                        >
                          {saving ? "Saving…" : "Save notes"}
                        </button>
                      </div>
                    </div>
                  )}

                  {/* Action row */}
                  <div className="mt-3 flex flex-wrap items-center justify-end gap-2">
                    {!notesOpen[row.id] && (
                      <button
                        type="button"
                        onClick={() =>
                          setNotesOpen((s) => ({ ...s, [row.id]: true }))
                        }
                        className="btn-secondary btn-sm"
                        disabled={saving}
                      >
                        {row.admin_notes ? "Edit notes" : "Add notes"}
                      </button>
                    )}
                    {isActioned ? (
                      <button
                        type="button"
                        onClick={() => handleMarkNew(row.id)}
                        className="btn-secondary btn-sm"
                        disabled={saving}
                      >
                        Reopen
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() => handleMarkActioned(row.id)}
                        className="rounded-md bg-tu-ink px-3 py-1 text-xs font-medium text-white hover:bg-black disabled:opacity-50"
                        disabled={saving}
                      >
                        Mark actioned
                      </button>
                    )}
                    {confirmDelete === row.id ? (
                      <>
                        <span className="text-xs text-tu-slate">
                          Sure?
                        </span>
                        <button
                          type="button"
                          onClick={() => setConfirmDelete(null)}
                          className="btn-secondary btn-sm"
                          disabled={saving}
                        >
                          Cancel
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDelete(row.id)}
                          className="rounded-md bg-red-600 px-3 py-1 text-xs font-medium text-white hover:bg-red-700 disabled:opacity-50"
                          disabled={saving}
                        >
                          {saving ? "Deleting…" : "Delete"}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDelete(row.id)}
                        className="rounded-md border border-red-200 bg-white px-3 py-1 text-xs font-medium text-red-700 hover:bg-red-50"
                        disabled={saving}
                      >
                        Delete
                      </button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </main>
    </div>
  );
}
