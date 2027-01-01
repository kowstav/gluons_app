// Turns the website's own stylesheet into one that draws a 393 by 852 phone screen inside a much wider video frame.
const fs = require("node:fs"), postcss = require("../../apps/web/node_modules/postcss");
const [, , from = "out/screens/site.css", to = "src/site.css"] = process.argv, W = 393, H = 852, TOP = 54, BOTTOM = 20;
const root = postcss.parse(fs.readFileSync(from, "utf8"));
root.walkAtRules("media", (rule) => {
  const holds = rule.params.split(",").some((query) => query.split(/\s+and\s+/).every((part) => {
    const width = part.match(/\((min|max)-width:\s*([\d.]+)px\)/);
    if (width) return width[1] === "min" ? W >= +width[2] : W <= +width[2];
    return !/dark|reduce|print|hover/.test(part);
  }));
  if (holds) rule.replaceWith(rule.nodes); else rule.remove();
});
root.walkAtRules(/^(font-face|property|charset|import)$/, (rule) => rule.remove());
root.walkRules((rule) => {
  if (rule.parent.type === "atrule" && /keyframes/.test(rule.parent.name)) return;
  rule.selectors = rule.selectors.map((s) => /^(:root|html|body|:host)/.test(s) ? s.replace(/^(:root|html|body|:host)(\s+body)?/, ".scr") : ".scr " + s);
});
root.walkDecls((decl) => {
  decl.value = decl.value.replace(/env\(safe-area-inset-top[^)]*\)/g, TOP + "px").replace(/env\(safe-area-inset-bottom[^)]*\)/g, BOTTOM + "px")
    .replace(/([\d.]+)(dvh|svh|vh)/g, (_, n) => (n * H) / 100 + "px").replace(/([\d.]+)vw/g, (_, n) => (n * W) / 100 + "px");
});
fs.writeFileSync(to, root.toString() + "\n.scr *{animation:none!important;transition:none!important;caret-color:transparent}\n");
console.log("rules", root.nodes.length);
