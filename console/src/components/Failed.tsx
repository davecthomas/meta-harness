import { Box, Text } from "@mantine/core";
import { failureText, type Failure } from "../action";
import { Details } from "./Said";

// Beside a control whose press failed: why, and what to do next.
export function Failed({ failure }: { failure: Failure }) {
  return (
    <Box role="alert" data-testid="action-failed">
      <Text size="xs" c="red">
        {failureText(failure)}
      </Text>
      {failure.more && <Details>{failure.more}</Details>}
    </Box>
  );
}
