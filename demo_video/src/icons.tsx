import React from "react";
const paths = {
  back: "m15 5-7 7 7 7", up: "M12 19V5m-6 6 6-6 6 6", tick: "m5 12 4 4L19 6", close: "m6 6 12 12M6 18 18 6", down: "m6 9 6 6 6-6", right: "m9 5 7 7-7 7",
  print: "M7 9V3h10v6M7 17H5a2 2 0 0 1-2-2v-4a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2h-2M7 14h10v7H7z",
  shop: "M4 10v10h16V10M3 4h18l-1 6H4L3 4ZM9 20v-5h6v5", card: "M3 6h18v12H3zM3 10h18M7 15h3",
  plus: "M12 5v14M5 12h14", mic: "M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3ZM5 11v1a7 7 0 0 0 14 0v-1M12 19v3",
} as const;
export const Icon = ({ name, size, width = 1.65 }: { name: keyof typeof paths; size: number; width?: number }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={width} strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>
);
export const Mark = ({ size }: { size: number }) => <span className="g-mark" style={{ width: size, height: size, fontSize: size * 0.62 }}>g</span>;
