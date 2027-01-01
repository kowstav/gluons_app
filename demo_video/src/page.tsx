import React from "react";
import { Img, staticFile } from "remotion";

/** The product's real pages, saved from its running demo as HTML, drawn as components so a number or a bar can move. */
type Node = string | { tag: string; props: Record<string, unknown>; cls: string; kids: Node[] };
export type Change = (node: { tag: string; cls: string; props: Record<string, any>; text: string; path: string }) => { props?: Record<string, any>; kids?: React.ReactNode; hide?: boolean } | void;

const camel = (s: string) => s.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
const read = (from: ChildNode): Node | null => {
  if (from.nodeType === 3) return from.textContent ?? "";
  if (from.nodeType !== 1) return null;
  const el = from as Element, props: Record<string, unknown> = {};
  for (const a of Array.from(el.attributes)) {
    if (a.name === "style") props.style = Object.fromEntries(a.value.split(";").filter((x) => x.includes(":")).map((x) => [camel(x.slice(0, x.indexOf(":")).trim()), x.slice(x.indexOf(":") + 1).trim()]));
    else if (a.name === "class") props.className = a.value;
    else if (a.name.startsWith("aria-") || a.name.startsWith("data-")) props[a.name] = a.value;
    else if (["href", "hidden", "disabled", "type", "id", "title", "datetime", "role", "tabindex", "open"].includes(a.name)) { if (a.name === "hidden") props.hidden = true; }
    else props[camel(a.name)] = a.value;
  }
  const cls = el.getAttribute("class") ?? "", tag = el.tagName.toLowerCase();
  return { tag, props, cls: `${cls} ${tag}`, kids: Array.from(el.childNodes).map(read).filter((x): x is Node => x !== null) };
};
const words = (n: Node): string => typeof n === "string" ? n : n.kids.map(words).join("");

export const parse = (html: string) => { const doc = new DOMParser().parseFromString(html, "text/html"); return Array.from(doc.body.childNodes).map(read).filter((x): x is Node => x !== null); };

export const draw = (nodes: Node[], change: Change = () => {}, path = ""): React.ReactNode => nodes.map((n, i) => {
  if (typeof n === "string") return n;
  const here = `${path}/${i}`, c = change({ tag: n.tag, cls: n.cls, props: n.props as any, text: words(n), path: here });
  if (c && c.hide) return null;
  const props: any = { ...n.props, ...(c && c.props), key: here };
  if (n.props.style || (c && c.props?.style)) props.style = { ...(n.props.style as object), ...(c && c.props?.style) };
  if (n.tag === "img") return <Img key={here} src={staticFile(String(n.props.src).replace(/^.*\/(\w+)\.svg$/, "$1.png"))} width={props.width} height={props.height} style={props.style} />;
  return React.createElement(n.tag, props, n.tag === "input" || n.tag === "path" ? undefined : c && c.kids !== undefined ? c.kids : draw(n.kids, change, here));
});
