import { afterEach, expect, test, vi } from "vitest";
import {
  ago,
  callDuration,
  counted,
  cssPercent,
  currentLocale,
  date,
  dateRange,
  dateTime,
  dateTimeWithZone,
  day,
  dayHour,
  decimal,
  dollarHours,
  dollarInput,
  duration,
  durationWords,
  everyWords,
  gigabytes,
  hour,
  longDate,
  modelName,
  modelsNamed,
  modelNames,
  modelPrice,
  modelRate,
  money,
  moneyAsSet,
  moneyShort,
  moneySmall,
  moneyText,
  moneyTick,
  moneyWhole,
  month,
  monthDay,
  number,
  numberInput,
  numberShort,
  percent,
  percentChange,
  percentInput,
  quickDuration,
  setLocale,
  share,
  stopwatch,
  time,
  timeOrDay,
  timeWithZone,
  viewerZone,
} from "./display";

const NBSP = "\u00a0";

afterEach(() => {
  setLocale(null);
});

// 3:04 PM on Dec 18, 2026, in the viewer's own time zone, as every date the console writes is.
const MOMENT = new Date(2026, 11, 18, 15, 4, 5);
const later = (ms: number) => new Date(MOMENT.getTime() + ms);
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

test.each([
  ["en-US", ["$1,234.57", "-$5.00", "$0.0123", "$1,235", "1,234", "0.51", "42%"]],
  ["de-DE", [`1.234,57${NBSP}$`, `-5,00${NBSP}$`, `0,0123${NBSP}$`, `1.235${NBSP}$`, "1.234", "0,51", `42${NBSP}%`]],
])("money and numbers read in the locale %s, and the currency is always US dollars", (locale, shown) => {
  setLocale(locale);
  expect([money("1234.565"), money(-5), moneySmall("0.01234"), moneyWhole("1234.5"), number(1234), number("0.505"), percent(42)]).toEqual(shown);
});

test("amounts round half up as the services round them, and nothing is zero", () => {
  expect(money("1.005")).toBe("$1.01");
  expect(money("31.3457854")).toBe("$31.35");
  expect(money(null)).toBe("$0.00");
  expect(money("lots")).toBe("$0.00");
  expect(moneyWhole("2.5")).toBe("$3");
  expect(percent(12.5)).toBe("13%");
  expect(number(12.34, 1)).toBe("12.3");
  expect(money("0.7231", 4)).toBe("$0.7231");
});

test.each([
  ["en-US", ["Dec 18, 2026", "3:04 PM", "Dec 18, 2026, 3:04 PM"]],
  ["de-DE", ["18.12.2026", "15:04", "18.12.2026, 15:04"]],
])("dates and times read in the locale %s and the viewer's time zone", (locale, shown) => {
  setLocale(locale);
  expect([date(MOMENT), time(MOMENT), dateTime(MOMENT)]).toEqual(shown);
});

test("a moment that cannot be read is written as nothing", () => {
  expect([date("not a date"), dateTimeWithZone(""), time(Number.NaN), day("soon"), ago("never")]).toEqual(["", "", "", "", ""]);
});

test("a day alone is that day wherever the viewer is", () => {
  expect(date("2026-12-18")).toBe("Dec 18, 2026");
  expect(date(MOMENT.toISOString())).toBe("Dec 18, 2026");
});

test.each([
  ["en-US", "Dec 18", "Dec 18, 2026"],
  ["de-DE", "18. Dez.", "18.12.2026"],
])("a day reads Today, Yesterday or its date in %s", (locale, thisYear, anotherYear) => {
  setLocale(locale);
  expect(day(MOMENT, MOMENT)).toBe("Today");
  expect(day(MOMENT, later(DAY))).toBe("Yesterday");
  expect(day(MOMENT, later(3 * DAY))).toBe(thisYear);
  expect(day(MOMENT, later(30 * DAY))).toBe(anotherYear);
});

test.each([
  ["en-US", "1,200 days ago"],
  ["de-DE", "1.200 days ago"],
])("ago says how long ago in words in %s", (locale, longAgo) => {
  setLocale(locale);
  expect(ago(MOMENT, later(20_000))).toBe("just now");
  expect(ago(MOMENT, later(-MINUTE))).toBe("just now");
  expect(ago(MOMENT, later(MINUTE))).toBe("1 minute ago");
  expect(ago(MOMENT, later(5 * MINUTE))).toBe("5 minutes ago");
  expect(ago(MOMENT, later(HOUR))).toBe("1 hour ago");
  expect(ago(MOMENT, later(3 * HOUR))).toBe("3 hours ago");
  expect(ago(MOMENT, later(2 * DAY))).toBe("2 days ago");
  expect(ago(MOMENT, later(1200 * DAY))).toBe(longAgo);
});

