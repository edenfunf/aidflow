// Second line of defence for the map popups. lib/mapPopups.ts escapes every
// value it puts into its markup; this turns that markup into DOM nodes through
// a strict allow-list instead of handing the string to the page's HTML parser.
// The markup is parsed in a detached, inert document (no script runs there, no
// image is fetched), and only what the popups legitimately use is copied over:
//   div, b, br            with a style attribute made of plain declarations
//   img                   https address only, alt, lazy loading
//   a                     http(s) address only, always a new tab without opener
// Everything else — other elements, event-handler attributes, other URL
// schemes — is dropped, so a field that some future change forgets to escape
// still cannot become script.

import { safeHttpUrl, safeImageUrl } from "./safeUrl";

const PLAIN_STYLE = /^[a-z0-9#%.,:;()\s-]*$/i;
const KEPT = new Set(["DIV", "B", "BR", "IMG", "A"]);

function copyStyle(from: Element, to: HTMLElement): void {
  const style = from.getAttribute("style") || "";
  if (style && PLAIN_STYLE.test(style) && !/url\s*\(|expression/i.test(style)) to.setAttribute("style", style);
}

function copyChildren(from: Node, to: Node, doc: Document, depth: number): void {
  if (depth > 12) return;
  from.childNodes.forEach((node) => {
    if (node.nodeType === 3) {
      to.appendChild(doc.createTextNode(node.nodeValue || ""));
      return;
    }
    if (node.nodeType !== 1) return;
    const src = node as Element;
    const tag = src.tagName.toUpperCase();
    if (!KEPT.has(tag)) {
      // an element that is not on the list contributes its text only
      const text = src.textContent || "";
      if (text && tag !== "SCRIPT" && tag !== "STYLE") to.appendChild(doc.createTextNode(text));
      return;
    }
    if (tag === "IMG") {
      const address = safeImageUrl(src.getAttribute("src"));
      if (!address) return;
      const img = doc.createElement("img");
      img.setAttribute("src", address);
      img.setAttribute("alt", src.getAttribute("alt") || "");
      img.setAttribute("loading", "lazy");
      copyStyle(src, img);
      to.appendChild(img);
      return;
    }
    if (tag === "A") {
      const address = safeHttpUrl(src.getAttribute("href"));
      const a = doc.createElement(address ? "a" : "span");
      if (address) {
        a.setAttribute("href", address);
        a.setAttribute("target", "_blank");
        a.setAttribute("rel", "noopener noreferrer");
      }
      copyStyle(src, a);
      copyChildren(src, a, doc, depth + 1);
      to.appendChild(a);
      return;
    }
    const el = doc.createElement(tag.toLowerCase());
    copyStyle(src, el);
    copyChildren(src, el, doc, depth + 1);
    to.appendChild(el);
  });
}

/** Popup markup → a detached element holding only allow-listed nodes. */
export function popupContent(markup: string): HTMLElement {
  const box = document.createElement("div");
  const parsed = new DOMParser().parseFromString(String(markup), "text/html");
  copyChildren(parsed.body, box, document, 0);
  return box;
}
