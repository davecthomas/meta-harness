// How the console writes numbers, money, dates and times: one function for each kind of value, beside the services'
// src/meta_harness/display.py, so a value reads the same on a page as in a message the services wrote.
//
// The locale is the Advanced setting `locale`, which GET /v1/display serves and DisplayLocale hands here (setLocale);
// until it lands, en-US. Dates and times are in the viewer's own time zone. The currency is always US dollars: de-DE
// writes "1.234,50 $". Muxxy's own words, such as "Today" or "5 minutes ago", stay English.

export const DEFAULT_LOCALE = "en-US";

let locale = DEFAULT_LOCALE;
// Each format made once for the locale: making one costs far more than using it.
const formats = new Map<string, Intl.NumberFormat | Intl.DateTimeFormat>();

// Sets the locale every value is written in, and answers the one in force: a tag Intl cannot read leaves en-US.
export function setLocale(tag: string | null | undefined): string {
  let next = DEFAULT_LOCALE;
  try {
    next = (tag && Intl.getCanonicalLocales(tag)[0]) || DEFAULT_LOCALE;
  } catch {
    next = DEFAULT_LOCALE;
  }
  if (next !== locale) {
    locale = next;
    formats.clear();
  }
  return locale;
}

export function currentLocale(): string {
  return locale;
}

function numberFormat(key: string, options: Intl.NumberFormatOptions): Intl.NumberFormat {
  const id = `number:${key}`;
  let found = formats.get(id) as Intl.NumberFormat | undefined;
  if (!found) {
    found = new Intl.NumberFormat(locale, options);
    formats.set(id, found);
  }
  return found;
}

function dateFormat(key: string, options: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const id = `date:${key}`;
  let found = formats.get(id) as Intl.DateTimeFormat | undefined;
  if (!found) {
    found = new Intl.DateTimeFormat(locale, options);
    formats.set(id, found);
  }
  return found;
}

export type Amount = string | number | null | undefined;

// A value as a format reads it: digits written as text stay text, which Intl rounds as written ("1.005" is $1.01),
// and anything else is a number. Nothing, or what is not a number, is 0.
function amount(value: Amount): number | string {
  if (typeof value === "string" && /^-?\d+(?:\.\d+)?$/.test(value.trim())) return value.trim();
  const n = Number(value ?? 0);
  return Number.isFinite(n) ? n : 0;
}

// Intl reads a string of digits as an exact decimal. TypeScript's ES2022 types name only numbers.
function written(format: Intl.NumberFormat, value: number | string): string {
  return format.format(value as number);
}

// An amount spent, a budget or a limit, in dollars and cents with its sign, rounded half up: "$1,234.56", "-$5.00";
// de-DE "1.234,56 $". places: the decimal places, 2 unless an amount needs other.
export function money(value: Amount, places = 2): string {
  return written(numberFormat(`money:${places}`, { style: "currency", currency: "USD", minimumFractionDigits: places, maximumFractionDigits: places }), amount(value));
}

// One model call's cost, to the ten-thousandth of a dollar that spend is added up to: "$0.0123".
export function moneySmall(value: Amount): string {
  return money(value, 4);
}

// An amount rounded half up to the dollar, such as a month's cost: "$1,235".
export function moneyWhole(value: Amount): string {
  return money(value, 0);
}

// A count or a measure, grouped, rounded half up: "1,234", "0.5"; de-DE "1.234". places: exactly this many decimal
// places; with none, up to two.
export function number(value: Amount, places?: number): string {
  const options = places === undefined ? { maximumFractionDigits: 2 } : { minimumFractionDigits: places, maximumFractionDigits: places };
  return written(numberFormat(`number:${places ?? ""}`, options), amount(value));
}

// A number of percent, rounded half up to a whole one: 42 reads "42%"; de-DE "42 %".
export function percent(value: Amount): string {
  return numberFormat("percent", { style: "percent", maximumFractionDigits: 0 }).format(Number(amount(value)) / 100);
}

