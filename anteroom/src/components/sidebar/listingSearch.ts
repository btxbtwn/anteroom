import { useSyncExternalStore } from "react";

const STORAGE_KEY = "anteroom.listingSearch.v1";

function loadSearch(): string {
  try {
    return globalThis.sessionStorage?.getItem(STORAGE_KEY) ?? "";
  } catch {
    return "";
  }
}

function persistSearch(value: string): void {
  try {
    if (value) globalThis.sessionStorage?.setItem(STORAGE_KEY, value);
    else globalThis.sessionStorage?.removeItem(STORAGE_KEY);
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

export function reloadListingSearchForTest(): void {
  query = loadSearch();
  listeners.forEach((listener) => listener());
}
