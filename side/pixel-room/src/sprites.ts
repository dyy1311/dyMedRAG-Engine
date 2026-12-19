// 格子图。一个字母一格，16 格宽。点号留白，其余字母到调色板取色。

const INK = "#1c2422";
const SKIN = "#f3c7a4";

export type Palette = Record<string, string>;

export function palette(hair: string, accent: string, gown: string): Palette {
  return {
    o: INK,
    k: hair,
    s: SKIN,
    e: INK,
    w: "#f7f5f0",
    a: accent,
    p: "#31404c",
    h: INK,
    g: gown,
  };
}

export function sprite(rows: string[]): string[] {
  rows.forEach((row, i) => {
    if (row.length !== 16) {
      throw new Error("精灵第 " + i + " 行长度是 " + row.length);
    }
  });
  return rows;
}

export const DOCTOR_A = sprite([
  "................",
  ".....okkkko.....",
  "....okkkkko.....",
  ".....osssso.....",
  ".....oseeso.....",
  ".....osssso.....",
  "......oooo......",
  ".....owwwwo.....",
  "....owwwwwwo....",
  "....owawaawo....",
  "....owwwwwwo....",
  ".....owwwwo.....",
  ".....op..po.....",
  ".....op..po.....",
  ".....op..po.....",
  ".....oh..ho.....",
]);

export const DOCTOR_B = sprite([
  "................",
  ".....okkkko.....",
  "....okkkkkko....",
  "....osssssso....",
  "....ose..eso....",
  "....osssssso....",
  "......oooo......",
  ".....owwwwo.....",
  "....owwwwwwo....",
  "....owaaaawo....",
  "....owwwwwwo....",
  ".....owwwwo.....",
  ".....op..po.....",
  ".....op..po.....",
  ".....op..po.....",
  ".....oh..ho.....",
]);

export const PATIENT = sprite([
  "................",
  ".....okkkko.....",
  "....okkkkko.....",
  ".....osssso.....",
  ".....oseeso.....",
  ".....osssso.....",
  "......oooo......",
  ".....oggggo.....",
  "....oggggggo....",
  "....oggggggo....",
  ".....oggggo.....",
  ".....og..go.....",
  ".....og..go.....",
  ".....oo..oo.....",
]);

export const PAL_A = palette("#2a241e", "#245b86", "#6e97ab");
export const PAL_B = palette("#3a2c24", "#1f6f66", "#6e97ab");
export const PAL_P = palette("#4a382c", "#6e97ab", "#6e97ab");
