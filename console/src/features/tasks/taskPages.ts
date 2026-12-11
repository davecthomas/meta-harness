import { useEffect, useRef, useState } from "react";
import { api } from "../../api";
import { shown, useData } from "../../data";

// The most rows one read may ask for: the Task API's own cap.
export const MOST_ROWS = 1000;

// The tasks a list shows, read through the store as one read of every row on the page: a page at first, and a page
// more each time the end of the list comes within a screen of view. The store reads it again when a task changes,
// so a status that moved shows in place and the reader keeps their place. While a longer read is on its way, the
// rows already shown stay. key names the list: a new one starts again at one page.
export function useTaskPages(params: Parameters<typeof api.tasks>[0], pageSize: number, key: string) {
  const [asked, setAsked] = useState({ key, rows: pageSize });
  const rows = asked.key === key ? Math.min(asked.rows, MOST_ROWS) : pageSize;
  const now = useData(api.tasks(params, 0, rows));
  // The shorter read this one grew from, as the store holds it, until the longer one lands.
  const before = now.data === null && rows > pageSize ? shown(api.tasks(params, 0, rows - pageSize)) : null;
  const page = now.data ?? before;
  const items = page?.items ?? [];
  const total = page?.total ?? null;
  const done = total !== null && (items.length >= total || rows >= MOST_ROWS);
  const sentinel = useRef<HTMLDivElement | null>(null);
  const ready = now.data !== null;
  useEffect(() => {
    const node = sentinel.current;
    if (!node || !ready || done) return;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) setAsked({ key, rows: rows + pageSize });
    }, { rootMargin: "100% 0px" });
    observer.observe(node);
    return () => observer.disconnect();
  }, [key, rows, pageSize, ready, done]);
  return { items, total, error: now.error, refreshing: now.refreshing, sentinel, done };
}
