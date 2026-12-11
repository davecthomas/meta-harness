import { api } from "../../api";
import { useReadPages } from "../../readPages";

// The most rows one read may ask for: the Task API's own cap.
export const MOST_ROWS = 1000;

// The tasks a list shows, read through the store a page at a time as the reader nears the end (readPages.ts).
export function useTaskPages(params: Parameters<typeof api.tasks>[0], pageSize: number, key: string) {
  return useReadPages((offset, limit) => api.tasks(params, offset, limit), pageSize, key, MOST_ROWS);
}
