import { useEffect, useState } from "react";

// The time now, told again every `every` milliseconds while `going`, for a line that counts time on the page.
// Nothing is read from a service for it: data is read with useData (data.ts).
export function useNow(going = true, every = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!going) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), every);
    return () => clearInterval(timer);
  }, [going, every]);
  return now;
}

const DAY_MS = 24 * 60 * 60_000;

// When the UTC day after `day` (YYYY-MM-DD) starts, in ms: an answer about a UTC day goes out of date then (client.ts
// `until`).
export function utcDayAfter(day: string): number {
  return Date.parse(`${day}T00:00:00Z`) + DAY_MS;
}
