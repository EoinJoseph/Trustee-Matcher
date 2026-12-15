"use client";

// Shortlist state for one candidate page. Match cards read it through
// `useShortlist()` to render their star; the side panel lists it.
// Optimistic: the star flips immediately and rolls back on error.

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";

import {
  deleteShortlistItem,
  getShortlist,
  putShortlistItem,
  type ShortlistInput,
  type ShortlistItem,
} from "@/lib/api";
import { closingPhrase } from "@/lib/format";

interface ShortlistCtx {
  items: ShortlistItem[];
  has: (key: string, type: ShortlistItem["match_type"]) => boolean;
  toggle: (item: ShortlistInput) => Promise<void>;
  remove: (key: string, type: ShortlistItem["match_type"]) => Promise<void>;
  error: string | null;
}

const Ctx = createContext<ShortlistCtx | null>(null);

const k = (key: string, type: string) => `${type}::${key}`;

export function ShortlistProvider({
  candidateId,
  children,
}: {
  candidateId: string;
  children: React.ReactNode;
}) {
  const [items, setItems] = useState<ShortlistItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getShortlist(candidateId)
      .then((rows) => !cancelled && setItems(rows))
      .catch(() => {
        // An older backend without the endpoint: the panel just stays empty.
      });
    return () => {
      cancelled = true;
    };
  }, [candidateId]);

  const keys = useMemo(() => new Set(items.map((i) => k(i.match_key, i.match_type))), [items]);
  const has = useCallback((key: string, type: string) => keys.has(k(key, type)), [keys]);

  const remove = useCallback(
    async (key: string, type: ShortlistItem["match_type"]) => {
      const before = items;
      setItems((xs) => xs.filter((x) => k(x.match_key, x.match_type) !== k(key, type)));
      try {
        await deleteShortlistItem(candidateId, key, type);
        setError(null);
      } catch (e) {
        setItems(before);
        setError(e instanceof Error ? e.message : "Couldn't update the shortlist.");
      }
    },
    [candidateId, items],
  );

  const toggle = useCallback(
    async (input: ShortlistInput) => {
      if (has(input.match_key, input.match_type)) {
        await remove(input.match_key, input.match_type);
        return;
      }
      const optimistic: ShortlistItem = {
        ...input,
        note: input.note ?? null,
        added_by: "",
        created_at: new Date().toISOString(),
      };
      setItems((xs) => [...xs, optimistic]);
      try {
        const saved = await putShortlistItem(candidateId, input);
        setItems((xs) =>
          xs.map((x) => (k(x.match_key, x.match_type) === k(saved.match_key, saved.match_type) ? saved : x)),
        );
        setError(null);
      } catch (e) {
        setItems((xs) => xs.filter((x) => x !== optimistic));
        setError(e instanceof Error ? e.message : "Couldn't update the shortlist.");
      }
    },
    [candidateId, has, remove],
  );

  return <Ctx.Provider value={{ items, has, toggle, remove, error }}>{children}</Ctx.Provider>;
}

export function useShortlist(): ShortlistCtx | null {
  return useContext(Ctx);
}

/** Plain-text version for pasting into an email to the candidate. */
export function shortlistAsText(candidateName: string, items: ShortlistItem[]): string {
  const first = candidateName.split(" ")[0] || candidateName;
  const lines = items.map((i, n) => {
    const head = `${n + 1}. ${i.title}${i.organisation ? ` — ${i.organisation}` : ""}`;
    const meta = [closingPhrase(i.closing_date), i.url].filter(Boolean).join("\n   ");
    return meta ? `${head}\n   ${meta}` : head;
  });
  return `Hi ${first},\n\nHere are the trustee roles I think are worth a look:\n\n${lines.join("\n\n")}\n`;
}
