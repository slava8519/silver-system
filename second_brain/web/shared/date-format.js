import {uiLocale, uiText} from "./i18n.js";

const utcShortDate = new Intl.DateTimeFormat(uiLocale, {day: "numeric", month: "short", year: "numeric", timeZone: "UTC"});
const utcLongDate = new Intl.DateTimeFormat(uiLocale, {day: "numeric", month: "long", year: "numeric", timeZone: "UTC"});
const utcDayMonth = new Intl.DateTimeFormat(uiLocale, {day: "numeric", month: "short", timeZone: "UTC"});
const utcMonthYear = new Intl.DateTimeFormat(uiLocale, {month: "long", year: "numeric", timeZone: "UTC"});
const utcMonthShort = new Intl.DateTimeFormat(uiLocale, {month: "short", timeZone: "UTC"});
const utcNumericDayMonth = new Intl.DateTimeFormat(uiLocale, {day: "2-digit", month: "2-digit", timeZone: "UTC"});
const localDateTime = new Intl.DateTimeFormat(uiLocale, {dateStyle: "long", timeStyle: "short"});
const mediumDateTime = new Intl.DateTimeFormat(uiLocale, {dateStyle: "medium", timeStyle: "short"});
const localIsoDate = new Intl.DateTimeFormat("sv-SE");

const utcFormatters = {
  short: utcShortDate,
  long: utcLongDate,
  dayMonth: utcDayMonth,
  monthYear: utcMonthYear,
  monthName: utcMonthShort,
  numeric: utcNumericDayMonth
};

/**
 * Convert a Date, epoch ms, or YYYY-MM-DD string into a UTC Date.
 * @param {Date | number | string} value
 * @returns {Date}
 */
function toUtcDate(value) {
  if (value instanceof Date) return value;
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return new Date(value + "T00:00:00Z");
  }
  return new Date(value);
}

/**
 * Format a date in UTC using the active UI locale.
 * @param {Date | number | string} value
 * @param {"short" | "long" | "dayMonth" | "monthYear" | "monthName" | "numeric"} [style]
 * @returns {string}
 */
export function formatUtcDate(value, style = "short") {
  const formatter = utcFormatters[style] || utcShortDate;
  return formatter.format(toUtcDate(value));
}

/**
 * Format a YYYY-MM-DD range in UTC using `Intl.DateTimeFormat.formatRange` when available.
 * @param {string} start
 * @param {string} [end]
 * @returns {string}
 */
export function formatUtcDateRange(start, end) {
  if (!start) return "";
  const a = toUtcDate(start);
  const b = toUtcDate(end || start);
  if (utcShortDate.formatRange) return utcShortDate.formatRange(a, b);
  return start === (end || start) ? utcShortDate.format(a) : utcShortDate.format(a) + " — " + utcShortDate.format(b);
}

/**
 * Format a timestamp in the user's local timezone.
 * @param {Date | number | string} value
 * @returns {string}
 */
export function formatLocalDateTime(value) {
  return localDateTime.format(value instanceof Date ? value : new Date(value));
}

/**
 * Format a timestamp with medium date & short time in the user's local timezone.
 * Returns `""` for falsy values and `String(value)` when unparseable.
 * @param {Date | number | string | null | undefined} value
 * @returns {string}
 */
export function formatMediumDateTime(value) {
  if (!value) return "";
  const date = value instanceof Date ? value : new Date(value);
  if (!Number.isFinite(date.valueOf())) return String(value);
  return mediumDateTime.format(date);
}

/**
 * Format a byte count using binary IEC units (`Б`, `КиБ`, `МиБ`).
 * @param {number | null | undefined} bytes
 * @param {{emptyIfMissing?: boolean}} [options]
 * @returns {string}
 */
export function formatBytes(bytes, {emptyIfMissing = false} = {}) {
  if (emptyIfMissing && !Number.isFinite(bytes)) return "";
  const n = Number(bytes || 0);
  if (!Number.isFinite(n)) return "";
  if (n < 1024) return n + " " + uiText("Б");
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " " + uiText("КиБ");
  return (n / (1024 * 1024)).toFixed(2) + " " + uiText("МиБ");
}

/**
 * Return today's date in local YYYY-MM-DD format.
 * @param {Date} [now]
 * @returns {string}
 */
export function todayLocalIso(now = new Date()) {
  return localIsoDate.format(now);
}

/**
 * Create a localized `Intl.NumberFormat` instance.
 * @param {Intl.NumberFormatOptions} [options]
 * @returns {Intl.NumberFormat}
 */
export function createNumberFormatter(options = {}) {
  return new Intl.NumberFormat(uiLocale, options);
}