test.each([
  ["en-US", "1,500 d"],
  ["de-DE", "1.500 d"],
])("a duration reads in its two largest units in %s", (locale, long) => {
  setLocale(locale);
  expect(duration(45_000)).toBe("45 s");
  expect(duration(400)).toBe("0 s");
  expect(duration(2 * MINUTE + 30_000)).toBe("2 min 30 s");
  expect(duration(2 * MINUTE)).toBe("2 min");
  expect(duration(3 * HOUR + 5 * MINUTE)).toBe("3 h 5 min");
  expect(duration(2 * DAY + 4 * HOUR)).toBe("2 d 4 h");
  expect(duration(1500 * DAY)).toBe(long);
});

test("moneyText writes each amount in a sentence the services wrote, with or without separators", () => {
  expect(moneyText("needs about $1234.5")).toBe("needs about $1,234.50");
  expect(moneyText("has spent $1,234.50 of its budget")).toBe("has spent $1,234.50 of its budget");
  expect(moneyText("spent $31.3457854 of its $30.0000 budget")).toBe("spent $31.35 of its $30.00 budget");
  expect(moneyText("the task has -$0.50 left, $5 a run, and $1,000,000.")).toBe("the task has -$0.50 left, $5.00 a run, and $1,000,000.00.");
  expect(moneyText(null)).toBeNull();
  setLocale("de-DE");
  expect(moneyText("has spent $1,234.50")).toBe(`has spent 1.234,50${NBSP}$`);
});

test("a locale Intl cannot read leaves en-US", () => {
  expect(setLocale("de-DE")).toBe("de-DE");
  expect(setLocale("not a locale!")).toBe("en-US");
  expect(setLocale(undefined)).toBe("en-US");
  expect(currentLocale()).toBe("en-US");
});

test("money reads as dollars and cents, alone and inside a sentence the services wrote", () => {
  expect(money("30.0000")).toBe("$30.00");
  expect(money(0.8271)).toBe("$0.83");
  expect(money(2512.5)).toBe("$2,512.50");
  expect(
    moneyText("run 2 needs about $3.1140076, and goal g-7bd41fcd41c3 has spent $31.3457854 of its $30.0000 budget, which leaves $0.8271 for each of its 2 running tasks"),
  ).toBe("run 2 needs about $3.11, and goal g-7bd41fcd41c3 has spent $31.35 of its $30.00 budget, which leaves $0.83 for each of its 2 running tasks");
});

test("a budget drops the cents of a whole amount, and an admin's price keeps its digits up to four", () => {
  expect(moneyShort("4")).toBe("$4");
  expect(moneyShort("4.5")).toBe("$4.50");
  expect(moneyShort(4.999)).toBe("$5");
  expect(moneyShort("")).toBe("$0");
  expect(moneyShort("1250")).toBe("$1,250");
  expect(moneyAsSet("0.7231")).toBe("$0.7231");
  expect(moneyAsSet("1250.5")).toBe("$1,250.5");
  expect(moneyAsSet("30")).toBe("$30");
  expect(moneyAsSet("0.123456")).toBe("$0.1235");
  expect(moneyAsSet("0.042", 2)).toBe("$0.042");
  expect(moneyAsSet("0", 2)).toBe("$0.00");
});

test("a chart's dollar axis drops the cents once it reaches $10, and dollar-hours keep two or three figures", () => {
  expect(moneyTick(20, 40)).toBe("$20");
  expect(moneyTick(0.5, 2)).toBe("$0.50");
  expect(dollarHours(1234.5)).toBe("1,235");
  expect(dollarHours(123.4)).toBe("123");
  expect(dollarHours(12.34)).toBe("12.3");
  expect(dollarHours(1.234)).toBe("1.23");
});

test.each([
  ["en-US", ["900", "1.2K", "74K", "550K", "8.1M"]],
  ["de-DE", ["900", "1234", "74.498", "550.000", `8,1${NBSP}Mio.`]],
])("a count kept short reads in %s", (locale, shown) => {
  setLocale(locale);
  expect([numberShort(900), numberShort(1234), numberShort(74_498), numberShort(550_000), numberShort(8_123_456)]).toEqual(shown);
});

