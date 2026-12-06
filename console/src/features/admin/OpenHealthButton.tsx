// Created by the meta-harness in run t-7fc82ab61d26:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Link } from "react-router-dom";
import { Button } from "@mantine/core";

// The button that opens the Muxxy Health page. The label lives here.
export function OpenHealthButton({ mt }: { mt?: string }) {
  return <Button size="xs" variant="default" component={Link} to="/sysadmin/health" mt={mt}>Open Muxxy Health</Button>;
}
