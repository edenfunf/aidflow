// SVG built with the DOM API (createElementNS / setAttribute) instead of an
// HTML string: nothing is ever parsed as markup, so no value can turn into an
// element or an event handler. Used for the map markers, which live
// outside React.

export type SvgAttrs = Record<string, string | number>;
/** [tag, attributes, children] — the tags are a closed list. */
export type SvgNode = ["svg" | "g" | "path" | "circle" | "text", SvgAttrs, (SvgNode | string)[]?];

const SVG_NS = "http://www.w3.org/2000/svg";
const TAGS = new Set(["svg", "g", "path", "circle", "text"]);

export function svgElement(node: SvgNode): SVGElement {
  const [tag, attrs, children] = node;
  if (!TAGS.has(tag)) throw new Error("unsupported svg element");
  const el = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attrs)) {
    // event-handler attributes are never set from here
    if (/^on/i.test(name)) continue;
    el.setAttribute(name, String(value));
  }
  for (const child of children || []) {
    el.appendChild(typeof child === "string" ? document.createTextNode(child) : svgElement(child));
  }
  return el;
}
