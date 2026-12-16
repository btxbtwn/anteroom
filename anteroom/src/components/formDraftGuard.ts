import { useEffect, useId, useSyncExternalStore } from "react";

/**
 * Form widgets that keep unblurred edits in local state register here so a
 * listing refresh waits instead of replacing the value the seller is typing.
 */
const drafts = new Map<string, Set<string>>();
const listeners = new Set<() => void>();

export function setFormDraftDirty(convId: string, editor: string, dirty: boolean): void {
  const current = drafts.get(convId);
  const present = Boolean(current?.has(editor));
  if (dirty === present) return;
  if (dirty) {
    if (current) current.add(editor);
    else drafts.set(convId, new Set([editor]));
  } else {
    current?.delete(editor);
    if (current && !current.size) drafts.delete(convId);
  }
  listeners.forEach(listener => listener());
}

export function hasDirtyFormDrafts(convId: string): boolean {
  return Boolean(drafts.get(convId)?.size);
}

export function useFormDraftGuard(convId: string | undefined, dirty: boolean): void {
  const editor = useId();
  useEffect(() => {
    if (!convId) return;
    setFormDraftDirty(convId, editor, dirty);
    return () => setFormDraftDirty(convId, editor, false);
  }, [convId, editor, dirty]);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function useHasDirtyFormDrafts(convId: string): boolean {
  return useSyncExternalStore(
    subscribe,
    () => hasDirtyFormDrafts(convId),
    () => false,
  );
}
