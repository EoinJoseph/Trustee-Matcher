"use client";

// UK map of roles for All roles (11 Dec 2026, Jane Doe's request).
//
// No map library and no tile server: public/uk-map.json holds a
// simplified UK (and Ireland, for context) coastline drawn from Natural
// Earth (public domain) in a simple projection (longitude scaled by
// cos 54.5°). Points from the API's lat/lng use the same maths, so
// bubbles line up. Zoom with the wheel, the +/- buttons or a double
// click; drag to pan.

import { useEffect, useMemo, useRef, useState } from "react";
import type { BrowseRole } from "@/lib/api";

type Outline = { k: number; lngMin: number; latMax: number; s: number; width: number; height: number; uk: string; ie: string };
type View = { x: number; y: number; w: number; h: number };
export const NO_PLACE = "__no_place";

type Spot = { place: string; x: number; y: number; count: number; area: boolean; titles: string[] };

let outlineCache: Outline | null = null;

export default function RolesMap({
  roles,
  selected,
  onSelect,
}: {
  roles: BrowseRole[];
  selected: string | null;
  onSelect: (place: string | null) => void;
}) {
  const [outline, setOutline] = useState<Outline | null>(outlineCache);
  const [view, setView] = useState<View | null>(null);
  const [pulse, setPulse] = useState<string | null>(null);
  const [hover, setHover] = useState<{ spot: Spot; left: number; top: number; width: number } | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [box, setBox] = useState({ w: 800, h: 600 });
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setBox({ w: e.contentRect.width || 800, h: e.contentRect.height || 600 }));
    ro.observe(el);
    return () => ro.disconnect();
  }, [outline, view === null]);
  const drag = useRef<{ x: number; y: number; view: View; moved: boolean } | null>(null);

  useEffect(() => {
    if (outlineCache) return;
    fetch("/uk-map.json")
      .then((r) => r.json())
      .then((o: Outline) => {
        outlineCache = o;
        setOutline(o);
      })
      .catch(() => setOutline(null));
  }, []);
  // Start framed on Great Britain and Northern Ireland (Shetland is a pan
  // away), not the Atlantic.
  const home = useMemo<View | null>(() => {
    if (!outline) return null;
    const px = (lng: number) => (lng - outline.lngMin) * outline.k * outline.s;
    const py = (lat: number) => (outline.latMax - lat) * outline.s;
    return { x: px(-8.4), y: py(59.2), w: px(2.0) - px(-8.4), h: py(49.8) - py(59.2) };
  }, [outline]);
  useEffect(() => {
    if (home && !view) setView(home);
  }, [home, view]);

  // Wheel zooms the map, not the page: React's onWheel is passive, so
  // use a native listener that can preventDefault.
  const viewRef = useRef<View | null>(null);
  viewRef.current = view;
  useEffect(() => {
    const el = svgRef.current;
    if (!el || !home) return;
    const onWheel = (e: WheelEvent) => {
      const v = viewRef.current;
      if (!v) return;
      e.preventDefault();
      const rect = el.getBoundingClientRect();
      const scale = Math.min(rect.width / v.w, rect.height / v.h);
      const cx = v.x + (e.clientX - rect.left - (rect.width - v.w * scale) / 2) / scale;
      const cy = v.y + (e.clientY - rect.top - (rect.height - v.h * scale) / 2) / scale;
      const factor = e.deltaY > 0 ? 1.15 : 1 / 1.15;
      const w = Math.min(home.w * 1.2, Math.max(home.w / 14, v.w * factor));
      const h = (w * v.h) / v.w;
      setView({ x: cx - ((cx - v.x) * w) / v.w, y: cy - ((cy - v.y) * h) / v.h, w, h });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [home, outline, view === null]);

  const { spots, noPlace } = useMemo(() => {
    const m = new Map<string, Spot>();
    let none = 0;
    if (!outline) return { spots: [] as Spot[], noPlace: 0 };
    for (const r of roles) {
      if (r.lat == null || r.lng == null || !r.place) {
        none += 1;
        continue;
      }
      const s = m.get(r.place);
      if (s) {
        s.count += 1;
        if (s.titles.length < 4) s.titles.push(`${r.role_title}${r.charity_name ? `, ${r.charity_name}` : ""}`);
      } else {
        m.set(r.place, {
          place: r.place,
          x: (r.lng - outline.lngMin) * outline.k * outline.s,
          y: (outline.latMax - r.lat) * outline.s,
          count: 1,
          area: r.place_precision === "area",
          titles: [`${r.role_title}${r.charity_name ? `, ${r.charity_name}` : ""}`],
        });
      }
    }
    // Big bubbles first so small ones sit on top and stay clickable.
    return { spots: [...m.values()].sort((a, b) => b.count - a.count), noPlace: none };
  }, [roles, outline]);

  if (!outline || !view || !home) {
    return <div className="h-[460px] animate-pulse sm:h-[640px] rounded-2xl bg-tu-sunken" aria-label="Loading map" />;
  }

  // SVG units per screen pixel (preserveAspectRatio "meet" scales by the
  // tighter side), so bubbles and lines stay the same size on screen.
  const unit = 1 / Math.min(box.w / view.w, box.h / view.h);
  const radius = (n: number) => (5 + 3.2 * Math.sqrt(n)) * unit;

  const zoom = (factor: number, cx = view.x + view.w / 2, cy = view.y + view.h / 2) => {
    const w = Math.min(home.w * 1.2, Math.max(home.w / 14, view.w * factor));
    const h = (w * view.h) / view.w;
    setView({ x: cx - ((cx - view.x) * w) / view.w, y: cy - ((cy - view.y) * h) / view.h, w, h });
  };
  const toSvg = (clientX: number, clientY: number) => {
    const rect = svgRef.current!.getBoundingClientRect();
    // preserveAspectRatio="xMidYMid meet": work out the drawn scale.
    const scale = Math.min(rect.width / view.w, rect.height / view.h);
    const offX = (rect.width - view.w * scale) / 2;
    const offY = (rect.height - view.h * scale) / 2;
    return { x: view.x + (clientX - rect.left - offX) / scale, y: view.y + (clientY - rect.top - offY) / scale, scale };
  };

  return (
    <div className="card overflow-hidden p-0">
      <div className="flex flex-wrap items-center gap-2 border-b border-tu-line px-4 py-3">
        <p className="m-0 text-[13px] text-tu-slate">
          <b className="font-semibold text-tu-ink">{(roles.length - noPlace).toLocaleString("en-GB")}</b> roles on the map
          in <b className="font-semibold text-tu-ink">{spots.length}</b> places. Click a place to list its roles.
        </p>
        <button
          type="button"
          onClick={() => onSelect(selected === NO_PLACE ? null : NO_PLACE)}
          aria-pressed={selected === NO_PLACE}
          className={`ml-auto rounded-full border px-3 py-1 text-[12px] font-semibold ${
            selected === NO_PLACE ? "border-tu-ink bg-tu-ink text-white" : "border-tu-line bg-white text-tu-slate hover:border-tu-ink"
          }`}
          title="Remote, UK-wide, or a location we couldn't place"
        >
          No fixed place · {noPlace}
        </button>
      </div>
      <div className="flex">
      <div className="relative min-w-0 flex-1 bg-[#EEF1F3]">
        <svg
          ref={svgRef}
          viewBox={`${view.x} ${view.y} ${view.w} ${view.h}`}
          className="block h-[460px] w-full sm:h-[640px] cursor-grab touch-pan-y select-none sm:touch-none active:cursor-grabbing"
          role="img"
          aria-label="Map of the UK showing where roles are"
          onDoubleClick={(e) => {
            const p = toSvg(e.clientX, e.clientY);
            zoom(0.5, p.x, p.y);
          }}
          onPointerDown={(e) => {
            (e.target as Element).setPointerCapture?.(e.pointerId);
            drag.current = { x: e.clientX, y: e.clientY, view, moved: false };
          }}
          onPointerMove={(e) => {
            const d = drag.current;
            if (!d) return;
            const { scale } = toSvg(e.clientX, e.clientY);
            const dx = (e.clientX - d.x) / scale;
            const dy = (e.clientY - d.y) / scale;
            if (Math.abs(dx) + Math.abs(dy) > 3 / scale) d.moved = true;
            setView({ ...d.view, x: d.view.x - dx, y: d.view.y - dy });
          }}
          onPointerUp={() => {
            setTimeout(() => (drag.current = null), 0);
          }}
        >
          <path d={outline.ie} fill="#E2E4DE" stroke="none" />
          <path d={outline.uk} fill="#FFFFFF" stroke="#9AA3AB" strokeWidth={0.8 * unit} strokeLinejoin="round" />
          {spots.map((s) => {
            const on = selected === s.place || pulse === s.place;
            const r = radius(s.count);
            return (
              <g
                key={s.place}
                className="cursor-pointer"
                onPointerEnter={(e) => {
                  const box = svgRef.current!.getBoundingClientRect();
                  setHover({ spot: s, left: e.clientX - box.left, top: e.clientY - box.top, width: box.width });
                }}
                onPointerLeave={() => setHover(null)}
                onClick={(e) => {
                  e.stopPropagation();
                  if (drag.current?.moved) return;
                  onSelect(on ? null : s.place);
                }}
              >
                <circle
                  cx={s.x}
                  cy={s.y}
                  r={r}
                  fill={on ? "#111111" : "#FECF05"}
                  fillOpacity={on ? 1 : s.area ? 0.55 : 0.9}
                  stroke="#111111"
                  strokeWidth={(on ? 2 : 1) * unit}
                  strokeDasharray={s.area ? `${3 * unit} ${2 * unit}` : undefined}
                />
                {s.count > 1 ? (
                  <text
                    x={s.x}
                    y={s.y}
                    dy="0.35em"
                    textAnchor="middle"
                    fontSize={Math.max(10, Math.min(14, 8 + Math.sqrt(s.count) * 1.2)) * unit}
                    fontWeight={700}
                    fill={on ? "#FFFFFF" : "#111111"}
                    style={{ pointerEvents: "none", fontFamily: "IBM Plex Mono, monospace" }}
                  >
                    {s.count}
                  </text>
                ) : null}
              </g>
            );
          })}
        </svg>

        {hover ? (
          <div
            className="pointer-events-none absolute z-10 max-w-[280px] rounded-xl bg-tu-night px-3 py-2 text-[12px] leading-snug text-white shadow-lg"
            style={
              hover.left > hover.width - 300
                ? { right: hover.width - hover.left + 14, top: hover.top + 14 }
                : { left: hover.left + 14, top: hover.top + 14 }
            }
          >
            <p className="m-0 font-semibold">
              {hover.spot.place} · {hover.spot.count} role{hover.spot.count === 1 ? "" : "s"}
              {hover.spot.area ? <span className="font-normal text-white/70"> (county or region)</span> : null}
            </p>
            {hover.spot.titles.map((t, i) => (
              <p key={`${i}-${t}`} className="m-0 mt-0.5 truncate text-white/80">
                {t}
              </p>
            ))}
            {hover.spot.count > hover.spot.titles.length ? (
              <p className="m-0 mt-0.5 text-white/60">and {hover.spot.count - hover.spot.titles.length} more</p>
            ) : null}
          </div>
        ) : null}

        <div className="absolute right-3 top-3 flex flex-col overflow-hidden rounded-lg border border-tu-line bg-white shadow-sm">
          <button type="button" onClick={() => zoom(1 / 1.6)} className="h-9 w-9 text-lg font-bold text-tu-ink hover:bg-tu-mist" aria-label="Zoom in">
            +
          </button>
          <button type="button" onClick={() => zoom(1.6)} className="h-9 w-9 border-t border-tu-line text-lg font-bold text-tu-ink hover:bg-tu-mist" aria-label="Zoom out">
            −
          </button>
          <button
            type="button"
            onClick={() => setView(home)}
            className="h-9 w-9 border-t border-tu-line text-[11px] font-semibold text-tu-slate hover:bg-tu-mist"
            aria-label="Reset map"
          >
            UK
          </button>
        </div>

        <div className="pointer-events-none absolute left-3 top-3 flex max-w-[60%] flex-col gap-1 rounded-lg bg-white/90 px-3 py-2 text-[11px] text-tu-slate shadow-sm">
          <span className="flex items-center gap-1.5">
            <span className="inline-block h-3 w-3 rounded-full border border-tu-ink bg-tu-yellow" /> Town or city
          </span>
          <span className="flex items-center gap-1.5">
            <span className="inline-block h-3 w-3 rounded-full border border-dashed border-tu-ink bg-tu-yellow/50" /> County or region
            (approximate)
          </span>
          <span className="hidden sm:inline">Bigger bubble, more roles</span>
        </div>
      </div>
      <aside className="hidden w-64 shrink-0 border-l border-tu-line lg:block">
        <p className="eyebrow m-0 px-4 pb-2 pt-4 text-tu-subtle">Places</p>
        <ul className="m-0 max-h-[600px] list-none overflow-y-auto p-0 pb-2">
          {spots.map((s) => {
            const on = selected === s.place;
            return (
              <li key={s.place}>
                <button
                  type="button"
                  onClick={() => onSelect(on ? null : s.place)}
                  onPointerEnter={() => setPulse(s.place)}
                  onPointerLeave={() => setPulse(null)}
                  className={`flex w-full items-center justify-between gap-2 px-4 py-1.5 text-left text-[13px] ${
                    on ? "bg-tu-ink font-semibold text-white" : "text-tu-ink hover:bg-tu-mist"
                  }`}
                >
                  <span className="truncate">
                    {s.place}
                    {s.area ? <span className={on ? "text-white/70" : "text-tu-subtle"}> · area</span> : null}
                  </span>
                  <span className="data shrink-0 text-[12px]">{s.count}</span>
                </button>
              </li>
            );
          })}
        </ul>
      </aside>
      </div>
      <p className="m-0 border-t border-tu-line px-4 py-2 text-[11px] text-tu-subtle">
        Places are read from each advert&rsquo;s location, so a few may be approximate. Coastline: Natural Earth. Place
        names: GeoNames (CC BY 4.0).
      </p>
    </div>
  );
}
