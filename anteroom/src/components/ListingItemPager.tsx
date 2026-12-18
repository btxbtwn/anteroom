import { useQueryClient } from "@tanstack/react-query";
import { ChevronLeftIcon, ChevronRightIcon } from "lucide-react";
import { useCallback, useDeferredValue, useEffect, useMemo } from "react";
import { prefetchListingReads } from "../api/navigationQueries";
import { preloadListingCode } from "../app/pageLoaders";
import { commitUnsavedWork } from "../lib/unsavedWork";
import { useNavigationIntent } from "../lib/useNavigationIntent";
import { isConfirmDialogOpen } from "../ui/confirmDialog";
import { stopTitlebarDrag } from "./WorkspaceTopbar";
import { Button } from "./ui/button";
import { Tooltip, TooltipPopup, TooltipTrigger } from "./ui/tooltip";
import { useListingSearch } from "./sidebar/listingSearch";
import type { Listing } from "./sidebar/listingShelves";
import { shelveListings } from "./sidebar/shelveListings";
import { keptOpenListingId, useSidebarFilters } from "./sidebar/sidebarFilters";

export type ItemNavDirection = "prev" | "next";

export interface AdjacentListings {
  index: number;
  total: number;
  prevId: string | null;
  nextId: string | null;
}

/**
 * The open listing's position and neighbors inside the sidebar's currently
 * visible (tabbed, searched, filtered and sorted) list.
 */
export function adjacentListings(
  shown: readonly { id: string }[],
  currentId: string | null,
): AdjacentListings {
  if (!currentId) return { index: -1, total: shown.length, prevId: null, nextId: null };
  const index = shown.findIndex((item) => item.id === currentId);
  if (index < 0) return { index: -1, total: shown.length, prevId: null, nextId: null };
  return {
    index,
    total: shown.length,
    prevId: index > 0 ? shown[index - 1].id : null,
    nextId: index < shown.length - 1 ? shown[index + 1].id : null,
  };
}

/**
 * Keyboard shortcuts for stepping between items in the editor:
 * - `k` / `Alt+ArrowUp` -> previous item
 * - `j` / `Alt+ArrowDown` -> next item
 *
 * Chosen to avoid conflicts with `[` (nav rail), `/` (settings search),
 * `⌘J`/`Ctrl+J` (Ant chat), `⌘K`/`Ctrl+K` (command menu, #1934) and
 * `⌘B`/`Ctrl+B` (sidebar toggle, #1934).
 */
export function itemNavDirectionFromEvent(
  event: Pick<KeyboardEvent, "key" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey" | "defaultPrevented"> & {
    isComposing?: boolean;
  },
): ItemNavDirection | null {
  if (event.defaultPrevented || event.isComposing) return null;
  if (typeof event.key !== "string") return null;
  if (event.altKey && !event.metaKey && !event.ctrlKey && !event.shiftKey) {
    if (event.key === "ArrowUp") return "prev";
    if (event.key === "ArrowDown") return "next";
    return null;
  }
  if (!event.altKey && !event.metaKey && !event.ctrlKey && !event.shiftKey) {
    const key = event.key.toLowerCase();
    if (key === "k") return "prev";
    if (key === "j") return "next";
  }
  return null;
}

const MODAL_SELECTOR =
  '[role="dialog"]:not([hidden]):not([aria-hidden="true"]), [role="alertdialog"]:not([hidden]):not([aria-hidden="true"]), [aria-modal="true"]:not([hidden]):not([aria-hidden="true"])';
const INTERACTIVE_TEXT_SELECTOR =
  '[contenteditable="true"], [contenteditable=""], [role="textbox"], [role="combobox"], [role="searchbox"], [role="listbox"], [role="menu"]';

/** Never hijack keystrokes while typing in a field or interacting with an open dialog/menu. */
export function shouldIgnoreItemNavTarget(
  target: EventTarget | null,
  root: Document | null = typeof document !== "undefined" ? document : null,
): boolean {
  if (isConfirmDialogOpen()) return true;
  if (target instanceof HTMLElement) {
    if (
      target.tagName === "INPUT"
      || target.tagName === "TEXTAREA"
      || target.tagName === "SELECT"
      || target.isContentEditable
      || target.closest(INTERACTIVE_TEXT_SELECTOR) !== null
    ) {
      return true;
    }
  }
  if (root?.querySelector(MODAL_SELECTOR) !== null) return true;
  return false;
}

interface Props {
  conversations: Listing[] | undefined;
  selectedConvId: string | null;
  /** True only while the listing editor is on screen (not covered by another view or mobile list). */
  active: boolean;
  variant: "desktop" | "mobile";
  onSelect: (id: string) => void;
}