test("memory reads in GB to a tenth, and a whole number of them with no place", () => {
  const GB = 1024 ** 3;
  expect([gigabytes(8 * GB), gigabytes(2.94 * GB), gigabytes(0.25 * GB), gigabytes(7.98 * GB)]).toEqual(["8 GB", "2.9 GB", "0.3 GB", "8 GB"]);
  setLocale("de-DE");
  expect(gigabytes(2.9 * GB)).toBe("2,9 GB");
});

test("a count reads with what it counts, one or more", () => {
  expect([counted(1, "day"), counted(28, "day"), counted(1, "sandbox", "sandboxes"), counted(2400, "sandbox", "sandboxes")]).toEqual(["1 day", "28 days", "1 sandbox", "2,400 sandboxes"]);
});

test.each([
  ["en-US", ["42%", "13%", "+117.8%", "-3%", "+0.4%", "0%"]],
  ["de-DE", [`42${NBSP}%`, `13${NBSP}%`, `+117,8${NBSP}%`, `-3${NBSP}%`, `+0,4${NBSP}%`, `0${NBSP}%`]],
])("a share and a change read as percents in %s", (locale, shown) => {
  setLocale(locale);
  expect([share(0.42), share(0.125), percentChange(117.8), percentChange(-3), percentChange(0.4), percentChange(0)]).toEqual(shown);
});

test.each([
  ["en-US", { decimalSeparator: ".", thousandSeparator: "," }, { prefix: "$" }, { suffix: "%" }],
  ["de-DE", { decimalSeparator: ",", thousandSeparator: "." }, { suffix: `${NBSP}$` }, { suffix: `${NBSP}%` }],
])("a number, a dollar and a percent input read and write in %s", (locale, separators, dollars, percents) => {
  setLocale(locale);
  expect(numberInput()).toEqual(separators);
  expect(dollarInput()).toEqual({ ...separators, ...dollars });
  expect(percentInput()).toEqual({ ...separators, ...percents });
  expect(percentInput(" similar or more").suffix).toBe(`${percents.suffix} similar or more`);
});

test.each([
  ["en-US", ["Friday, December 18, 2026", "Dec 18", "Dec 2026", "3 PM", "Dec 18, 3 PM"]],
  ["de-DE", ["Freitag, 18. Dezember 2026", "18. Dez.", "Dez. 2026", "15 Uhr", "18. Dez., 15 Uhr"]],
])("a chart's days, months and hours read in %s", (locale, shown) => {
  setLocale(locale);
  expect([longDate(MOMENT), monthDay(MOMENT), month(MOMENT), hour(MOMENT), dayHour(MOMENT)]).toEqual(shown);
});

test.each([
  ["en-US", "Dec 15, 2026 to Jan 2, 2027"],
  ["de-DE", "15.12.2026 to 02.01.2027"],
])("the days a chart covers read as dates in %s, each on its own day", (locale, shown) => {
  setLocale(locale);
  expect(dateRange("2026-12-15", "2027-01-02")).toBe(shown);
});

test("a time can name the viewer's time zone, which a read sends by name", () => {
  expect(timeWithZone(MOMENT)).toMatch(/^3:04 PM \S+$/);
  expect(dateTimeWithZone(MOMENT)).toMatch(/^Dec 18, 2026, 3:04 PM \S+$/);
  expect(viewerZone()).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
});

const proc = (globalThis as unknown as { process: { env: Record<string, string | undefined> } }).process;

// A format holds the time zone in force when it was made, so the test reads a fresh copy of display.ts.
test("a time zone reads EST or EDT in America/New_York", async () => {
  const old = proc.env.TZ;
  proc.env.TZ = "America/New_York";
  try {
    vi.resetModules();
    const fresh = await import("./display");
    expect(fresh.dateTimeWithZone("2026-12-03T20:56:00Z")).toBe("Dec 3, 2026, 3:56 PM EST");
    expect(fresh.timeWithZone("2026-07-03T20:56:00Z")).toBe("4:56 PM EDT");
  } finally {
    if (old === undefined) delete proc.env.TZ;
    else proc.env.TZ = old;
  }
});

test("a moment for one line is its time today, else its day", () => {
  expect(timeOrDay(MOMENT, later(HOUR))).toBe("3:04 PM");
  expect(timeOrDay(MOMENT, later(DAY))).toBe("Dec 18");
  expect(timeOrDay(MOMENT, later(30 * DAY))).toBe("Dec 18, 2026");
});