export type Moment = string | number | Date;

// A value as a Date. A day alone ("2026-12-18") is that day wherever the viewer is, not midnight in London.
function toDate(value: Moment): Date {
  if (value instanceof Date) return value;
  if (typeof value === "string") {
    const day = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value.trim());
    if (day) return new Date(Number(day[1]), Number(day[2]) - 1, Number(day[3]));
  }
  return new Date(value);
}

// A time with an ordinary space before AM or PM. Some browsers write a narrow one there, which a search for
// "3:04 PM" misses; the services write an ordinary one too.
function plainSpaces(text: string): string {
  return text.replace(/\u202f/g, " ");
}

// A day: "Dec 18, 2026"; de-DE "18.12.2026".
export function date(value: Moment): string {
  return dateFormat("date", { dateStyle: "medium" }).format(toDate(value));
}

// A time of day: "3:04 PM"; de-DE "15:04".
export function time(value: Moment): string {
  return plainSpaces(dateFormat("time", { timeStyle: "short" }).format(toDate(value)));
}

// A day and a time: "Dec 18, 2026, 3:04 PM"; de-DE "18.12.2026, 15:04".
export function dateTime(value: Moment): string {
  return plainSpaces(dateFormat("dateTime", { dateStyle: "medium", timeStyle: "short" }).format(toDate(value)));
}

function sameDay(a: Date, b: Date): boolean {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

// A day as a card or a list names it: "Today", "Yesterday", else the month and the day, "Dec 18" (de-DE "18. Dez."),
// with the year when it is not this year's: "Dec 18, 2025".
export function day(value: Moment, now: Moment = Date.now()): string {
  const shown = toDate(value);
  const today = toDate(now);
  if (sameDay(shown, today)) return "Today";
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (sameDay(shown, yesterday)) return "Yesterday";
  if (shown.getFullYear() !== today.getFullYear()) return date(shown);
  return dateFormat("day", { month: "short", day: "numeric" }).format(shown);
}

const counted = (count: number, unit: string) => `${number(count)} ${unit}${count === 1 ? "" : "s"}`;

// How long ago, in words: "just now" under a minute, then "5 minutes ago", "3 hours ago", "2 days ago". A moment
// after now is just now.
export function ago(value: Moment, now: Moment = Date.now()): string {
  const minutes = Math.round(Math.max(0, toDate(now).getTime() - toDate(value).getTime()) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${counted(minutes, "minute")} ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${counted(hours, "hour")} ago`;
  return `${counted(Math.round(hours / 24), "day")} ago`;
}

// A length of time in its two largest units, from milliseconds, as the difference of two times is: "45 s",
// "2 min 30 s", "3 h 5 min", "2 d 4 h".
export function duration(ms: number): string {
  const two = (big: number, bigUnit: string, small: number, smallUnit: string) =>
    small ? `${number(big)} ${bigUnit} ${number(small)} ${smallUnit}` : `${number(big)} ${bigUnit}`;
  const seconds = Math.max(0, Math.round(ms / 1000));
  if (seconds < 60) return `${number(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return two(minutes, "min", seconds % 60, "s");
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return two(hours, "h", minutes % 60, "min");
  return two(Math.floor(hours / 24), "d", hours % 24, "h");
}

// "$" and an amount, with or without separators: "$1234.5", "$1,234.50", "$31.3457854".
const AMOUNT = /\$(\d{1,3}(?:,\d{3})+(?!\d)|\d+)(\.\d+)?/g;

// Each "$<amount>" in a sentence the services wrote, such as a task's status reason, written as `money` writes it.
// A well-formed amount reads as it was ("$1,234.50"), and one recorded before the services rounded is rounded.
export function moneyText(text: string): string;
export function moneyText(text: string | null | undefined): string | null;
export function moneyText(text: string | null | undefined): string | null {
  if (text == null) return null;
  return text.replace(AMOUNT, (_, whole: string, cents: string | undefined) => money(`${whole.replace(/,/g, "")}${cents ?? ""}`));
}