/**
 * Previous / next item controls for the editor header (desktop topbar and
 * phone bar) plus keyboard shortcuts (`K`/`J` and `Alt+↑`/`Alt+↓`). Walks the
 * sidebar's current tab, search, filters and sort without forcing App or the
 * open editor to re-render when search or filters change.
 */
export function ListingItemPager({
  conversations,
  selectedConvId,
  active,
  variant,
  onSelect,
}: Props) {
  const queryClient = useQueryClient();
  const { filters, followed } = useSidebarFilters();
  const listingQuery = useListingSearch();
  const deferredQuery = useDeferredValue(listingQuery);
  const needle = deferredQuery.trim().toLowerCase();

  const keptOpenId = keptOpenListingId(selectedConvId, followed, filters.status);
  const { shown } = useMemo(
    () => shelveListings(conversations || [], needle, filters, keptOpenId),
    [conversations, needle, filters, keptOpenId],
  );
  const { index, total, prevId, nextId } = useMemo(
    () => adjacentListings(shown, selectedConvId),
    [shown, selectedConvId],
  );

  const goTo = useCallback(
    (id: string | null) => {
      if (!id) return;
      commitUnsavedWork();
      onSelect(id);
    },
    [onSelect],
  );

  const prepareListing = useCallback(
    (id: string | null) => {
      if (!id) return;
      preloadListingCode();
      const controller = new AbortController();
      void prefetchListingReads(queryClient, id, { signal: controller.signal, background: true });
      return () => controller.abort();
    },
    [queryClient],
  );
  const prevIntent = useNavigationIntent(() => prepareListing(prevId));
  const nextIntent = useNavigationIntent(() => prepareListing(nextId));

  const visible = active && index >= 0 && total > 1;

  useEffect(() => {
    if (!visible) return;
    const onKeyDown = (event: KeyboardEvent) => {
      const direction = itemNavDirectionFromEvent(event);
      if (!direction || shouldIgnoreItemNavTarget(event.target)) return;
      const targetId = direction === "prev" ? prevId : nextId;
      if (!targetId) return;
      event.preventDefault();
      goTo(targetId);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [visible, prevId, nextId, goTo]);

  if (!visible) return null;

  if (variant === "mobile") {
    return (
      <div role="group" aria-label="Item navigation" className="mobile-item-pager">
        <button
          type="button"
          className="mobile-item-pager-btn"
          aria-label="Previous item"
          title="Previous item"
          aria-keyshortcuts="k Alt+ArrowUp"
          disabled={!prevId}
          onClick={() => goTo(prevId)}
          {...prevIntent}
        >
          <ChevronLeftIcon className="size-4.5" aria-hidden="true" />
        </button>
        <span className="mobile-item-pager-divider" aria-hidden="true" />
        <button
          type="button"
          className="mobile-item-pager-btn"
          aria-label="Next item"
          title="Next item"
          aria-keyshortcuts="j Alt+ArrowDown"
          disabled={!nextId}
          onClick={() => goTo(nextId)}
          {...nextIntent}
        >
          <ChevronRightIcon className="size-4.5" aria-hidden="true" />
        </button>
      </div>
    );
  }

  return (
    <div
      role="group"
      aria-label="Item navigation"
      className="relative flex shrink-0 items-center gap-0.5 [-webkit-app-region:no-drag]"
    >
      <span
        className="px-1.5 text-xs text-muted-foreground tabular-nums"
        aria-live="polite"
        aria-atomic="true"
      >
        {index + 1} / {total}
      </span>
      <Tooltip disabled={!prevId}>
        <TooltipTrigger
          render={
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="[-webkit-app-region:no-drag]"
              aria-label="Previous item"
              aria-keyshortcuts="k Alt+ArrowUp"
              disabled={!prevId}
              onMouseDown={stopTitlebarDrag}
              onClick={() => goTo(prevId)}
              {...prevIntent}
            />
          }
        >
          <ChevronLeftIcon className="size-4" aria-hidden="true" />
        </TooltipTrigger>
        <TooltipPopup side="bottom">Previous item (K)</TooltipPopup>
      </Tooltip>
      <Tooltip disabled={!nextId}>
        <TooltipTrigger
          render={
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="[-webkit-app-region:no-drag]"
              aria-label="Next item"
              aria-keyshortcuts="j Alt+ArrowDown"
              disabled={!nextId}
              onMouseDown={stopTitlebarDrag}
              onClick={() => goTo(nextId)}
              {...nextIntent}
            />
          }
        >
          <ChevronRightIcon className="size-4" aria-hidden="true" />
        </TooltipTrigger>
        <TooltipPopup side="bottom">Next item (J)</TooltipPopup>
      </Tooltip>
    </div>
  );
}
