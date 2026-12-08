import type { ReactNode } from "react";

import { WEEKDAY_LABELS } from "./automationsFormat";
import { Button } from "./ui/button";
import { Checkbox } from "./ui/checkbox";
import { Input } from "./ui/input";
import { Spinner } from "./ui/spinner";
import { Switch } from "./ui/switch";
import { FormField, Panel } from "./WorkspacePage";

export interface CadenceWindowFormState {
  windowStart: string;
  windowEnd: string;
  weekdays: number[];
  startNextDay: boolean;
}

export function cadenceWindowFromConfig(
  cadence: { window_start?: string; window_end?: string; weekdays?: number[]; start_next_day?: boolean } | undefined,
  defaultStartNextDay: boolean,
): CadenceWindowFormState {
  return {
    windowStart: cadence?.window_start ?? "09:00",
    windowEnd: cadence?.window_end ?? "17:00",
    weekdays: cadence?.weekdays?.length ? [...cadence.weekdays] : [0, 1, 2, 3, 4, 5, 6],
    startNextDay: cadence?.start_next_day ?? defaultStartNextDay,
  };
}

export function validateCadenceWindowForm(form: CadenceWindowFormState, cadenceName: string): string | null {
  if (!form.windowStart || !form.windowEnd || form.windowEnd < form.windowStart) {
    return "Window end time must be at or after the start time.";
  }
  if (!form.weekdays.length) {
    return `Choose at least one active day for the ${cadenceName}.`;
  }
  return null;
}

interface CadencePanelProps {
  title: string;
  summary: ReactNode;
  editing: boolean;
  busy: boolean;
  saving: boolean;
  editDisabled?: boolean;
  headerExtra?: ReactNode;
  leadingFields?: ReactNode;
  footerNote?: ReactNode;
  form: CadenceWindowFormState;
  timezone: string;
  windowStartAriaLabel: string;
  windowEndAriaLabel: string;
  startNextDayDescription: string;
  startNextDayAriaLabel: string;
  onEdit: () => void;
  onCancel: () => void;
  onSave: () => void;
  onChange: (updater: (prev: CadenceWindowFormState) => CadenceWindowFormState) => void;
}

export function CadencePanel({
  title,
  summary,
  editing,
  busy,
  saving,
  editDisabled,
  headerExtra,
  leadingFields,
  footerNote,
  form,
  timezone,
  windowStartAriaLabel,
  windowEndAriaLabel,
  startNextDayDescription,
  startNextDayAriaLabel,
  onEdit,
  onCancel,
  onSave,
  onChange,
}: CadencePanelProps) {
  return (
    <Panel divided={false}>
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
        <div className="min-w-0 flex-1 basis-48 space-y-0.5">
          <p className="text-sm font-medium text-foreground">{title}</p>
          <p className="text-xs text-muted-foreground">{summary}</p>
        </div>
        <div className="flex items-center gap-3">
          {editing ? (
            <Button size="xs" variant="ghost" disabled={busy} onClick={onCancel}>
              Cancel
            </Button>
          ) : (
            <Button size="xs" variant="outline" disabled={busy || editDisabled} onClick={onEdit}>
              Edit cadence
            </Button>
          )}
          {headerExtra}
        </div>
      </div>

      {editing ? (
        <div className="space-y-4 border-t border-border/50 px-4 py-3 text-sm">
          <div className="flex flex-wrap items-end gap-3">
            {leadingFields}
            <FormField label="Window start">
              <Input
                type="time"
                className="w-32 tabular-nums"
                aria-label={windowStartAriaLabel}
                value={form.windowStart}
                disabled={busy}
                onChange={(e) => onChange((prev) => ({ ...prev, windowStart: e.target.value }))}
              />
            </FormField>
            <FormField label="Window end">
              <Input
                type="time"
                className="w-32 tabular-nums"
                aria-label={windowEndAriaLabel}
                value={form.windowEnd}
                disabled={busy}
                onChange={(e) => onChange((prev) => ({ ...prev, windowEnd: e.target.value }))}
              />
            </FormField>
          </div>

          <fieldset className="flex flex-col gap-1.5">
            <legend className="mb-1 text-xs font-medium text-muted-foreground">Active days</legend>
            <div className="flex flex-wrap gap-x-4 gap-y-2">
              {WEEKDAY_LABELS.map((label, dayIndex) => (
                <label key={label} className="inline-flex cursor-pointer items-center gap-1.5 text-sm text-foreground">
                  <Checkbox
                    checked={form.weekdays.includes(dayIndex)}
                    disabled={busy}
                    onCheckedChange={(checked) =>
                      onChange((prev) => ({
                        ...prev,
                        weekdays: checked === true
                          ? [...new Set([...prev.weekdays, dayIndex])].sort((a, b) => a - b)
                          : prev.weekdays.filter((d) => d !== dayIndex),
                      }))
                    }
                  />
                  {label}
                </label>
              ))}
            </div>
          </fieldset>

          <label className="flex items-center justify-between gap-3">
            <span className="min-w-0">
              <span className="block text-sm font-medium text-foreground">Start on next active day</span>
              <span className="block text-xs text-muted-foreground">{startNextDayDescription}</span>
            </span>
            <Switch
              size="sm"
              checked={form.startNextDay}
              disabled={busy}
              aria-label={startNextDayAriaLabel}
              onCheckedChange={(checked) => onChange((prev) => ({ ...prev, startNextDay: checked }))}
            />
          </label>

          {footerNote}

          <div className="flex flex-wrap items-center gap-2">
            <Button size="xs" disabled={busy} onClick={onSave}>
              {saving ? <Spinner size="sm" /> : null}
              Save cadence
            </Button>
            <span className="text-xs text-muted-foreground">Timezone: {timezone}</span>
          </div>
        </div>
      ) : null}
    </Panel>
  );
}
