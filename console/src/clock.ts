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
