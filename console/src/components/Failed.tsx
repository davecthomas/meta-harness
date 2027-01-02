import { Box, Button, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { failureText, type Failure } from "../action";
import type { ErrorCode } from "../client";
import { Details } from "./Said";
import { SettingLink } from "./SettingLink";

// Where a sysadmin chooses a project's pick-up status (planner/ready.py), for every part that says it has none.
export const ISSUE_TRACKERS = { label: "Open Issue trackers", to: "/config?kind=trackers" };

// Where a person fixes what a refusal names, by its error code: a button beside the failure.
const FIXED_AT: Partial<Record<ErrorCode, { label: string; to: string }>> = {
  NoPickupStatus: ISSUE_TRACKERS,
};

// Beside a control whose press failed: why, and what to do next.
export function Failed({ failure }: { failure: Failure }) {
  const fix = failure.code ? FIXED_AT[failure.code as ErrorCode] : undefined;
  return (
    <Box role="alert" data-testid="action-failed">
      <Text size="xs" c="red">
        {failureText(failure)}
      </Text>
      {fix && (
        <Button size="xs" variant="default" mt={4} component={Link} to={fix.to}>
          {fix.label}
        </Button>
      )}
      <SettingLink field={failure.field} />
      {failure.more && <Details>{failure.more}</Details>}
    </Box>
  );
}
