import { Link, Navigate } from "react-router-dom";
import { Button, Group, Paper, Text } from "@mantine/core";
import { SubTitle } from "../../components/ui";
import { setupLater, useSetup } from "./state";

// On a user's Overview until their setup is done: it opens setup, or after Finish later, reminds them of it.
export function SetupReminder() {
  const { setup } = useSetup();
  const next = setup?.steps.find((step) => !step.done);
  if (!setup || !next) return null;
  if (!setupLater()) return <Navigate to="/setup" replace />;
  return (
    <Paper p="lg" mb="lg" withBorder data-testid="finish-setup" style={{ borderColor: "var(--mantine-primary-color-filled)" }}>
      <Group justify="space-between" wrap="wrap">
        <div>
          <SubTitle>Finish setup</SubTitle>
          <Text size="sm">{setup.steps.filter((step) => step.done).length} of {setup.steps.length} done. Next: {next.next}.</Text>
        </div>
        <Button component={Link} to="/setup">Continue setup</Button>
      </Group>
    </Paper>
  );
}
