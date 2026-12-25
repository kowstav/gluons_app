/**
 * A small QR encoder for authenticator setup links: byte mode, error level L, versions 1 to 10.
 * The link holds the owner's sign-in secret, so it is drawn here and never sent to an image service.
 */

// Per version, level L: error-correction bytes per block, then [blocks, data bytes per block] groups.
const VERSIONS: [number, [number, number][]][] = [
  [7, [[1, 19]]], [10, [[1, 34]]], [15, [[1, 55]]], [20, [[1, 80]]], [26, [[1, 108]]],
  [18, [[2, 68]]], [20, [[2, 78]]], [24, [[2, 97]]], [30, [[2, 116]]], [18, [[2, 68], [2, 69]]],
];
const ALIGNMENT = [[], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50]];

const EXP: number[] = [];
const LOG: number[] = [];
for (let power = 0, value = 1; power < 255; power++) {
  EXP[power] = value;
  LOG[value] = power;
  value = value << 1 ^ (value & 128 ? 0x11d : 0);
}
const multiply = (a: number, b: number) => a && b ? EXP[(LOG[a] + LOG[b]) % 255] : 0;

function correction(data: number[], count: number): number[] {
  let generator = [1];
  for (let root = 0; root < count; root++) {
    const next = new Array<number>(generator.length + 1).fill(0);
    generator.forEach((value, index) => { next[index] ^= value; next[index + 1] ^= multiply(value, EXP[root]); });
    generator = next;
  }
  const rest = [...data, ...new Array<number>(count).fill(0)];
  data.forEach((_, index) => {
    const lead = rest[index];
    generator.forEach((value, offset) => { rest[index + offset] ^= multiply(value, lead); });
  });
  return rest.slice(data.length);
}

function codewords(bytes: Uint8Array, version: number): number[] {
  const [ecc, groups] = VERSIONS[version - 1];
  const capacity = groups.reduce((sum, [blocks, size]) => sum + blocks * size, 0);
  const bits: number[] = [];
  const push = (value: number, length: number) => { for (let bit = length - 1; bit >= 0; bit--) bits.push(value >> bit & 1); };
  push(4, 4);
  push(bytes.length, version < 10 ? 8 : 16);
  bytes.forEach(byte => push(byte, 8));
  push(0, Math.min(4, capacity * 8 - bits.length));
  while (bits.length % 8) bits.push(0);
  const data: number[] = [];
  for (let at = 0; at < bits.length; at += 8) data.push(parseInt(bits.slice(at, at + 8).join(""), 2));
  for (let pad = 0xec; data.length < capacity; pad ^= 0xfd) data.push(pad);
  const blocks: number[][] = [];
  let start = 0;
  for (const [count, size] of groups) for (let block = 0; block < count; block++) { blocks.push(data.slice(start, start + size)); start += size; }
  const checks = blocks.map(block => correction(block, ecc));
  const out: number[] = [];
  const longest = Math.max(...blocks.map(block => block.length));
  for (let at = 0; at < longest; at++) for (const block of blocks) if (at < block.length) out.push(block[at]);
  for (let at = 0; at < ecc; at++) for (const check of checks) out.push(check[at]);
  return out;
}

const MASKS: ((x: number, y: number) => boolean)[] = [
  (x, y) => (x + y) % 2 === 0, (_, y) => y % 2 === 0, x => x % 3 === 0, (x, y) => (x + y) % 3 === 0,
  (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0, (x, y) => x * y % 2 + x * y % 3 === 0,
  (x, y) => (x * y % 2 + x * y % 3) % 2 === 0, (x, y) => ((x + y) % 2 + x * y % 3) % 2 === 0,
];

function remainder(value: number, polynomial: number, length: number) {
  let rest = value;
  for (let step = 0; step < length; step++) rest = rest << 1 ^ (rest >> length - 1) * polynomial;
  return rest;
}

function penalty(grid: boolean[][]) {
  const size = grid.length;
  let score = 0, dark = 0;
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    if (grid[y][x]) dark++;
    if (x < size - 1 && y < size - 1 && grid[y][x] === grid[y][x + 1] && grid[y][x] === grid[y + 1][x] && grid[y][x] === grid[y + 1][x + 1]) score += 3;
  }
  const lines = [...grid, ...grid.map((_, x) => grid.map(row => row[x]))];
  for (const line of lines) {
    const text = line.map(cell => cell ? "1" : "0").join("");
    for (const run of text.match(/0{5,}|1{5,}/g) || []) score += run.length - 2;
    for (const finder of ["10111010000", "00001011101"]) for (let at = text.indexOf(finder); at >= 0; at = text.indexOf(finder, at + 1)) score += 40;
  }
  return score + Math.floor(Math.abs(dark * 20 - size * size * 10) / (size * size)) * 10;
}

