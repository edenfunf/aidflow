"use client";

// React components for the category and event icons. The drawings live in
// lib/iconShapes.ts as data and are rendered here as ordinary elements, not
// as a markup string.

import { categoryShapes, eventShapes, type IconShape } from "./iconShapes";
import { categoryHex } from "./labels";

function Shapes({ shapes }: { shapes: IconShape[] }) {
  return (
    <>
      {shapes.map((s, i) =>
        s[0] === "circle" ? (
          <circle key={i} cx={s[1].cx} cy={s[1].cy} r={s[1].r} fill={s[1].fill} stroke={s[1].stroke} />
        ) : (
          <path key={i} d={s[1].d} strokeLinejoin={s[1]["stroke-linejoin"]} />
        )
      )}
    </>
  );
}

export function CategoryIcon({ category, size = 16, className = "" }: { category: string; size?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">
      <Shapes shapes={categoryShapes(category)} />
    </svg>
  );
}

/** Category colour disc with the white icon — the same glyph the map beacons carry. */
export function CategoryBadge({ category, size = 26, color }: { category: string; size?: number; color?: string }) {
  return (
    <span className="inline-grid flex-none place-items-center rounded-full text-white" style={{ width: size, height: size, background: color || categoryHex(category) }}>
      <CategoryIcon category={category} size={Math.round(size * 0.58)} />
    </span>
  );
}

export function EventIcon({ type, size = 12, className = "" }: { type: string; size?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">
      <Shapes shapes={eventShapes(type)} />
    </svg>
  );
}
