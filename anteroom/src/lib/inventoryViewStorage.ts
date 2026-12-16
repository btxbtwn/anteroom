/**
 * Per-seller storage for the inventory table and listings sidebar view state
 * (search, filters, sort, status, table tab and scroll positions).
 *
 * The desktop app keeps its own state under the `local` scope. Hosted pages
 * bind the current Supabase account id before the workspace renders, so two
 * sellers sharing one tab never read each other's keys, and signing out or
 * switching accounts removes every seller's keys.
 */
export const INVENTORY_VIEW_STORAGE_BASES = [
  "anteroom.listingSearch.v1",
  "anteroom.listingFilters.v1",
  "anteroom.inventoryTable.v1",
  "anteroom.inventoryTableScroll.v1",
  "anteroom.listingScroll.v1",
] as const;

const LOCAL_SCOPE = "local";
const SCOPE_SEPARATOR = ":";

let scope: string | null = LOCAL_SCOPE;
const listeners = new Set<() => void>();

function sessionStorageOrNull(): Storage | undefined {
  try {
    return globalThis.sessionStorage;
  } catch {
    return undefined;
  }
}

export function getInventoryViewScope(): string | null {
  return scope;
}

/** The storage key for one view-state item in the current seller scope, or null when signed out. */
export function inventoryViewStorageKey(base: string, currentScope: string | null = scope): string | null {
  return currentScope === null ? null : `${base}${SCOPE_SEPARATOR}${currentScope}`;
}

export function onInventoryViewScopeChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * Bind the stores to one seller (their account id), or `null` while hosted and
 * signed out. Stores reload their memory from that seller's keys and notify
 * readers, so stale state from the previous account is never shown.
 */
export function setInventoryViewScope(next: string | null): void {
  const normalized = next === null ? null : String(next);
  if (normalized === scope) return;
  scope = normalized;
  listeners.forEach((listener) => listener());
}

/** Remove every persisted inventory/sidebar view-state key, including legacy unscoped ones. */
export function clearInventoryViewState(): void {
  const storage = sessionStorageOrNull();
  if (!storage) return;
  try {
    const remove: string[] = [];
    for (let index = 0; index < storage.length; index += 1) {
      const key = storage.key(index);
      if (!key) continue;
      if (INVENTORY_VIEW_STORAGE_BASES.some((base) => key === base || key.startsWith(base + SCOPE_SEPARATOR))) {
        remove.push(key);
      }
    }
    for (const key of remove) storage.removeItem(key);
  } catch {
    // Storage blocked: there is nothing to clear.
  }
}

/** Forget the current seller's view state and stop reading or writing it until the next account is bound. */
export function forgetInventoryViewState(): void {
  setInventoryViewScope(null);
  clearInventoryViewState();
}
