import { useSyncExternalStore } from "react";
import type { QueryClient } from "@tanstack/react-query";
import type { BulkMarketplacePerform, BulkMarketplaceResult } from "./api/bulkMarketplace";
import { runMarketplaceTasks, type MarketplaceTask } from "./bulkMarketplace";

export interface BulkMarketplaceRun {
  id: number;
  tasks: MarketplaceTask[];
  activeIds: ReadonlySet<string>;
  running: boolean;
  stopRequested: boolean;
}

let nextId = 1;
let runs: BulkMarketplaceRun[] = [];
const listeners = new Set<() => void>();
const controls = new Map<number, { stop: boolean }>();

function emit() {
  runs = [...runs];
  for (const listener of listeners) listener();
}

export function subscribeBulkMarketplaceRuns(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function bulkMarketplaceRunsSnapshot(): BulkMarketplaceRun[] {
  return runs;
}

export function useBulkMarketplaceRuns(): BulkMarketplaceRun[] {
  return useSyncExternalStore(subscribeBulkMarketplaceRuns, bulkMarketplaceRunsSnapshot, bulkMarketplaceRunsSnapshot);
}

function replaceRun(id: number, patch: Partial<BulkMarketplaceRun>) {
  runs = runs.map((run) => run.id === id ? { ...run, ...patch } : run);
  emit();
}

/** Run reviewed marketplace actions in the background; closing the dialog does not stop them. */
export function startBulkMarketplaceRun(
  tasks: readonly MarketplaceTask[],
  perform: (body: BulkMarketplacePerform) => Promise<BulkMarketplaceResult>,
  client: QueryClient,
): number {
  const id = nextId++;
  const control = { stop: false };
  controls.set(id, control);
  runs = [...runs, { id, tasks: tasks.map((task) => ({ ...task })), activeIds: new Set(), running: true, stopRequested: false }];
  emit();
  void runMarketplaceTasks(tasks, perform, () => control.stop, (progress, active) => {
    replaceRun(id, { tasks: progress, activeIds: active });
  }).then((finished) => {
    controls.delete(id);
    replaceRun(id, { tasks: finished, activeIds: new Set(), running: false, stopRequested: unionStopped(finished) });
    for (const key of ["conversations", "analytics", "automation-approvals", "listing-sheet", "home"]) {
      void client.invalidateQueries({ queryKey: [key] });
    }
    for (const task of finished) {
      for (const key of ["marketplace-listings", "native-marketplaces", "listing", "conversation", "price-drop-preview"]) {
        void client.invalidateQueries({ queryKey: [key, task.id] });
      }
    }
  });
  return id;
}

function unionStopped(tasks: readonly MarketplaceTask[]) {
  return tasks.some((task) => task.state === "pending");
}

export function stopBulkMarketplaceRun(id: number) {
  const control = controls.get(id);
  if (control) control.stop = true;
  replaceRun(id, { stopRequested: true });
}

export function dismissBulkMarketplaceRun(id: number) {
  runs = runs.filter((run) => run.id !== id);
  emit();
}

/** Test isolation: drop every stored run and its stop control. */
export function resetBulkMarketplaceRuns() {
  runs = [];
  controls.clear();
  nextId = 1;
}
