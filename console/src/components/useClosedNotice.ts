import { useState } from "react";

// Keeps a notice closed in this browser once the reader has closed it, by a name of the notice's own, for one that no
// service remembers: whether it is closed, and what its X does (Notice.tsx `close`). Storage that cannot be read or
// written leaves the notice closed for this visit alone.
export function useClosedNotice(name: string): [closed: boolean, close: () => void] {
  const key = `mh:notice-closed:${name}`;
  const [closed, setClosed] = useState(() => {
    try {
      return window.localStorage.getItem(key) === "1";
    } catch {
      return false;
    }
  });
  const close = () => {
    setClosed(true);
    try {
      window.localStorage.setItem(key, "1");
    } catch {
      // Not kept: the notice is closed until the page is drawn again.
    }
  };
  return [closed, close];
}
