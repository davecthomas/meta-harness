import { Fragment } from "react";
import { Box, Divider, Paper, SimpleGrid, Stack, Text, Title } from "@mantine/core";
import { api, type CodingChoices } from "../../api";
import type { Run } from "../../action";
import { ActionButton } from "../../components/ActionButton";
import { InlineField } from "../../components/InlineField";
import { ModelMenu, type MenuModel } from "../../components/ModelMenu";
import { Notice } from "../../components/Notice";
import { useData } from "../../data";
import { modelName, modelRate, thenModels } from "../../display";
import type { CodingTier } from "./api";

// What the section says above and below its menus, and under each one.
const SAYS = {
  choice: "Muxxy's choice is selected by default. You can change it based on what the sysadmin has made available.",
  prices: "Prices are per 1 million tokens.",
  next: ([first, ...rest]: string[]) => `If it's unavailable, Muxxy tries ${modelName(first)}${thenModels(rest)}.`,
  weaker: (model: string, easier: string[], tier: string) => `The sysadmin chose ${modelName(model)} only for ${easier.join(" and ")} tasks. It may do worse on ${tier} ones.`,
};

// One of a model's two prices as a number to sort by. A model with no price listed sorts after every model with one.
function cost(model: MenuModel, key: "input_per_1m" | "output_per_1m"): number {
  const rate = modelRate(model.listed, key);
  return rate === null ? Number.POSITIVE_INFINITY : Number(rate);
}

// Cheapest first: by the price in, then the price out. Models that cost the same keep the sysadmin's order.
function cheapestFirst(models: MenuModel[]): MenuModel[] {
  const order = (a: number, b: number) => (a === b ? 0 : a < b ? -1 : 1);
  return [...models].sort((a, b) => order(cost(a, "input_per_1m"), cost(b, "input_per_1m")) || order(cost(a, "output_per_1m"), cost(b, "output_per_1m")));
}

// The kind of task as the row names it: the sysadmin's tier "easy" reads "Easy tasks".
const named = (tier: string) => `${tier.charAt(0).toUpperCase()}${tier.slice(1)} tasks`;

// What follows a menu's pick: the models tried after it, and a warning when the sysadmin lists the pick for easier
// tasks alone. picked: what the menu shows, so both follow a pick while it is being saved. A pick the person's keys
// cannot run reads as Muxxy's choice, as the menu shows it.
// clear: saves Muxxy's choice in place of the pick, as the menu's first row does.
function AfterPick({ tier, picked, offered, clear }: { tier: CodingTier; picked: string; offered: string[]; clear: (run: Run) => Promise<void> }) {
  const pick = offered.includes(picked) ? picked : null;
  const next = (tier.models ?? []).filter((model) => model !== (pick ?? tier.choice));
  const easier = pick ? tier.weaker?.[pick] : undefined;
  return (
    <>
      {next.length > 0 && <Text size="sm" c="dimmed">{SAYS.next(next)}</Text>}
      {pick && easier && (
        <Notice tone="warning" p="xs" action={<ActionButton size="xs" variant="default" doing="Saving…" run={clear}>Use Muxxy's choice</ActionButton>}>
          {SAYS.weaker(pick, easier, tier.name)}
        </Notice>
      )}
    </>
  );
}

// The signed-in user's coding models: one menu for each kind of task. Each menu starts on Muxxy's choice and offers
// every model the sysadmin's tiers name that the person's keys can run, with its price from the gateway's catalog. A
// pick runs first for that kind of task, and the sysadmin's list for it follows (overrides.py), which the line under
// the menu names. Any pick is saved: one the sysadmin lists for easier tasks alone brings a warning. A service from
// before the menus gives nothing to pick from, as during a deploy: the section then shows no menu.
export function CodingModels({ picked, coding, onPick }: {
  // The person's saved picks, by the tier's name: a list of one model.
  picked: Record<string, string[]>;
  coding: CodingChoices | undefined;
  // Saves the pick for a kind of task, its send through the field's `run`. "" is Muxxy's choice: no pick of their own.
  onPick: (tier: string, model: string, run: Run) => Promise<void>;
}) {
  // A catalog that cannot be read leaves the menus without prices, and they still pick.
  const catalog = useData(api.configCatalog()).data;
  const listed = new Map((catalog?.models ?? []).map((model) => [model.name, model]));
  const priced = (value: string): MenuModel => ({ value, listed: listed.get(value) });
  const models = cheapestFirst((coding?.models ?? []).map(priced));
  const tiers = coding?.tiers ?? [];
  return (
    <Paper p={0} withBorder maw={720} mb="lg" id="coding-models" data-testid="coding-models">
      <Box p="md">
        <Title order={2} size="h4">Coding models</Title>
        <Text size="sm" c="dimmed">{SAYS.choice}</Text>
      </Box>
      {tiers.map((tier) => (
        <Fragment key={tier.name}>
          <Divider />
          <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="md" verticalSpacing="xs" p="md">
            <div>
              <Text fw={600}>{named(tier.name)}</Text>
              {tier.description && <Text size="sm" c="dimmed">{tier.description}</Text>}
            </div>
            <InlineField
              kind="menu"
              label={named(tier.name)}
              value={picked[tier.name]?.[0] ?? ""}
              showSaved
              onCommit={(model, run) => onPick(tier.name, model, run)}
              input={(menu) => (
                <Stack gap="xs">
                  <ModelMenu label={named(tier.name)} models={models} first={{ label: "Muxxy's choice", model: tier.choice ? priced(tier.choice) : null }} {...menu} />
                  <AfterPick tier={tier} picked={menu.value} offered={coding?.models ?? []} clear={(run) => onPick(tier.name, "", run)} />
                </Stack>
              )}
            />
          </SimpleGrid>
        </Fragment>
      ))}
      {tiers.length > 0 && (
        <>
          <Divider />
          <Text size="sm" c="dimmed" p="md">{SAYS.prices}</Text>
        </>
      )}
    </Paper>
  );
}
