import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { XIcon } from "lucide-react";
import { api } from "../api/client";
import { labelColor, labelDotClass } from "../labelColors";
import { cn } from "../lib/utils";
import { addLabel, removeLabel, splitLabels } from "./itemLabels";
import { LABEL_COSTS_QUERY_KEY } from "./labelCosts";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { useListingSessionActive } from "./listingSession";

const RECENT_LABELS_KEYS = ["anteroom.recent-labels", "vendoo-studio.recent-labels"] as const;

function readLegacyStoredLabels(): string[] {
  try {
    const labels: string[] = [];
    for (const key of RECENT_LABELS_KEYS) {
      const parsed = JSON.parse(localStorage.getItem(key) || "[]");
      if (Array.isArray(parsed)) {
        for (const item of parsed) {
          if (typeof item === "string" && item.trim() && !labels.includes(item)) labels.push(item);
        }
      }
    }
    return labels;
  } catch {
    return [];
  }
}

function clearLegacyStoredLabels() {
  try {
    for (const key of RECENT_LABELS_KEYS) localStorage.removeItem(key);
  } catch {
    /* ignore quota / private-mode failures */
  }
}

/**
 * Seller's full label history: recent suggestions, labels on existing listings,
 * labels linked to inventory purchase expenses, and colored labels, minus any
 * suggestions the seller explicitly deleted.
 */
export function useLabelHistory(enabled = true) {
  const queryClient = useQueryClient();
  const sessionActive = useListingSessionActive();
  const active = enabled && sessionActive;
  const migratedLabelsRef = useRef(false);

  const { data: conversations } = useQuery({
    queryKey: ["conversations"],
    queryFn: ({ signal }) => api.conversations.list({ signal }),
    enabled: active,
  });

  const { data: uiPrefs } = useQuery({
    queryKey: ["settings-ui"],
    queryFn: api.settings.ui,
    enabled: active,
  });

  const { data: labelCostData } = useQuery({
    queryKey: LABEL_COSTS_QUERY_KEY,
    queryFn: ({ signal }) => api.businessExpenses.labelCosts(signal),
    enabled: active,
  });

  useEffect(() => {
    if (!active || !uiPrefs || migratedLabelsRef.current) return;
    migratedLabelsRef.current = true;
    const legacy = readLegacyStoredLabels();
    if (!legacy.length) return;
    if ((uiPrefs.recent_vendoo_labels || []).length) {
      clearLegacyStoredLabels();
      return;
    }
    void api.settings
      .setUi({ recent_vendoo_labels: legacy })
      .then(() => {
        clearLegacyStoredLabels();
        queryClient.invalidateQueries({ queryKey: ["settings-ui"] });
      })
      .catch(() => {
        migratedLabelsRef.current = false;
      });
  }, [active, uiPrefs, queryClient]);

  const hiddenLabelKeys = useMemo(
    () => new Set((uiPrefs?.hidden_vendoo_labels || []).map((label) => label.toLowerCase())),
    [uiPrefs?.hidden_vendoo_labels],
  );

  const allLabels = useMemo(() => {
    const seen = new Set<string>(hiddenLabelKeys);
    const ordered: string[] = [];
    for (const label of [
      ...(uiPrefs?.recent_vendoo_labels || []),
      ...readLegacyStoredLabels(),
      ...(conversations || []).flatMap((item) => item.vendoo_labels || []),
      ...(labelCostData?.available_labels || []),
      ...Object.keys(uiPrefs?.label_colors || {}),
    ]) {
      const cleaned = label.trim();
      if (!cleaned) continue;
      const key = cleaned.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      ordered.push(cleaned);
    }
    return ordered;
  }, [conversations, uiPrefs?.recent_vendoo_labels, uiPrefs?.label_colors, labelCostData?.available_labels, hiddenLabelKeys]);

  const forgetLabel = useCallback((label: string) => {
    const key = label.toLowerCase();
    queryClient.setQueryData(["settings-ui"], (prev: typeof uiPrefs) => prev && {
      ...prev,
      recent_vendoo_labels: (prev.recent_vendoo_labels || []).filter((item) => item.toLowerCase() !== key),
      hidden_vendoo_labels: [label, ...(prev.hidden_vendoo_labels || [])],
    });
    void api.settings
      .setUi({ forget_label: label })
      .catch(() => { /* best-effort; refetch below restores truth */ })
      .finally(() => queryClient.invalidateQueries({ queryKey: ["settings-ui"] }));
  }, [queryClient]);

  const rememberLabels = useCallback((raw: string) => {
    const list = splitLabels(raw);
    if (!list.length) return;
    void api.settings
      .setUi({ remember_labels: list, restore_labels: list })
      .then((prefs) => queryClient.setQueryData(["settings-ui"], prefs))
      .catch(() => { /* best-effort */ });
  }, [queryClient]);

  return {
    allLabels,
    labelColors: uiPrefs?.label_colors,
    labelPools: labelCostData?.pools ?? [],
    forgetLabel,
    rememberLabels,
  };
}

