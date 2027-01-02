// How the console writes numbers, money, dates and times: one function for each kind of value, beside the services'
// src/meta_harness/display.py, so a value reads the same on a page as in a message the services wrote.
//
// The locale is the Advanced setting `locale`, which GET /v1/display serves and DisplayLocale hands here (setLocale);
// until it lands, en-US. Dates and times are in the viewer's own time zone. The currency is always US dollars: de-DE
// writes "1.234,50 $". Muxxy's own words, such as "Today" or "5 minutes ago", stay English.
//
// No other file writes a number, an amount, a percent, a date, a time or a duration: display.copies.test.ts fails one
// that does. A new way to write one goes here, with its test in display.test.ts.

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

// A budget as the person typed or picked it, where cents would be noise: "$4" for a whole amount, else "$4.50".
export function moneyShort(value: Amount): string {
  const cents = Math.round(Number(amount(value)) * 100) / 100;
  return Number.isInteger(cents) ? money(cents, 0) : money(cents);
}

// A price as an admin set it, with the decimal places they gave, up to four: a machine's price per hour can need
// them. "$0.7231", "$1,250.5", "$30".
export function moneyAsSet(value: Amount, minimumPlaces = 0): string {
  const places = String(amount(value)).split(".")[1]?.length ?? 0;
  return money(value, Math.min(Math.max(places, minimumPlaces), 4));
}

// A label on a chart's dollar axis whose top label is `top`: whole dollars once the axis reaches $10, else dollars
// and cents.
export function moneyTick(value: number, top: number): string {
  return top >= 10 ? moneyWhole(value) : money(value);
}

// A count or a measure, grouped, rounded half up: "1,234", "0.5"; de-DE "1.234". places: exactly this many decimal
// places; with none, up to two.
export function number(value: Amount, places?: number): string {
  const options = places === undefined ? { maximumFractionDigits: 2 } : { minimumFractionDigits: places, maximumFractionDigits: places };
  return written(numberFormat(`number:${places ?? ""}`, options), amount(value));
}

// A count kept short, to two figures past the first thousand, such as a number of tokens: "900", "1.2K", "74K",
// "8.1M"; de-DE "8,1 Mio.".
export function numberShort(value: Amount): string {
  return written(numberFormat("short", { notation: "compact" }), amount(value));
}

// Memory, from bytes, to a tenth of a GB of 1024 MB, as a run's limits are set: "2.9 GB", "8 GB"; de-DE "2,9 GB".
export function gigabytes(bytes: number): string {
  const size = Math.round((bytes / 1024 ** 3) * 10) / 10;
  return `${number(size, Number.isInteger(size) ? 0 : 1)} GB`;
}

// Dollar-hours, to two or three figures: they span from under 1 to several hundred. "1.23", "12.3", "1,235".
export function dollarHours(value: number): string {
  return number(value, value >= 100 ? 0 : value >= 10 ? 1 : 2);
}

// A number of percent, rounded half up to a whole one: 42 reads "42%"; de-DE "42 %".
export function percent(value: Amount): string {
  return numberFormat("percent", { style: "percent", maximumFractionDigits: 0 }).format(Number(amount(value)) / 100);
}

// A share of a whole, from 0 to 1, as a percent: 0.42 reads "42%".
export function share(fraction: number): string {
  return percent(fraction * 100);
}

// A change in percent, with its sign and up to one decimal place, so a small change still shows: "+117.8%", "-3%",
// "+0.4%", "0%".
export function percentChange(value: Amount): string {
  return numberFormat("percentChange", { style: "percent", maximumFractionDigits: 1, signDisplay: "exceptZero" }).format(Number(amount(value)) / 100);
}

// What a number input needs to read and write a number in the locale, for Mantine's NumberInput: its decimal and
// thousands separators, and the text before and after the digits.
export interface NumberInputProps {
  decimalSeparator: string;
  thousandSeparator: string;
  prefix?: string;
  suffix?: string;
}

// The separators of a format, the text it writes before and after the digits of `value`, and then `words`.
function inputOf(format: Intl.NumberFormat, value: number, words: string): NumberInputProps {
  const parts = format.formatToParts(value);
  const digit = (type: string) => type === "integer" || type === "fraction" || type === "decimal" || type === "group";
  const first = parts.findIndex((p) => digit(p.type));
  let last = parts.length - 1;
  while (last >= 0 && !digit(parts[last].type)) last -= 1;
  const text = (from: number, to: number) => parts.slice(from, to).map((p) => p.value).join("");
  const before = text(0, first);
  const after = text(last + 1, parts.length) + words;
  return {
    decimalSeparator: parts.find((p) => p.type === "decimal")?.value ?? ".",
    thousandSeparator: parts.find((p) => p.type === "group")?.value ?? ",",
    ...(before ? { prefix: before } : {}),
    ...(after ? { suffix: after } : {}),
  };
}