test("a duration in words, a call's duration and a count that ticks", () => {
  expect(durationWords(45_000)).toBe("45 seconds");
  expect(durationWords(MINUTE)).toBe("1 minute");
  expect(durationWords(MINUTE + 5_000)).toBe("1 minute");
  expect(durationWords(59_400)).toBe("59 seconds");
  expect(durationWords(5 * MINUTE)).toBe("5 minutes");
  expect(durationWords(2 * HOUR + 5 * MINUTE)).toBe("2 hours 5 minutes");
  expect(durationWords(2 * DAY + 4 * HOUR)).toBe("2 days 4 hours");
  expect(everyWords(HOUR)).toBe("every hour");
  expect(everyWords(15 * MINUTE)).toBe("every 15 minutes");
  expect(everyWords(2 * HOUR + 30 * MINUTE)).toBe("every 2 hours 30 minutes");
  expect(callDuration(300)).toBe("<1 s");
  expect(callDuration(2_400)).toBe("2 s");
  expect(quickDuration(310)).toBe("0.3 s");
  expect(quickDuration(12)).toBe("0.1 s");
  expect(quickDuration(4_249)).toBe("4.2 s");
  expect(quickDuration(12_400)).toBe("12 s");
  expect(stopwatch(6128_000)).toBe("1 h 42 min 08 s");
  expect(stopwatch(65_000)).toBe("1 min 05 s");
  expect(stopwatch(2 * HOUR)).toBe("2 h 00 min 00 s");
  expect(stopwatch(-5)).toBe("0 min 00 s");
});

test("a model reads by its name alone, whatever engine calls it and whatever harness profile it runs on", () => {
  expect(modelName("harness:pi-lean/claude:claude-opus-5-6")).toBe("claude-opus-5-6");
  expect(modelName("claude:claude-opus-5-6")).toBe("claude-opus-5-6");
  expect(modelName("openai-responses:gpt-5.6-luna")).toBe("gpt-5.6-luna");
  // A model's own name keeps its colon.
  expect(modelName("harness:pi-lean/ollama:qwen3:30b")).toBe("qwen3:30b");
  expect(modelName("claude-opus-5-6")).toBe("claude-opus-5-6");
  // Several read in their order, each name once: two profiles can run one model.
  expect(modelNames(["harness:pi-lean/claude:claude-opus-5-6", "harness:pi-careful/claude:claude-opus-5-6", "openai-responses:gpt-5.6-luna"])).toBe("claude-opus-5-6, gpt-5.6-luna");
  expect(modelNames([])).toBe("");
  // A recorded sentence keeps its words, and each pair in it reads as the model's name.
  expect(modelsNamed("review round 1 by harness:pi-review/claude:claude-opus-5-6 came back clean at 40077a9")).toBe("review round 1 by claude-opus-5-6 came back clean at 40077a9");
  expect(modelsNamed("harness:pi-lean/claude:claude-sonnet-5-6 failed, then harness:pi-lean/ollama:qwen3:30b.")).toBe("claude-sonnet-5-6 failed, then qwen3:30b.");
  expect(modelsNamed("held for budget")).toBe("held for budget");
});

test("a model's price says what 1 million tokens cost in and out, and an embedding model has the one price", () => {
  const text = { kinds: ["completions"], input_per_1m: "2", output_per_1m: "10" };
  expect(modelPrice(text)).toBe("$2.00 in, $10.00 out");
  expect(modelPrice({ ...text, input_per_1m: "0.042" })).toBe("$0.042 in, $10.00 out");
  expect(modelPrice(text, true)).toBe("$2.00 in, $10.00 out / 1M tokens");
  expect(modelPrice({ ...text, kinds: ["speech"] }, true)).toBe("$2.00 in, $10.00 out / 1M audio tokens");
  expect(modelPrice({ ...text, kinds: ["embedding"] })).toBe("$2.00 in");
  expect(modelPrice({ ...text, output_per_1m: null })).toBe("$2.00 in, output price unknown");
  expect(modelPrice({ ...text, input_per_1m: null })).toBe("Input price unknown, $10.00 out");
  expect(modelPrice({ ...text, input_per_1m: null, output_per_1m: null })).toBe("No price listed");
  expect(modelRate(text, "output_per_1m")).toBe("10");
  expect(modelRate({ ...text, kinds: ["embedding"] }, "output_per_1m")).toBeNull();
  expect(modelRate(undefined, "input_per_1m")).toBeNull();
});

test("machine forms keep a dot and no grouping, whatever the locale", () => {
  setLocale("de-DE");
  expect(decimal(1234.5, 2)).toBe("1234.50");
  expect(decimal(12.345, 1)).toBe("12.3");
  expect(cssPercent(42.5)).toBe("42.5%");
});