export interface LabelsInputProps {
  id: string;
  value: string;
  onChange: (next: string) => void;
  /** Optional callback whenever the uncommitted draft text changes (e.g. so submit can include it). */
  onDraftChange?: (draft: string) => void;
  /** Reset open menu and uncommitted text when switching items. */
  resetKey?: string;
  /** Flush a pending blur-commit draft when `resetKey` changes (default true, for switching items). */
  flushOnReset?: boolean;
  placeholder?: string;
  /** Called when Enter is pressed with an empty draft and no suggestion selected. */
  onEmptyEnter?: (event: KeyboardEvent<HTMLInputElement>) => void;
  /** Float the suggestions list over content below instead of expanding layout in flow. */
  floating?: boolean;
  /** Optional externally-fetched label history (avoids duplicate hook calls when parent needs pools). */
  history?: ReturnType<typeof useLabelHistory>;
  /** Optional accessible name for the text input (overrides the associated `<label>`). */
  ariaLabel?: string;
  disabled?: boolean;
}

export function LabelsInput({
  id,
  value,
  onChange,
  onDraftChange,
  resetKey,
  flushOnReset = true,
  placeholder = "Add labels",
  onEmptyEnter,
  floating = false,
  history,
  ariaLabel,
  disabled = false,
}: LabelsInputProps) {
  const internalHistory = useLabelHistory(!history);
  const { allLabels, labelColors, forgetLabel } = history ?? internalHistory;

  const [menuOpen, setMenuOpen] = useState(false);
  const [activeSuggestion, setActiveSuggestion] = useState(-1);
  const [draft, setDraft] = useState("");
  const [prevResetKey, setPrevResetKey] = useState(resetKey);
  if (resetKey !== undefined && prevResetKey !== resetKey) {
    setPrevResetKey(resetKey);
    setMenuOpen(false);
    setActiveSuggestion(-1);
    setDraft("");
  }
  const draftRef = useRef("");
  const valueRef = useRef(value);
  const onChangeRef = useRef(onChange);
  const onDraftChangeRef = useRef(onDraftChange);
  const flushOnResetRef = useRef(flushOnReset);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const blurTimerRef = useRef<number | null>(null);

  useEffect(() => {
    valueRef.current = value;
  }, [value]);

  useEffect(() => {
    onChangeRef.current = onChange;
  }, [onChange]);

  useEffect(() => {
    onDraftChangeRef.current = onDraftChange;
  }, [onDraftChange]);

  useEffect(() => {
    flushOnResetRef.current = flushOnReset;
  }, [flushOnReset]);

  useEffect(() => {
    if (resetKey !== undefined) {
      draftRef.current = "";
      onDraftChangeRef.current?.("");
    }
    return () => {
      // If blur already started the 120 ms commit timer right before switching
      // listings (unmount or resetKey change), flush the typed label to the
      // previous item's onChange before cancelling the timer unless flushOnReset is false.
      if (blurTimerRef.current !== null) {
        window.clearTimeout(blurTimerRef.current);
        blurTimerRef.current = null;
        if (flushOnResetRef.current) {
          const parts = splitLabels(draftRef.current);
          if (parts.length) {
            let next = valueRef.current;
            for (const part of parts) next = addLabel(next, part);
            draftRef.current = "";
            valueRef.current = next;
            onChangeRef.current(next);
          }
        }
      }
    };
  }, [resetKey]);

  const currentLabels = splitLabels(value);
  const selectedKeys = new Set(currentLabels.map((label) => label.toLowerCase()));
  const token = draft.trim().toLowerCase();
  const suggestions = allLabels.filter((label) => {
    const key = label.toLowerCase();
    if (selectedKeys.has(key)) return false;
    return !token || key.includes(token);
  });

  const updateDraft = (next: string) => {
    draftRef.current = next;
    setDraft(next);
    onDraftChange?.(next);
  };

  const commitValue = (nextValue: string, nextDraft = "") => {
    valueRef.current = nextValue;
    updateDraft(nextDraft);
    setActiveSuggestion(-1);
    onChange(nextValue);
  };

  const chooseLabel = (suggestion: string) => {
    if (blurTimerRef.current !== null) {
      window.clearTimeout(blurTimerRef.current);
      blurTimerRef.current = null;
    }
    commitValue(addLabel(valueRef.current, suggestion));
    setMenuOpen(true);
    inputRef.current?.focus();
  };

  const commitDraft = (rawDraft = draftRef.current) => {
    const parts = splitLabels(rawDraft);
    if (!parts.length) return;
    let next = valueRef.current;
    for (const part of parts) next = addLabel(next, part);
    commitValue(next);
  };

  const removeCommittedLabel = (label: string) => {
    commitValue(removeLabel(valueRef.current, label), draftRef.current);
    inputRef.current?.focus();
  };

  const handleForget = (label: string) => {
    if (blurTimerRef.current !== null) {
      window.clearTimeout(blurTimerRef.current);
      blurTimerRef.current = null;
    }
    setActiveSuggestion((i) => (i < 0 ? -1 : Math.min(i, suggestions.length - 2)));
    forgetLabel(label);
  };

  const listboxId = `${id}-history`;

  return (
    <div className="relative min-w-0">
      <div
        className="relative flex min-h-8.5 w-full cursor-text flex-wrap items-center gap-1 rounded-lg border border-input bg-background px-1.5 py-1 not-dark:bg-clip-padding text-base shadow-xs/5 ring-ring/24 transition-shadow has-focus-visible:border-ring has-focus-visible:ring-[3px] has-focus-visible:ring-inset sm:min-h-7.5 sm:text-sm dark:bg-input/32"
        onClick={() => {
          if (disabled) return;
          inputRef.current?.focus();
          setMenuOpen(true);
          setActiveSuggestion(-1);
        }}
      >
        {currentLabels.map((label) => {
          const color = labelColor(labelColors, label);
          return (
            <Badge key={label} variant="outline" size="lg" className="max-w-full gap-0.5 pe-0.5">
              {color ? <span aria-hidden className={`me-1 size-2 shrink-0 rounded-full ${labelDotClass(color)}`} /> : null}
              <span className="truncate">{label}</span>
              <button
                type="button"
                disabled={disabled}
                className="inline-flex size-5 shrink-0 cursor-pointer items-center justify-center rounded-full text-muted-foreground hover:bg-accent hover:text-foreground"
                aria-label={`Remove ${label} from this item`}
                title="Remove from this item"
                onClick={(e) => {
                  e.stopPropagation();
                  removeCommittedLabel(label);
                }}
              >
                <XIcon className="size-3" />
              </button>
            </Badge>
          );
        })}
        <input
          id={id}
          ref={inputRef}
          disabled={disabled}
          className="h-6 min-w-18 flex-[1_1_4.5rem] bg-transparent px-1 outline-none placeholder:text-placeholder"
          type="text"
          value={draft}
          placeholder={currentLabels.length ? "Add another" : placeholder}
          autoComplete="off"
          role="combobox"
          aria-label={ariaLabel}
          aria-expanded={menuOpen && suggestions.length > 0}
          aria-controls={listboxId}
          aria-autocomplete="list"
          onChange={(e) => {
            const raw = e.target.value;
            if (raw.includes(",")) {
              const segments = raw.split(",");
              const trailing = segments.pop() ?? "";
              let next = valueRef.current;
              for (const seg of segments) {
                const trimmed = seg.trim();
                if (trimmed) next = addLabel(next, trimmed);
              }
              commitValue(next, trailing);
            } else {
              updateDraft(raw);
            }
            setMenuOpen(true);
            setActiveSuggestion(-1);
          }}
          onFocus={() => {
            if (blurTimerRef.current !== null) {
              window.clearTimeout(blurTimerRef.current);
              blurTimerRef.current = null;
            }
            setMenuOpen(true);
            setActiveSuggestion(-1);
          }}
          onClick={(e) => {
            e.stopPropagation();
            setMenuOpen(true);
            setActiveSuggestion(-1);
          }}
          onBlur={() => {
            blurTimerRef.current = window.setTimeout(() => {
              blurTimerRef.current = null;
              setMenuOpen(false);
              setActiveSuggestion(-1);
              commitDraft();
            }, 120);
          }}
          onKeyDown={(e) => {
            if (e.key === "Backspace" && !draft && currentLabels.length) {
              e.preventDefault();
              removeCommittedLabel(currentLabels[currentLabels.length - 1]);
              return;
            }
            const highlighted = menuOpen && activeSuggestion >= 0 && activeSuggestion < suggestions.length
              ? suggestions[activeSuggestion]
              : null;
            if (e.key === "," || e.key === "Enter") {
              if (e.key === "Enter" && highlighted) {
                e.preventDefault();
                chooseLabel(highlighted);
                return;
              }
              if (draft.trim()) {
                e.preventDefault();
                commitDraft();
                setMenuOpen(true);
                return;
              }
              if (e.key === "Enter") {
                setMenuOpen(false);
                onEmptyEnter?.(e);
              }
              return;
            }
            if (e.key === "Escape" && menuOpen) {
              e.preventDefault();
              e.stopPropagation();
              setMenuOpen(false);
              setActiveSuggestion(-1);
              return;
            }
            if (!suggestions.length) return;
            if (e.key === "ArrowDown") {
              e.preventDefault();
              if (!menuOpen) {
                setMenuOpen(true);
                setActiveSuggestion(0);
              } else {
                setActiveSuggestion((i) => (i + 1) % suggestions.length);
              }
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              if (!menuOpen) {
                setMenuOpen(true);
                setActiveSuggestion(suggestions.length - 1);
              } else {
                setActiveSuggestion((i) => (i <= 0 ? suggestions.length - 1 : i - 1));
              }
            }
          }}
        />
      </div>
      {menuOpen && suggestions.length > 0 && (
        <div
          className={cn(
            "mt-1.5 flex flex-col gap-0.5 overflow-y-auto rounded-lg border bg-popover p-1",
            floating
              ? "absolute inset-x-0 top-full z-20 max-h-48 shadow-md"
              : "max-h-42 shadow-xs/5",
          )}
          id={listboxId}
          role="listbox"
          tabIndex={-1}
          onMouseLeave={() => setActiveSuggestion(-1)}
        >
          {suggestions.map((label, i) => {
            const color = labelColor(labelColors, label);
            return (
              <div
                key={label}
                className={cn("group/label flex items-center rounded-sm", i === activeSuggestion && "bg-accent")}
                onMouseEnter={() => setActiveSuggestion(i)}
              >
                <button
                  type="button"
                  role="option"
                  tabIndex={-1}
                  aria-selected={i === activeSuggestion}
                  className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 truncate px-2 py-1 text-left text-sm"
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => chooseLabel(label)}
                >
                  {color ? <span aria-hidden className={`size-2 shrink-0 rounded-full ${labelDotClass(color)}`} /> : null}
                  <span className="truncate">{label}</span>
                </button>
                <Button
                  variant="ghost-muted"
                  size="sm"
                  tabIndex={-1}
                  className="me-0.5 shrink-0"
                  aria-label={`Delete "${label}" from saved labels`}
                  title="Delete saved suggestion; labels on items are kept"
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => handleForget(label)}
                >
                  Delete
                </Button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
