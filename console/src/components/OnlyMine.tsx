// Created by Muxxy in run t-d4ceb4700873:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Checkbox } from "@mantine/core";
import { useSearchParams } from "react-router-dom";
import { withParam } from "./withParam";

// Whether the address asks for Only mine (`mine=1`).
export function useOnlyMine(): boolean {
  const [params] = useSearchParams();
  return params.get("mine") === "1";
}

// The Only mine checkbox for a sysadmin's list of every user's work. It reads and sets `mine` in the address and
// keeps the rest of it, so the choice survives a reload, a link and the browser's back button.
export function OnlyMine() {
  const [, setParams] = useSearchParams();
  const onlyMine = useOnlyMine();
  return <Checkbox label="Only mine" checked={onlyMine} onChange={(e) => setParams((was) => withParam(was, "mine", e.currentTarget.checked ? "1" : null))} />;
}
