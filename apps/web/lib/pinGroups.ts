// Group by distance on screen, not rounded coordinates. Check adjacent cells
// as well so two pins a pixel apart across a cell boundary stay together.
export function pinGroups<T>(items: T[], project: (item: T) => { x: number; y: number }) {
  const radius = 52;
  type Group = { x: number; y: number; items: T[] };
  const cells = new Map<string, Group[]>();
  const groups: T[][] = [];
  for (const item of items) {
    const { x, y } = project(item);
    const col = Math.floor(x / radius), row = Math.floor(y / radius);
    let nearest: Group | undefined;
    let distance = radius;
    for (let i = -1; i <= 1; i++) {
      for (let j = -1; j <= 1; j++) {
        const bucket = cells.get([col + i, row + j].join(","));
        if (!bucket) continue;
        for (const group of bucket) {
          const d = Math.hypot(x - group.x, y - group.y);
          if (d <= distance) { nearest = group; distance = d; }
        }
      }
    }
    if (nearest) nearest.items.push(item);
    else {
      const key = [col, row].join(",");
      const group = { x, y, items: [item] };
      const bucket = cells.get(key) ?? [];
      bucket.push(group);
      cells.set(key, bucket);
      groups.push(group.items);
    }
  }
  return groups;
}

export interface PinLabelBox {
  x: number; y: number; width: number; height: number;
  labelWidth: number; labelHeight: number;
}

// Positions are in screen pixels. Keep the tip fixed and move only its caption.
// At a crowded bend in the map the caption may fit better below the pin.
export function pinLabelOffsets(pins: PinLabelBox[], mapWidth: number) {
  const occupied = pins.map(p => ({
    left: p.x - p.width / 2, right: p.x + p.width / 2, top: p.y, bottom: p.y + p.height,
  }));
  const offsets = pins.map(() => ({ x: 0, y: 0 }));
  const visible = pins.map((p, i) => ({...p, i})).filter(p => p.x >= 0 && p.x <= mapWidth);
  visible.sort((a,b) => a.y - b.y || a.x - b.x);
  for (const p of visible) {
    const half = p.labelWidth / 2;
    const clamp = (x: number) => Math.max(half + 6, Math.min(mapWidth - half - 6, x));
    const center = clamp(p.x);
    offsets[p.i].x = center - p.x;
    for (const dy of [0, p.height + p.labelHeight + 8]) {
      const top = p.y - p.labelHeight - 3 + dy;
      const others = occupied.filter((b, i) => i !== p.i && b.bottom + 4 > top && b.top < top + p.labelHeight + 4);
      const choices = [center, ...others.flatMap(b => [clamp(b.left - half - 5), clamp(b.right + half + 5)])];
      choices.sort((a,b) => Math.abs(a-center) - Math.abs(b-center));
      const x = choices.find(c => Math.abs(c-center) <= half - 6 &&
        others.every(b => c + half + 4 <= b.left || c - half - 4 >= b.right));
      if (x === undefined) continue;
      offsets[p.i] = { x: Math.round(x - p.x), y: dy };
      occupied.push({left:x-half, right:x+half, top, bottom:top+p.labelHeight});
      break;
    }
  }
  return offsets;
}
