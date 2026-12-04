/** Date-only values stay in their recorded calendar day, independent of UTC/DST. */
export function dateOnly(value: string): Date {
  const [year, month, day] = value.split("-").map(Number);
  return new Date(year!, month! - 1, day!, 12);
}
