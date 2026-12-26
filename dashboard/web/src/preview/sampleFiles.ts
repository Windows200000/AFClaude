// What the task-manager sends with its sample reply: one file of each kind, made here so that nothing is
// loaded from anywhere. The video is two seconds of a test picture.
import { fileOf } from "../components/files.ts";
import { FROST } from "./samplePictures.ts";
import type { SentFile } from "../views/types.ts";

const VIDEO = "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";

const bytes = (base64: string): Uint8Array<ArrayBuffer> => Uint8Array.from(atob(base64), (sign) => sign.charCodeAt(0));

/** A second of a soft tone as a WAV file. */
function tone(): ArrayBuffer {
  const rate = 8000;
  const view = new DataView(new ArrayBuffer(44 + rate * 2));
  const word = (at: number, text: string): void => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(at + i, text.charCodeAt(i));
  };
  word(0, "RIFF");
  view.setUint32(4, 36 + rate * 2, true);
  word(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  word(36, "data");
  view.setUint32(40, rate * 2, true);
  for (let i = 0; i < rate; i += 1) {
    view.setInt16(44 + i * 2, Math.sin(i * 2 * Math.PI * 440 / rate) * Math.sin(i * Math.PI / rate) * 6000, true);
  }
  return view.buffer;
}

/** A made-up report: one page for each list of lines, the first line its heading. */
export function pdf(pages: readonly (readonly string[])[]): string {
  const stream = (lines: readonly string[]): string => `0.45 0.35 0.85 rg 0 800 595 42 re f 0 g\n${lines.map((line, n) =>
    `BT /F1 ${n === 0 ? 28 : 16} Tf 48 ${n === 0 ? 740 : 720 - n * 30} Td (${line}) Tj ET`).join("\n")}`;
  const font = 3 + pages.length * 2;
  const objects = ["<< /Type /Catalog /Pages 2 0 R >>",
    `<< /Type /Pages /Kids [${pages.map((_, n) => `${3 + n * 2} 0 R`).join(" ")}] /Count ${pages.length} >>`,
    ...pages.flatMap((lines, n) => [
      `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents ${4 + n * 2} 0 R /Resources << /Font << /F1 ${font} 0 R >> >> >>`,
      `<< /Length ${stream(lines).length} >>\nstream\n${stream(lines)}\nendstream`]),
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"];
  let out = "%PDF-1.4\n";
  const at = objects.map((object, n) => {
    const start = out.length;
    out += `${n + 1} 0 obj\n${object}\nendobj\n`;
    return start;
  });
  const table = out.length;
  out += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n${
    at.map((start) => `${String(start).padStart(10, "0")} 00000 n \n`).join("")}`;
  return `${out}trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${table}\n%%EOF\n`;
}

const NOTES = ["# What changed", "", "- Photos are shrunk before they are stored.", "- Old photos were shrunk too.",
  "- A photo now takes about 2 seconds instead of 9.", "", "## Still open", "", "- Videos keep their size.",
  "- The sort menu has no search yet.", ""].join("\n");

const file = (parts: BlobPart[], name: string, type: string): SentFile => fileOf(new File(parts, name, { type }));

export const SENT: readonly SentFile[] = [
  { name: "photo-after-shrinking.png", type: "image/png", size: 48_000, src: FROST.src },
  file([NOTES], "what-changed.txt", "text/plain"),
  file([pdf([["Upload times", "Before and after shrinking the photos.", "Made-up numbers for the preview."],
    ["Before", "Photo, slow connection: 9 seconds", "Video, slow connection: 41 seconds"],
    ["After", "Photo, slow connection: 2 seconds", "Video, slow connection: 41 seconds"]])],
  "upload-times.pdf", "application/pdf"),
  file([tone()], "done-signal.wav", "audio/wav"),
  file([bytes(VIDEO)], "upload-test-run-on-the-slow-connection.mp4", "video/mp4"),
  file([new Uint8Array(2300)], "measurements.bin", ""),
];
