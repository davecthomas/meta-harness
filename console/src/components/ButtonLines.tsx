import { Box, Group, Stack, Text } from "@mantine/core";
import { IconStarFilled } from "@tabler/icons-react";
import { TicketText } from "./TicketText";

// What a line says of one button: its label, what a press does, and whether it is the one Muxxy recommends, with why.
export interface ButtonLine {
  label: string;
  says?: string;
  recommended?: boolean;
  why?: string;
}

// What each button beside these lines does, one small line each, so a person reads what a press changes before they
// press it. The recommended one is marked under its line, with why. A button with nothing to say has no line, and no
// line draws nothing.
export function ButtonLines({ lines }: { lines: ButtonLine[] }) {
  const told = lines.filter((line) => line.says || line.recommended);
  if (!told.length) return null;
  return (
    <Stack gap={2} data-testid="button-lines">
      {told.map(({ label, says, recommended, why }) => (
        <Box key={label}>
          <Text size="xs" c="dimmed"><Named name={label} says={says} /></Text>
          {recommended && (
            <Group gap={4} wrap="nowrap" align="flex-start" mb={2}>
              <IconStarFilled size={12} color="var(--mantine-color-teal-6)" aria-hidden style={{ flex: "none", marginTop: 3 }} />
              <Text size="xs"><Named name="Recommended" says={why} /></Text>
            </Group>
          )}
        </Box>
      ))}
    </Stack>
  );
}

// A name in bold, then what is said of it, if anything is.
function Named({ name, says }: { name: string; says?: string }) {
  return <><Text span inherit fw={600}>{name}</Text>{says && <>: <TicketText>{says}</TicketText></>}</>;
}
