import type { DraftScheduleCadence, RelistScheduleCadence } from "../api/automations";
import { WEEKDAY_LABELS } from "./automationsFormat";

export function formatTimeOfDay(hhmm: string): string {
  const [rawHour, rawMinute] = hhmm.split(":");
  const hour = Number(rawHour);
  const minute = Number(rawMinute);
  if (!Number.isInteger(hour) || !Number.isInteger(minute) || hour < 0 || hour > 23 || minute < 0 || minute > 59) {
    return hhmm;
  }
  const period = hour >= 12 ? "PM" : "AM";
  const twelveHour = hour % 12 || 12;
  return `${twelveHour}:${String(minute).padStart(2, "0")} ${period}`;
}

export function formatCadenceWeekdays(weekdays: number[]): string {
  const unique = [...new Set(weekdays.filter((d) => Number.isInteger(d) && d >= 0 && d <= 6))].sort((a, b) => a - b);
  if (unique.length === 7) return "Every day";
  if (unique.length === 5 && unique.every((d, idx) => d === idx)) return "Mon–Fri";
  if (unique.length === 2 && unique[0] === 5 && unique[1] === 6) return "Sat–Sun";
  return unique.map((day) => WEEKDAY_LABELS[day] ?? String(day)).join(", ");
}

export function formatCadenceSummary(cadence: DraftScheduleCadence): string {
  const windowLabel = cadence.window_start === cadence.window_end
    ? formatTimeOfDay(cadence.window_start)
    : `${formatTimeOfDay(cadence.window_start)}–${formatTimeOfDay(cadence.window_end)}`;
  const startLabel = cadence.start_next_day ? "Starts next day" : "Includes today";
  return `${cadence.daily_limit}/day · ${windowLabel} · ${formatCadenceWeekdays(cadence.weekdays)} · ${startLabel}`;
}

export function formatRelistCadenceSummary(cadence: RelistScheduleCadence): string {
  const windowLabel = cadence.window_start === cadence.window_end
    ? formatTimeOfDay(cadence.window_start)
    : `${formatTimeOfDay(cadence.window_start)}–${formatTimeOfDay(cadence.window_end)}`;
  if (!cadence.enabled) {
    return `Off · ${windowLabel} · ${formatCadenceWeekdays(cadence.weekdays)}`;
  }
  const startLabel = cadence.start_next_day ? "Starts next day" : "Includes today";
  return `${windowLabel} · ${formatCadenceWeekdays(cadence.weekdays)} · ${startLabel}`;
}

export function formatSlotWhen(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}
