import type { Map as MLMap } from "maplibre-gl";
import { publicPinHeight, type ScreenBox } from "./pinGroups";

// Ignore horizontal gestures and short movements. A longer pull is needed
// inside scrollable content than on the dedicated handle.
export function sheetSwipe(dx: number, dy: number, fromContent = false) {
  if (Math.abs(dy) < (fromContent ? 60 : 32) || Math.abs(dy) < Math.abs(dx) * 1.3) return null;
  if (dy > 0) return "collapsed";
  return fromContent ? null : "normal";
}

// The header, action bar, safe areas and side/bottom sheet are in flow.
// Only controls painted over the remaining canvas need local exclusions.
export function atlasLayout(map: MLMap) {
  const container = map.getContainer();
  const { left, top, width, height } = container.getBoundingClientRect();
  const toolbar = container.closest("[data-map-container]")?.querySelector(".atlas-toolbar");
  const relative = (node: Element): ScreenBox => {
    const r = node.getBoundingClientRect();
    return { left: r.left - left, right: r.right - left, top: r.top - top, bottom: r.bottom - top };
  };
  const controls = Array.from(container.querySelectorAll(".maplibregl-ctrl-group, .maplibregl-ctrl-attrib"), relative);
  const overlays = [...controls];
  const key = container.parentElement?.querySelector(".atlas-area-key");
  const inset = Math.max(0, toolbar ? relative(toolbar).bottom : 0, key ? relative(key).bottom : 0);
  if (inset) overlays.push({ left: 0, right: width, top: 0, bottom: inset });

  const nav = container.querySelector(".maplibregl-ctrl-group");
  const credit = container.querySelector("details[open].maplibregl-ctrl-attrib");
  const right = nav && nav.clientHeight > nav.clientWidth ? width - relative(nav).left : 0;
  const bottom = Math.max(credit ? height - relative(credit).top : 0,
    nav && !right ? height - relative(nav).top : 0);
  const font = parseFloat(getComputedStyle(document.documentElement).fontSize) * 17 / 16;
  // Reserve the full tip height above each anchor and half the widest
  // anticipated caption either side. Keep some projection span on a phone.
  const half = Math.ceil((font * 4 + 66) / 2);
  const room = Math.max(0, width - right);
  // Short views can point both captions inwards, leaving just enough
  // edge space for the pin heads and a wider gap between nearby sites.
  const side = Math.min(half + 12, room * (height < 245 ? .13 : .17));
  const vertical = Math.max(0, height - inset - bottom);
  const padding = {
    left: side, right: side + right,
    top: inset + (height < 245 ? Math.min(70, vertical * .36) : Math.min(publicPinHeight(font) + 12, vertical * .44)),
    bottom: bottom + Math.min(26, vertical * .12),
  };
  return { width, height, overlays, padding, font, inset, bottom, right };
}
