import { useEffect, useRef, useState } from "react";
import type { Page } from "./api";
import type { Read } from "./client";
import { shown, useData } from "./data";

// A list read through the store as one read of every row on the page: a page at first, and a page more each time
// the end of the list comes within a screen of view, up to `most` rows, the most one read of the list may ask
// for. The store reads it again when a row changes, so a status that moved shows in place and the reader keeps
// their place. While a longer read is on its way, the rows already shown stay. key names the list: a new one
// starts again at one page. described: the list's read, from the first row and how many.
export function useReadPages<T>(described: (offset: number, limit: number) => Read<Page<T>>, pageSize: number, key: string, most: number) {
  const [asked, setAsked] = useState({ key, rows: pageSize });
  const rows = asked.key === key ? Math.min(asked.rows, most) : pageSize;
  const now = useData(described(0, rows), { keep: true });
  // The shorter read this one grew from, as the store holds it, until the longer one lands.
  const before = now.data === null && rows > pageSize ? shown(described(0, rows - pageSize)) : null;
  const page = now.data ?? before;
  const items = page?.items ?? [];
  const total = page?.total ?? null;
  const done = total !== null && (items.length >= total || rows >= most);
  const sentinel = useRef<HTMLDivElement | null>(null);
  const ready = now.data !== null && !now.refreshing;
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
