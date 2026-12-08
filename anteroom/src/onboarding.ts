import { useSyncExternalStore } from "react";
import { api } from "./api/client";
import { hasHostedApiSession } from "./api/transport";

const SETUP_GUIDE_KEY = "anteroom.setup-guide";
const LEGACY_SETUP_GUIDE_KEY = "vendoo-studio.setup-guide";
const CHECKLIST_DISMISSED_KEY = "anteroom.getting-started-dismissed";
const CHECKLIST_REOPENED_KEY = "anteroom.getting-started-reopened";

const checklistListeners = new Set<() => void>();
let checklistSnapshot = readChecklistState();

function readChecklistState(): { dismissed: boolean; reopened: boolean } {
  try {
    return {
      dismissed: localStorage.getItem(CHECKLIST_DISMISSED_KEY) === "1",
      reopened: localStorage.getItem(CHECKLIST_REOPENED_KEY) === "1",
    };
  } catch {
    return { dismissed: false, reopened: false };
  }
}

function emitChecklistState(): void {
  checklistSnapshot = readChecklistState();
  for (const listener of checklistListeners) listener();
}

function subscribeChecklist(listener: () => void): () => void {
  checklistListeners.add(listener);
  return () => { checklistListeners.delete(listener); };
}

export function dismissGettingStarted(): void {
  try {
    localStorage.setItem(CHECKLIST_DISMISSED_KEY, "1");
    localStorage.removeItem(CHECKLIST_REOPENED_KEY);
  } catch {
    /* ignore quota / private-mode failures */
  }
  emitChecklistState();
}

export function reopenGettingStarted(): void {
  try {
    localStorage.removeItem(CHECKLIST_DISMISSED_KEY);
    localStorage.setItem(CHECKLIST_REOPENED_KEY, "1");
  } catch {
    /* ignore quota / private-mode failures */
  }
  emitChecklistState();
}

export function useGettingStartedState(): { dismissed: boolean; reopened: boolean } {
  return useSyncExternalStore(
    subscribeChecklist,
    () => {
      const current = readChecklistState();
      if (current.dismissed !== checklistSnapshot.dismissed || current.reopened !== checklistSnapshot.reopened) {
        checklistSnapshot = current;
      }
      return checklistSnapshot;
    },
    () => ({ dismissed: false, reopened: false }),
  );
}

export function isSetupGuideDismissed(): boolean {
  try {
    return (
      localStorage.getItem(SETUP_GUIDE_KEY) === "done" ||
      localStorage.getItem(LEGACY_SETUP_GUIDE_KEY) === "done"
    );
  } catch {
    return false;
  }
}

export function dismissSetupGuide(): void {
  try {
    localStorage.setItem(SETUP_GUIDE_KEY, "done");
  } catch {
    /* ignore quota / private-mode failures */
  }
  if (hasHostedApiSession()) return;
  void api.settings.dismissSetupGuide().catch(() => {
    /* status on the next launch can still hide the auto-prompt */
  });
}
