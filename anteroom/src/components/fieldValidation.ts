import { MARKETPLACE_PRICE_KEYS } from "./nativeFieldCommit";

/** The parts of an editor field that decide whether a typed number is accepted. */
export interface NumericFieldRule {
  key: string;
  type?: string;
  minValue?: number;
  maxValue?: number;
  step?: number;
}

const PRICE_KEYS = new Set(["price", ...Object.values(MARKETPLACE_PRICE_KEYS)]);

function isPriceField(key: string): boolean {
  return PRICE_KEYS.has(key);
}

function decimalPlaces(value: number): number {
  const text = String(value);
  if (/e/i.test(text)) return 0;
  const dot = text.indexOf(".");
  return dot < 0 ? 0 : text.length - dot - 1;
}

/**
 * The seller-facing error for a typed number, using the limits the form already
 * knows. Empty values are left to the required-field checks, and values that
 * are not numbers are not guessed into one.
 */
export function fieldValueError(field: NumericFieldRule, value: string): string | undefined {
  if (field.type !== "number") return undefined;
  const text = value.trim();
  if (!text) return undefined;
  const number = Number(text);
  if (!Number.isFinite(number)) return "Enter a number.";
  const price = isPriceField(field.key);
  if (price && number <= 0) {
    if (field.minValue != null && field.minValue > 0) return `Use at least ${field.minValue}.`;
    return "Enter a price greater than zero.";
  }
  if (field.minValue != null && number < field.minValue) return `Use at least ${field.minValue}.`;
  if (field.maxValue != null && number > field.maxValue) return `Use at most ${field.maxValue}.`;
  const step = field.step;
  if (step != null && step > 0) {
    const origin = field.minValue ?? 0;
    const decimals = Math.max(decimalPlaces(step), decimalPlaces(origin));
    const scale = 10 ** decimals;
    const scaled = number * scale;
    const units = Math.round(scaled);
    const stepUnits = Math.round(step * scale);
    // A value finer than the step's own decimals cannot be an increment.
    if (stepUnits > 0 && Math.abs(scaled - units) <= 1e-3) {
      const originUnits = Math.round(origin * scale);
      if ((units - originUnits) % stepUnits !== 0) return `Use increments of ${step}.`;
    } else if (stepUnits > 0) {
      return `Use increments of ${step}.`;
    }
  }
  return undefined;
}
