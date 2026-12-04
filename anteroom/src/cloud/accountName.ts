export const DISPLAY_NAME_MAX_LENGTH = 60;

export function normalizeDisplayName(value: unknown): string {
  return typeof value === "string" ? value.trim().slice(0, DISPLAY_NAME_MAX_LENGTH).trimEnd() : "";
}

export function accountDisplayName(metadata: Record<string, unknown>): string {
  // An explicit blank display name lets a seller use the generic greeting.
  if (typeof metadata.display_name === "string") return normalizeDisplayName(metadata.display_name);
  return normalizeDisplayName(metadata.full_name) || normalizeDisplayName(metadata.name);
}
