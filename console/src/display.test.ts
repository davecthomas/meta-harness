import { afterEach, expect, test } from "vitest";
import { ago, currentLocale, date, dateTime, day, duration, money, moneySmall, moneyText, moneyWhole, number, percent, setLocale, time } from "./display";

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
