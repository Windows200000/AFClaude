// The splat of a one-off press: an uneven blot with two or three drops where the finger was, which soaks in and
// is gone. Never a circle or a ring (D-467), small (D-493). Pure: flow.ts gives it to the browser.
import { dice, type Size, type Spot } from "./ooze.ts";

/** How long it is to be seen, in ms. */
export const SPLAT_MS = 380;

const clamp = (value: number, least: number, most: number): number => Math.max(least, Math.min(most, value));
const round = (value: number): number => Math.round(value * 10) / 10;

/** A closed, soft outline round `at`, as far out as `radii` say. */
function blot(at: Spot, radii: readonly number[], turn: number): string {
  const points = radii.map((radius, index) => {
    const angle = turn + 2 * Math.PI * index / radii.length;
    return [at.x + radius * Math.cos(angle), at.y + radius * Math.sin(angle)] as const;
  });
  // through the middles of the sides, bent towards the corners
  const middle = (index: number): string => {
    const [ax, ay] = points[index % points.length]!;
    const [bx, by] = points[(index + 1) % points.length]!;
    return `${round((ax + bx) / 2)} ${round((ay + by) / 2)}`;
  };
  return `M ${middle(points.length - 1)} ${points.map(([x, y], index) =>
    `Q ${round(x)} ${round(y)} ${middle(index)}`).join(" ")} Z`;
}

/** The splat's way, as clip paths of one make: it lands small and spreads, the drops thrown a little further. */
export function splat(size: Size, at: Spot, seed: number): string[] {
  const random = dice(seed);
  const radius = clamp(size.h * 0.34, 9, 17);
  const radii = [...Array(11).keys()].map((index) => radius * (index % 2 === 0 ? 0.95 + random() * 0.45
    : 0.55 + random() * 0.3));
  const turn = random() * 2 * Math.PI;
  const count = 2 + (random() < 0.5 ? 0 : 1);
  const first = random() * 2 * Math.PI;
  const drops = [...Array(count).keys()].map((index) => ({
    angle: first + 2 * Math.PI * (index + random() * 0.5) / count, far: radius * (1.5 + random() * 0.6),
    radii: [...Array(5).keys()].map(() => 1.6 + random() * 2.2),
  }));
  return [0.4, 0.9, 1, 1.08].map((grown) => [
    blot(at, radii.map((value) => value * grown), turn),
    ...drops.map((drop) => {
      const far = drop.far * Math.min(1, 0.45 + 0.55 * grown);
      return blot({ x: clamp(at.x + far * Math.cos(drop.angle), 4, size.w - 4),
        y: clamp(at.y + far * Math.sin(drop.angle), 4, size.h - 4) }, drop.radii.map((value) =>
        value * Math.min(1, grown)), turn);
    }),
  ].join(" ")).map((path) => `path("${path}")`);
}