// A number input in the locale: en-US "1,234.5", de-DE "1.234,5". words: what the field says after the number, such
// as " turns".
export function numberInput(words = ""): NumberInputProps {
  return inputOf(numberFormat("input", { minimumFractionDigits: 1, useGrouping: true }), 1234.5, words);
}

// A dollar input in the locale, with the dollar sign where `money` writes it: en-US "$1,234.50", de-DE "1.234,50 $".
export function dollarInput(words = ""): NumberInputProps {
  return inputOf(numberFormat("money:2", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 }), 1234.5, words);
}

// A percent input in the locale, with the percent sign where `percent` writes it: en-US "42%", de-DE "42 %".
export function percentInput(words = ""): NumberInputProps {
  const { prefix, suffix } = inputOf(numberFormat("percent", { style: "percent", maximumFractionDigits: 0 }), 0.42, words);
  return { ...numberInput(), ...(prefix ? { prefix } : {}), ...(suffix ? { suffix } : {}) };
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

// A moment written in a date format, with an ordinary space before AM or PM: some browsers write a narrow one there,
// which a search for "3:04 PM" misses, and the services write an ordinary one too. A moment that cannot be read is
// written as nothing, where a format would throw and take the page down with it.
function dated(key: string, options: Intl.DateTimeFormatOptions, value: Moment): string {
  const at = toDate(value);
  return Number.isNaN(at.getTime()) ? "" : dateFormat(key, options).format(at).replace(/\u202f/g, " ");
}

// A day: "Dec 18, 2026"; de-DE "18.12.2026".
export function date(value: Moment): string {
  return dated("date", { dateStyle: "medium" }, value);
}

// The days a chart or a total covers, first to last: "Dec 15, 2026 to Dec 21, 2026"; de-DE "15.12.2026 to 21.12.2026".
export function dateRange(from: Moment, to: Moment): string {
  return `${date(from)} to ${date(to)}`;
}

// The days a page covers, in words for a title: "Over the Past 90 Days" for a count of days, "From Dec 1, 2026 to
// Dec 20, 2026" for a custom range (days null), and "on Dec 20, 2026" when that is one day.
export function daysInWords(days: number | null, from: Moment, to: Moment): string {
  if (days !== null) return `Over the Past ${days} Days`;
  return date(from) === date(to) ? `on ${date(from)}` : `From ${dateRange(from, to)}`;
}

// A time of day: "3:04 PM"; de-DE "15:04".
export function time(value: Moment): string {
  return dated("time", { timeStyle: "short" }, value);
}

// A time of day to the second, as a run's log stamps each line: "3:04:05 PM"; de-DE "15:04:05".
export function timeWithSeconds(value: Moment): string {
  return dated("timeWithSeconds", { timeStyle: "medium" }, value);
}

// A day and a time: "Dec 18, 2026, 3:04 PM"; de-DE "18.12.2026, 15:04".
export function dateTime(value: Moment): string {
  return dated("dateTime", { dateStyle: "medium", timeStyle: "short" }, value);
}

// A day and a time with the viewer's time zone, as a page dates what happened: "Dec 18, 2026, 3:04 PM CST".
export function dateTimeWithZone(value: Moment): string {
  return dated("dateTimeWithZone", { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short" }, value);
}

// A time of day with the viewer's time zone: "3:04 PM CST".
export function timeWithZone(value: Moment): string {
  return dated("timeWithZone", { hour: "numeric", minute: "2-digit", timeZoneName: "short" }, value);
}

// A day and its weekday, in full: "Friday, December 18, 2026"; de-DE "Freitag, 18. Dezember 2026".
export function longDate(value: Moment): string {
  return dated("longDate", { dateStyle: "full" }, value);
}

// The month and the day, with no year, as a chart's axis or a short line names a day: "Dec 18"; de-DE "18. Dez.".
export function monthDay(value: Moment): string {
  return dated("monthDay", { month: "short", day: "numeric" }, value);
}

// A month and its year: "Dec 2026"; de-DE "Dez. 2026".
export function month(value: Moment): string {
  return dated("month", { month: "short", year: "numeric" }, value);
}

// An hour of the day, as a chart's axis names it: "3 PM"; de-DE "15 Uhr".
export function hour(value: Moment): string {
  return dated("hour", { hour: "numeric" }, value);
}

// A day and an hour, as a chart names an hour's bucket: "Dec 18, 3 PM"; de-DE "18. Dez., 15 Uhr".
export function dayHour(value: Moment): string {
  return dated("dayHour", { month: "short", day: "numeric", hour: "numeric" }, value);
}

// The time zone the console writes dates and times in: the viewer's own, such as "America/Chicago". A read sends it
// so the service dates each day as the viewer's clock does.
export function viewerZone(): string {
  return dateFormat("zone", {}).resolvedOptions().timeZone;
}

function sameDay(a: Date, b: Date): boolean {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

// A day as a card or a list names it: "Today", "Yesterday", else the month and the day, "Dec 18" (de-DE "18. Dez."),
// with the year when it is not this year's: "Dec 18, 2025".
export function day(value: Moment, now: Moment = Date.now()): string {
  const shown = toDate(value);
  const today = toDate(now);
  if (Number.isNaN(shown.getTime())) return "";
  if (sameDay(shown, today)) return "Today";
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (sameDay(shown, yesterday)) return "Yesterday";
  if (shown.getFullYear() !== today.getFullYear()) return date(shown);
  return monthDay(shown);
}

// A moment short enough for one line: the time of day when it is today, else the day as `day` names it past
// yesterday: "3:04 PM", "Dec 18", "Dec 18, 2025".
export function timeOrDay(value: Moment, now: Moment = Date.now()): string {
  const shown = toDate(value);
  const today = toDate(now);
  if (sameDay(shown, today)) return time(shown);
  return shown.getFullYear() !== today.getFullYear() ? date(shown) : monthDay(shown);
}

// A count with what it counts: "1 day", "28 days"; units: a plural that is not the word with an s, "3 sandboxes".
export const counted = (count: number, unit: string, units = `${unit}s`) => `${number(count)} ${count === 1 ? unit : units}`;

// How long ago, in words: "just now" under a minute, then "5 minutes ago", "3 hours ago", "2 days ago". A moment
// after now is just now.
export function ago(value: Moment, now: Moment = Date.now()): string {
  const minutes = Math.round(Math.max(0, toDate(now).getTime() - toDate(value).getTime()) / 60_000);
  if (Number.isNaN(minutes)) return "";
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${counted(minutes, "minute")} ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${counted(hours, "hour")} ago`;
  return `${counted(Math.round(hours / 24), "day")} ago`;
}

// A length of time's two largest units, from milliseconds: each unit's count, largest first, with the next one's when
// it is not nothing.
function largest(ms: number): [number, number, number] {
  const seconds = Math.max(0, Math.round(ms / 1000));
  if (seconds < 60) return [seconds, 0, 0];
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return [minutes, seconds % 60, 1];
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return [hours, minutes % 60, 2];
  return [Math.floor(hours / 24), hours % 24, 3];
}

const SHORT_UNITS = ["s", "min", "h", "d"];
const UNITS = ["second", "minute", "hour", "day"];

// A length of time in its two largest units, from milliseconds, as the difference of two times is: "45 s",
// "2 min 30 s", "3 h 5 min", "2 d 4 h".
export function duration(ms: number): string {
  const [big, small, unit] = largest(ms);
  const first = `${number(big)} ${SHORT_UNITS[unit]}`;
  return small ? `${first} ${number(small)} ${SHORT_UNITS[unit - 1]}` : first;
}

// A length of time in words, for a sentence: "45 seconds" under a minute, then to the minute in its two largest
// units, "5 minutes", "2 hours 5 minutes", "2 days 4 hours", so a sentence that counts on the page changes once a
// minute.
export function durationWords(ms: number): string {
  if (ms < 59_500) return counted(Math.max(0, Math.round(ms / 1000)), UNITS[0]);
  const [big, small, unit] = largest(Math.round(ms / 60_000) * 60_000);
  const first = counted(big, UNITS[unit]);
  return small ? `${first} ${counted(small, UNITS[unit - 1])}` : first;
}

// How often something comes round, in words, for a sentence: "every hour", "every 15 minutes", "every 2 hours".
export function everyWords(ms: number): string {
  return `every ${durationWords(ms).replace(/^1 (\w+)$/, "$1")}`;
}

// How long one call took, which can be milliseconds: "<1 s" under a second, else as `duration` writes it.
export function callDuration(ms: number): string {
  return ms < 1000 ? `<${number(1)} s` : duration(ms);
}

// How long a quick thing took, to the tenth of a second while under ten seconds: "0.3 s", "4.2 s"; de-DE "0,3 s". The
// least it says is a tenth, and past ten seconds it reads as `duration` writes it.
export function quickDuration(ms: number): string {
  return ms < 9_950 ? `${number(Math.max(ms, 100) / 1000, 1)} ${SHORT_UNITS[0]}` : duration(ms);
}

// A length of time that counts up on the page, down to the second, each unit after the first in two digits so the
// line keeps its width as it ticks: "1 h 42 min 08 s", "1 min 05 s", "0 min 07 s".
export function stopwatch(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const two = (n: number) => written(numberFormat("two", { minimumIntegerDigits: 2, useGrouping: false }), n);
  const seconds = `${two(total % 60)} s`;
  return h ? `${number(h)} h ${two(m)} min ${seconds}` : `${number(m)} min ${seconds}`;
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

// A model as a person reads it: its name alone, without the engine that calls it or the harness profile it runs on.
// "harness:pi-lean/claude:claude-opus-5-6" and "claude:claude-opus-5-6" both read "claude-opus-5-6". A classifier's
// engine with no model reads as it is.
export function modelName(model: string): string {
  const pair = model.startsWith("harness:") ? model.slice(model.indexOf("/") + 1) : model;
  return pair.slice(pair.indexOf(":") + 1) || pair;
}

// Several models as a person reads them, in their order: each name once, since two harness profiles can run one model.
export function modelNames(models: readonly string[]): string {
  return [...new Set(models.map((model) => modelName(String(model))))].join(", ");
}

// The models tried after the first one, as they follow its name: ", then gpt-6.2-sol, gemini-4-neon". "" with none.
export function thenModels(rest: readonly string[]): string {
  return rest.length ? `, then ${modelNames(rest)}` : "";
}

// A sentence a service recorded, such as the reason of a status change, with each model in it named alone: "review
// round 1 by harness:pi-review/claude:claude-opus-5-6 came back clean" reads "review round 1 by claude-opus-5-6 came
// back clean". A record names a model by its pair, and a page that shows the record's words names it as a person does.
export function modelsNamed(text: string): string {
  return text.replace(/\bharness:[\w.-]+\/[\w.-]+:[\w.:-]+/g, (pair) => modelName(pair));
}

// What a model's price is written from, as the gateway's catalog lists the model (features/config/api.ts,
// CatalogModel): the kinds of work it does and its prices for 1 million tokens.
export interface PricedModel {
  kinds: readonly string[];
  input_per_1m: string | null;
  output_per_1m: string | null;
}

// One of a model's two prices as the catalog gives it, or null when it lists none. An embedding model has no output
// price.
export function modelRate(model: PricedModel | undefined, key: "input_per_1m" | "output_per_1m"): string | null {
  if (!model || (key === "output_per_1m" && model.kinds.includes("embedding"))) return null;
  return model[key] ?? null;
}

// A model's price for 1 million tokens, in and out: "$2.00 in, $10.00 out". An embedding model has the one price.
// withUnit: the price says what it is for, as a list that mixes text and voice models needs.
export function modelPrice(model: PricedModel, withUnit = false): string {
  const input = modelRate(model, "input_per_1m");
  const output = modelRate(model, "output_per_1m");
  if (input === null && output === null) return "No price listed";
  const incoming = input === null ? "Input price unknown" : `${moneyAsSet(input, 2)} in`;
  const outgoing = output === null ? "output price unknown" : `${moneyAsSet(output, 2)} out`;
  const rates = model.kinds.includes("embedding") ? incoming : `${incoming}, ${outgoing}`;
  if (!withUnit) return rates;
  return `${rates} / ${model.kinds.includes("speech") ? "1M audio tokens" : "1M tokens"}`;
}

// Machine forms: what the console sends to the API, stores, or has the browser draw. People never read them, so they
// never take the locale. They live here so that no other file needs a call that writes a number.

// A number with exactly this many decimal places, a dot and no grouping: "12.50". A budget sent to the API, or a point
// of an SVG path.
export function decimal(value: number, places: number): string {
  return value.toFixed(places);
}

// A number of percent as a CSS length: "42.5%".
export function cssPercent(value: number): string {
  return `${value}%`;
}
