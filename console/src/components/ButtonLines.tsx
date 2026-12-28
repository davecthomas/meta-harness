import { Stack, Text } from "@mantine/core";
import { TicketText } from "./TicketText";

// What each button beside these lines does, one small line each, so a person reads what a press changes before they
// press it. A button with nothing to say has no line, and no line draws nothing.
export function ButtonLines({ lines }: { lines: { label: string; says?: string }[] }) {
  const told = lines.filter((line) => line.says);
  if (!told.length) return null;
  return (
    <Stack gap={2} data-testid="button-lines">
      {told.map(({ label, says }) => (
        <Text key={label} size="xs" c="dimmed"><Text span inherit fw={600}>{label}</Text>: <TicketText>{says ?? ""}</TicketText></Text>
      ))}
    </Stack>
  );
}
