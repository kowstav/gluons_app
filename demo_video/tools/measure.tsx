import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { messages } from "../src/messages";
export const parts = messages.flatMap((m) => [
  { key: m.id, side: m.side, html: renderToStaticMarkup(<>{m.open(m.answered ? m.at : 999)}</>) },
  ...(m.closed ? [{ key: m.id + ":closed", side: m.side, html: renderToStaticMarkup(<>{m.closed()}</>) }] : []),
]);
