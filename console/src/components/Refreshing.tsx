import { useEffect, useState } from "react";
import { Loader } from "@mantine/core";

// How long a read again runs before a part says so: a quicker one would only flicker.
export const REFRESHING_AFTER_MS = 300;

// Beside what a part shows while it is read again after a change (useData's `refreshing`), once that has taken
// a moment. What was shown stays as it is until the new answer lands.
export function Refreshing({ on }: { on: boolean }) {
  const [shown, setShown] = useState(false);
  useEffect(() => {
    if (!on) return setShown(false);
    const timer = setTimeout(() => setShown(true), REFRESHING_AFTER_MS);
    return () => clearTimeout(timer);
  }, [on]);
  if (!shown) return null;
  return <Loader size={12} aria-label="Updating" data-testid="refreshing" />;
}