/** The QR code as rows of dark cells, or null when the text is too long for this encoder. */
export function qrCode(text: string): boolean[][] | null {
  const bytes = new TextEncoder().encode(text);
  const version = VERSIONS.findIndex(([, groups], index) =>
    groups.reduce((sum, [blocks, size]) => sum + blocks * size, 0) >= bytes.length + (index < 9 ? 2 : 3)) + 1;
  if (!version) return null;
  const size = version * 4 + 17;
  const grid = Array.from({ length: size }, () => new Array<boolean>(size).fill(false));
  const fixed = grid.map(row => [...row]);
  const set = (x: number, y: number, dark: boolean) => { grid[y][x] = dark; fixed[y][x] = true; };

  for (let at = 0; at < size; at++) { set(6, at, at % 2 === 0); set(at, 6, at % 2 === 0); }
  for (const [cx, cy] of [[3, 3], [size - 4, 3], [3, size - 4]]) for (let dy = -4; dy <= 4; dy++) for (let dx = -4; dx <= 4; dx++) {
    const x = cx + dx, y = cy + dy, ring = Math.max(Math.abs(dx), Math.abs(dy));
    if (x >= 0 && x < size && y >= 0 && y < size) set(x, y, ring !== 2 && ring !== 4);
  }
  const centres = ALIGNMENT[version - 1];
  for (const cy of centres) for (const cx of centres) {
    if ((cx === 6 && (cy === 6 || cy === size - 7)) || (cx === size - 7 && cy === 6)) continue;
    for (let dy = -2; dy <= 2; dy++) for (let dx = -2; dx <= 2; dx++) set(cx + dx, cy + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
  }
  function format(mask: number) {
    const data = 1 << 3 | mask;
    const bits = (data << 10 | remainder(data, 0x537, 10)) ^ 0x5412;
    const bit = (index: number) => (bits >> index & 1) === 1;
    for (let at = 0; at <= 5; at++) set(8, at, bit(at));
    set(8, 7, bit(6)); set(8, 8, bit(7)); set(7, 8, bit(8));
    for (let at = 9; at < 15; at++) set(14 - at, 8, bit(at));
    for (let at = 0; at < 8; at++) set(size - 1 - at, 8, bit(at));
    for (let at = 8; at < 15; at++) set(8, size - 15 + at, bit(at));
    set(8, size - 8, true);
  }
  format(0);
  if (version >= 7) {
    const bits = version << 12 | remainder(version, 0x1f25, 12);
    for (let at = 0; at < 18; at++) {
      const dark = (bits >> at & 1) === 1, near = Math.floor(at / 3), far = size - 11 + at % 3;
      set(far, near, dark); set(near, far, dark);
    }
  }
  const stream = codewords(bytes, version);
  let next = 0;
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5;
    for (let step = 0; step < size; step++) for (let side = 0; side < 2; side++) {
      const x = right - side, y = (right + 1 & 2) === 0 ? size - 1 - step : step;
      if (!fixed[y][x] && next < stream.length * 8) { grid[y][x] = (stream[next >> 3] >> 7 - (next & 7) & 1) === 1; next++; }
    }
  }
  const flip = (mask: number) => { for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) if (!fixed[y][x] && MASKS[mask](x, y)) grid[y][x] = !grid[y][x]; };
  let best = 0, lowest = Infinity;
  for (let mask = 0; mask < 8; mask++) {
    flip(mask); format(mask);
    const score = penalty(grid);
    if (score < lowest) { best = mask; lowest = score; }
    flip(mask);
  }
  flip(best); format(best);
  return grid;
}
