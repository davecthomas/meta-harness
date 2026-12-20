// How money reads in the console. Every dollar amount a page writes comes from here, so one amount reads the same
// on every page: money.test.ts fails a file that writes a dollar sign before a value of its own. Each function
// writes through display.ts, in the locale the services write in; the names stay while their callers move there.
//
// Spend is added up to the ten-thousandth of a dollar and budgets are stored to four places, so a raw value
// reads "$31.3457854" or "$30.0000". usd formats a value; moneyText does the same to each amount inside a
// sentence the services wrote, such as a task's status reason, including ones recorded before they rounded.

import { money, moneyWhole, number } from "./display";

export { moneyText } from "./display";

// A value as a number of dollars: nothing, or what is not a number, is none.
function dollars(value: string | number | null | undefined): number {
  const n = Number(value ?? 0);
  return Number.isFinite(n) ? n : 0;
}

// "$4.50", "$1,234.50": an amount spent, a budget or a limit, in dollars and cents.
export function usd(value: string | number | null | undefined): string {
  return money(value);
}

// "$4" for a whole amount, else "$4.50": a budget as the person typed or picked it, where cents would be noise.
export function usdShort(value: string | number | null | undefined): string {
  const cents = Math.round(dollars(value) * 100) / 100;
  return Number.isInteger(cents) ? money(cents, 0) : money(cents);
}

// "$1,234": a month's cost, rounded to the dollar.
export function usdWhole(value: string | number | null | undefined): string {
  return moneyWhole(value);
}

// A price as an admin set it, digits and all: a machine's price per hour can need four places.
export function usdAsSet(value: string | number): string {
  const places = String(value).split(".")[1]?.length ?? 0;
  return money(value, places);
}

// A label on a chart's dollar axis: whole dollars once the axis reaches $10, else dollars and cents.
export function usdTick(value: number, top: number): string {
  return top >= 10 ? moneyWhole(value) : money(value);
}

// Dollar-hours, to two or three figures: they span from under 1 to several hundred.
export function dollarHours(value: number): string {
  return number(value, value >= 100 ? 0 : value >= 10 ? 1 : 2);
}
