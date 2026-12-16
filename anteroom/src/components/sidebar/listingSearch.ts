import { useSyncExternalStore } from "react";
import { inventoryViewStorageKey, onInventoryViewScopeChange } from "../../lib/inventoryViewStorage";

const STORAGE_KEY = "anteroom.listingSearch.v1";

function loadSearch(): string {
  const key = inventoryViewStorageKey(STORAGE_KEY);
  if (!key) return "";
  try {
    return globalThis.sessionStorage?.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function persistSearch(value: string): void {
  const key = inventoryViewStorageKey(STORAGE_KEY);
  if (!key) return;
  try {
    if (value) globalThis.sessionStorage?.setItem(key, value);
    else globalThis.sessionStorage?.removeItem(key);
  } catch {
    // Storage blocked or full: search still works until reload.
  }
}

/**
 * The inventory search box's text. The sidebar, the phone search bar and the
 * inventory table share it, but the workspace around them does not read it,
 * so typing re-renders only the lists it filters, not the open listing or chat.
 */
let query = loadSearch();
const listeners = new Set<() => void>();

export function setListingSearch(value: string): void {
  if (value === query) return;
  query = value;
  persistSearch(value);
  listeners.forEach((listener) => listener());
}

export function getListingSearch(): string {
  return query;
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useListingSearch(): string {
  return useSyncExternalStore(subscribe, getListingSearch, getListingSearch);
}

onInventoryViewScopeChange(() => {
  query = loadSearch();
  listeners.forEach((listener) => listener());
});

export function reloadListingSearchForTest(): void {
  query = loadSearch();
  listeners.forEach((listener) => listener());
}
