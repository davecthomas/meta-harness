// Created by Muxxy in run t-8f97769a8e61:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

// The address with one part set, or dropped for null, and the rest kept: a page's filter and Only mine stay as they were.
export function withParam(was: URLSearchParams, name: string, value: string | null): URLSearchParams {
  const next = new URLSearchParams(was);
  if (value === null) next.delete(name);
  else next.set(name, value);
  return next;
}
