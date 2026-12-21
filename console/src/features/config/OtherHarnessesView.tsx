import { Button, Group, Paper, Stack, Text } from "@mantine/core";
import { IconPlus, IconTrash } from "@tabler/icons-react";
import { api } from "../../api";
import { useData } from "../../data";
import { InlineField } from "../../components/InlineField";
import { errorText } from "../../components/ReadFailed";
import { Facts, SubTitle } from "../../components/ui";
import { changed, type Staging } from "./ConfigViews";
import { decimal, moneyAsSet } from "../../display";

// Other harnesses: the coding harnesses the Costs page compares Muxxy with (config/other_harnesses.json,
// costs/compare.py). Each one names the model it runs, picked from the models Muxxy has prices for, and what its
// seats cost. The shipped ones are Claude Code, Codex and Gemini CLI at their published seat prices.

export const MAX_HARNESSES = 8;

type Harness = { name?: string; plan?: string; model?: string; seat_month_usd?: string; min_seats?: number };

const seats = (n: number) => `${n} ${n === 1 ? "seat" : "seats"}`;

export function OtherHarnessesView({ staging: s }: { staging: Staging }) {
  const { data: catalog, error } = useData(api.configModels());
  const models = catalog?.map((m) => m.name);
  const harnesses: Harness[] = Array.isArray(s.document.harnesses) ? s.document.harnesses : [];
  const put = (at: number, change: Harness) => s.stage(["harnesses"], harnesses.map((h, i) => (i === at ? { ...h, ...change } : h)));
  const add = () =>
    s.stage(["harnesses"], [
      ...harnesses,
      { name: `Harness ${harnesses.length + 1}`, plan: "", model: models?.[0] ?? "", seat_month_usd: "0.00", min_seats: 1 },
    ]);
  return (
    <Stack gap="md" data-testid="other-harnesses">
      {harnesses.map((h, at) => {
        const place = `harnesses.${at + 1}`;
        const name = h.name || `Harness ${at + 1}`;
        const missing = models && h.model && !models.includes(h.model) ? ["Muxxy has no price for this model. Pick one from the list."] : [];
        return (
          <Paper key={at} withBorder p="md" data-testid="harness-entry">
            <Group justify="space-between" mb="xs">
              <SubTitle>{name}</SubTitle>
              {!s.readOnly && harnesses.length > 1 && (
                <Button
                  size="compact-sm"
                  color="red"
                  variant="light"
                  leftSection={<IconTrash size={14} />}
                  aria-label={`Remove ${name}`}
                  onClick={() => s.stage(["harnesses"], harnesses.filter((_, i) => i !== at))}
                >
                  Remove
                </Button>
              )}
            </Group>
            <Facts
              items={[
                [
                  "Name",
                  <InlineField
                    kind="text"
                    label={`Name of ${name}`}
                    value={h.name ?? ""}
                    changed={changed(s, ["harnesses", at, "name"])}
                    reasons={s.reasons(`${place}.name`)}
                    readOnly={s.readOnly}
                    onCommit={(v) => put(at, { name: v.trim() })}
                  />,
                  "What the Costs page calls this harness.",
                ],
                [
                  "Plan",
                  <InlineField
                    kind="text"
                    label={`Plan of ${name}`}
                    value={h.plan ?? ""}
                    changed={changed(s, ["harnesses", at, "plan"])}
                    reasons={s.reasons(`${place}.plan`)}
                    readOnly={s.readOnly}
                    onCommit={(v) => put(at, { plan: v.trim() })}
                  />,
                  "The plan its seats are bought on, such as Claude Enterprise.",
                ],
                [
                  "Model",
                  <Stack gap={4}>
                    {models ? (
                      <InlineField
                        kind="select"
                        searchable
                        label={`Model of ${name}`}
                        value={h.model ?? null}
                        data={[...new Set([...models, ...(h.model ? [h.model] : [])])]}
                        changed={changed(s, ["harnesses", at, "model"])}
                        reasons={[...missing, ...s.reasons(`${place}.model`)]}
                        readOnly={s.readOnly}
                        onCommit={(v) => put(at, { model: v ?? "" })}
                      />
                    ) : (
                      <InlineField
                        kind="text"
                        label={`Model of ${name}`}
                        value={h.model ?? ""}
                        changed={changed(s, ["harnesses", at, "model"])}
                        reasons={s.reasons(`${place}.model`)}
                        readOnly={s.readOnly}
                        onCommit={(v) => put(at, { model: v.trim() })}
                      />
                    )}
                    {error && (
                      <Text size="xs" c="orange">
                        The model list cannot be read now: {errorText(error)}. Type the model as engine:model, as the tiers name one.
                      </Text>
                    )}
                  </Stack>,
                  "The model this harness runs for all the work. The Costs page prices Muxxy's tokens at this model's prices.",
                ],
                [
                  "Seat price",
                  <InlineField
                    kind="number"
                    label={`Seat price of ${name}`}
                    value={h.seat_month_usd === undefined || h.seat_month_usd === "" ? null : Number(h.seat_month_usd)}
                    min={0}
                    decimalScale={2}
                    unit="dollars"
                    display={<Text size="sm">{h.seat_month_usd ? `${moneyAsSet(h.seat_month_usd)} per month` : "Not set"}</Text>}
                    changed={changed(s, ["harnesses", at, "seat_month_usd"])}
                    reasons={s.reasons(`${place}.seat_month_usd`)}
                    readOnly={s.readOnly}
                    onCommit={(v) => put(at, { seat_month_usd: v === null ? undefined : decimal(v, 2) })}
                  />,
                  "What one seat costs per month. The Costs page adds a seat for each user whose work cost something in its days.",
                ],
                [
                  "Fewest seats",
                  <InlineField
                    kind="number"
                    label={`Fewest seats of ${name}`}
                    value={h.min_seats ?? null}
                    min={1}
                    decimalScale={0}
                    display={<Text size="sm">{h.min_seats ? seats(h.min_seats) : "Not set"}</Text>}
                    changed={changed(s, ["harnesses", at, "min_seats"])}
                    reasons={s.reasons(`${place}.min_seats`)}
                    readOnly={s.readOnly}
                    onCommit={(v) => put(at, { min_seats: v === null ? undefined : Math.round(v) })}
                  />,
                  "The fewest seats the plan sells. The Costs page counts at least this many.",
                ],
              ]}
            />
            {s.reasons(place).map((r) => (
              <Text key={r} size="sm" c="red" mt="xs">{r}</Text>
            ))}
          </Paper>
        );
      })}
      {!s.readOnly && harnesses.length < MAX_HARNESSES && (
        <Group>
          <Button variant="default" leftSection={<IconPlus size={14} />} onClick={add}>
            Add a harness
          </Button>
        </Group>
      )}
    </Stack>
  );
}
