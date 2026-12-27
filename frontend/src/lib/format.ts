const MONEY = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
const DATE_TIME = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

const TIME = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});
const DATE = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "long",
  year: "numeric",
});
const NUMBER = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 1 });
const PRECISE_NUMBER = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 2 });

/**
 * Writes an amount, for example "₹349.00". The backend stores a number without a currency. The
 * demonstration takes place in Delhi, so we show rupees.
 */
export function formatMoney(amount: number): string {
  return MONEY.format(amount);
}

/** Writes a date of the backend in the time zone of the reader: "26 Dec, 20:15:03". */
export function formatDateTime(isoDate: string): string {
  return DATE_TIME.format(new Date(isoDate));
}

/** Writes only the time of a moment: "20:15:03". For things that happened a short while ago. */
export function formatTime(moment: string | number): string {
  return TIME.format(new Date(moment));
}

/** Writes only the day, with the year: "26 December 2026". For things that are long over. */
export function formatDate(isoDate: string): string {
  return DATE.format(new Date(isoDate));
}

/** Writes a number with at most two decimals: "51,236", "5.98". */
export function formatNumber(value: number): string {
  return PRECISE_NUMBER.format(value);
}

/**
 * Writes a measured duration. Short ones need more precision than `formatDuration` offers: "3.3 ms",
 * "127 ms", "4.8 s", "3 min".
 */
export function formatMilliseconds(milliseconds: number): string {
  if (milliseconds < 10) return `${NUMBER.format(milliseconds)} ms`;
  if (milliseconds < 1000) return `${Math.round(milliseconds)} ms`;
  if (milliseconds < 60_000) return `${NUMBER.format(milliseconds / 1000)} s`;
  return formatDuration(milliseconds);
}

/** Writes a duration in its two largest units: "45 s", "12 min", "1 h 5 min". */
export function formatDuration(milliseconds: number): string {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours} h ${minutes % 60} min`;
  return `${Math.floor(hours / 24)} days`;
}

/** Writes the rest of a countdown, which needs every second: "45 s", "1 min 5 s". */
export function formatCountdown(seconds: number): string {
  if (seconds < 60) return `${seconds} s`;
  return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

/**
 * Shortens an ID to something people can say aloud: "#3FA85F". Two orders can have the same short
 * form, so it is only for reading. Requests always use the full ID.
 */
export function shortId(id: string): string {
  return `#${id.slice(0, 6).toUpperCase()}`;
}
