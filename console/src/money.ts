// How money reads in the console. Every dollar amount a page writes comes from here, so one amount reads the same
// on every page: money.test.ts fails a file that writes a dollar sign before a value of its own.
//
// Spend is added up to the ten-thousandth of a dollar and budgets are stored to four places, so a raw value
// reads "$31.3457854" or "$30.0000". usd formats a value; moneyText does the same to each amount inside a
// sentence the services wrote, such as a task's status reason, including ones recorded before they rounded.

// A value as a number of dollars: nothing, or what is not a number, is none.
function dollars(value: string | number | null | undefined): number {
  const n = Number(value ?? 0);
  return Number.isFinite(n) ? n : 0;
}

// "$4.50": an amount spent, a budget or a limit, in dollars and cents.
export function usd(value: string | number | null | undefined): string {
  return `$${dollars(value).toFixed(2)}`;
}

// "$4" for a whole amount, else "$4.50": a budget as the person typed or picked it, where cents would be noise.
export function usdShort(value: string | number | null | undefined): string {
  const cents = Math.round(dollars(value) * 100) / 100;
  return Number.isInteger(cents) ? `$${cents}` : usd(cents);
}

// "$1,234": a month's cost, rounded to the dollar.
export function usdWhole(value: string | number | null | undefined): string {
  return `$${Math.round(dollars(value)).toLocaleString("en-US")}`;
}

// A price as an admin set it, digits and all: a machine's price per hour can need four places.
export function usdAsSet(value: string | number): string {
  return `$${value}`;
}

// A label on a chart's dollar axis: whole dollars once the axis reaches $10, else dollars and cents.
export function usdTick(value: number, top: number): string {
  return `$${top >= 10 ? value.toFixed(0) : value.toFixed(2)}`;
}

// Dollar-hours, to two or three figures: they span from under 1 to several hundred.
export function dollarHours(value: number): string {
  return value >= 100 ? value.toFixed(0) : value >= 10 ? value.toFixed(1) : value.toFixed(2);
}

// Each "$<number>" in the text, to two decimal places. An amount already in dollars and cents is left as it is.
export function moneyText(text: string): string;
export function moneyText(text: string | null | undefined): string | null;
export function moneyText(text: string | null | undefined): string | null {
  if (text == null) return null;
  return text.replace(/\$(\d+(?:\.\d+)?)/g, (_, amount: string) => usd(amount));
}
