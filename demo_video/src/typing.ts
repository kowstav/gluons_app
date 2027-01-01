/** People type in bursts, so each letter has its own moment. The sound of the keys uses the same list. */
const strokes = (text: string, from: number, to: number) => { let t = 0; const at = Array.from(text).map((c, i) => (t += c === " " ? 1.5 : i === 7 ? 2.2 : 0.75 + ((i * 7919) % 11) / 16)); return at.map((x) => from + ((x - at[0]) / (t - at[0])) * (to - from)); };
export const ASK = "@gluons build me an online tshirt store", TYPE = [0.7, 5.9] as const, SEND = 7.05, typedAt = strokes(ASK, ...TYPE);
export const BRAND = "@gluons build me an ecom brand", brandAt = strokes(BRAND, 66, 69.2);
