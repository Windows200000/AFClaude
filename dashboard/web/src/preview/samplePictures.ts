// Made-up screens of the invented garden app, drawn here so that the preview needs no picture files.
import type { Picture } from "../views/types.ts";

const WIDTH = 240;
const HEIGHT = 320;

const rect = (x: number, y: number, width: number, height: number, fill: string, round = 6): string =>
  `<rect x="${x}" y="${y}" width="${width}" height="${height}" rx="${round}" fill="${fill}"/>`;
const words = (x: number, y: number, text: string, size = 15, fill = "#1d2b2c"): string =>
  `<text x="${x}" y="${y}" font-family="sans-serif" font-size="${size}" fill="${fill}">${text}</text>`;

function screen(label: string, alt: string, title: string, body: string): Picture {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${WIDTH}" height="${HEIGHT}" viewBox="0 0 ${WIDTH} ${
    HEIGHT}">${rect(0, 0, WIDTH, HEIGHT, "#f3f7f4", 0)}${rect(0, 0, WIDTH, 44, "#19838f", 0)}${
    words(14, 28, title, 17, "#fff")}${body}</svg>`;
  return { label, alt, width: WIDTH, height: HEIGHT, src: `data:image/svg+xml,${encodeURIComponent(svg)}` };
}

/** Headings with their plants under them. */
function grouped(groups: readonly (readonly [string, string, number])[]): string {
  let y = 58;
  return groups.map(([name, color, plants]) => {
    let out = words(14, y + 12, name) + rect(14, y + 18, 212, 3, color, 1);
    y += 28;
    for (let plant = 0; plant < plants; plant += 1) {
      out += rect(14, y, 18, 18, color, 9) + rect(40, y + 5, 90 + (plant * 37) % 70, 8, "#b9c6c2", 4);
      y += 24;
    }
    y += 10;
    return out;
  }).join("");
}

export const GROUPINGS: readonly Picture[] = [
  screen("A", "The plant list under one heading for each bed.", "By bed",
    grouped([["Bed 1", "#4f9d69", 3], ["Bed 2", "#c9783c", 2], ["Bed 3", "#8a6fc0", 2]])),
  screen("B", "The plant list under one heading for each sowing month.", "By month",
    grouped([["March", "#d7a52c", 2], ["April", "#4f9d69", 4], ["May", "#c2566b", 1]])),
  screen("C", "The plant list under one heading for each plant family.", "By family",
    grouped([["Beans", "#4f9d69", 2], ["Onions", "#8a6fc0", 3], ["Cabbages", "#3f88c5", 2]])),
];

export const FROST: Picture = screen("A frost warning on a bed", "A bed of the plan with a frost warning over it.",
  "Bed 2", [rect(14, 60, 212, 46, "#dbeafa"), words(26, 80, "Frost tonight", 16, "#1c4f80"),
    words(26, 98, "Cover the beans", 13, "#1c4f80"),
    ...[0, 1, 2, 3, 4, 5].map((n) => rect(14 + (n % 3) * 74, 124 + Math.floor(n / 3) * 92, 64, 80, "#8b6b4a")
      + rect(32 + (n % 3) * 74, 148 + Math.floor(n / 3) * 92, 28, 28, "#5fae72", 14))].join(""));

/** One whose 30 days are over. */
export const GONE: Picture = { label: "A", src: null, alt: "", width: WIDTH, height: HEIGHT };
