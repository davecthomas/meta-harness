import { Box, Button, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { failureText, type Failure } from "../action";
import type { ErrorCode } from "../client";
import { Details } from "./Said";
import { SettingLink } from "./SettingLink";

// Where a person fixes what a refusal names, by its error code: a button beside the failure.
const FIXED_AT: Partial<Record<ErrorCode, { label: string; to: string }>> = {
  // A project with no pick-up status (planner/ready.py): a sysadmin chooses one in Issue trackers.
  NoPickupStatus: { label: "Open Issue trackers", to: "/config?kind=trackers" },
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
