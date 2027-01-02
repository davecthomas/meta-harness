import { Fragment } from "react";
import { Box, Divider, Paper, SimpleGrid, Stack, Text, Title } from "@mantine/core";
import { api, type CodingChoices, type JobChoices, type UserSettings } from "../../api";
import type { Run } from "../../action";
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

// Where a pick is saved in the person's overrides: by the kind of task's tier, or by planning and reviews.
export type PickPlace = "models" | "job_models";

// One row of the section: the work its model does, where its pick is saved, and the models its menu offers.
interface Row {
  place: PickPlace;
  key: string;
  label: string;
  tier: CodingTier;
  offered: string[];
}

// What follows a menu's pick: the models tried after it, and a warning when the sysadmin lists the pick for easier
// tasks alone. picked: what the menu shows, so both follow a pick while it is being saved. A pick the person's keys
// cannot run reads as Muxxy's choice, as the menu shows it.
function AfterPick({ tier, picked, offered }: { tier: CodingTier; picked: string; offered: string[] }) {
  const pick = offered.includes(picked) ? picked : null;
  const next = (tier.models ?? []).filter((model) => model !== (pick ?? tier.choice));
  const easier = pick ? tier.weaker?.[pick] : undefined;
  return (
    <>
      {next.length > 0 && <Text size="sm" c="dimmed">{SAYS.next(next)}</Text>}
      {pick && easier && <Notice tone="warning" p="xs">{SAYS.weaker(pick, easier, tier.name)}</Notice>}
    </>
  );
}

// The models that do the signed-in user's work: one menu for each kind of task, then one for planning and one for
// reviews. Each menu starts on Muxxy's choice, and offers models the person's keys can run with their prices from the
// gateway's catalog: for a kind of task every model the sysadmin's tiers name, and for planning and reviews the
// sysadmin's models for that work. A pick runs first, and the sysadmin's list follows (overrides.py), which the line
// under the menu names. Any pick is saved: one the sysadmin lists for easier tasks alone brings a warning. A service
// from before a menu gives nothing to pick from, as during a deploy: the section then leaves that menu out.
export function CodingModels({ picked, coding, jobs, onPick }: {
  // The person's saved picks, each a list of one model.
  picked: Pick<UserSettings["overrides"], PickPlace>;
  coding: CodingChoices | undefined;
  jobs: JobChoices[] | undefined;
  // Saves the pick for a row, its send through the field's `run`. "" is Muxxy's choice: no pick of their own.
  onPick: (place: PickPlace, key: string, model: string, run: Run) => Promise<void>;
}) {
  // A catalog that cannot be read leaves the menus without prices, and they still pick.
  const catalog = useData(api.configCatalog()).data;
  const listed = new Map((catalog?.models ?? []).map((model) => [model.name, model]));
  const priced = (value: string): MenuModel => ({ value, listed: listed.get(value) });
  const rows: Row[] = [
    ...(coding?.tiers ?? []).map((tier): Row => ({ place: "models", key: tier.name, label: named(tier.name), tier, offered: coding?.models ?? [] })),
    ...(jobs ?? []).map((job): Row => ({ place: "job_models", key: job.job, label: job.name, tier: job, offered: job.models })),
  ];
  return (
    <Paper p={0} withBorder maw={720} mb="lg" id="coding-models" data-testid="coding-models">
      <Box p="md">
        <Title order={2} size="h4">Models for your work</Title>
        <Text size="sm" c="dimmed">{SAYS.choice}</Text>
      </Box>
      {rows.map(({ place, key, label, tier, offered }) => (
        <Fragment key={`${place}.${key}`}>
          <Divider />
          <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="md" verticalSpacing="xs" p="md">
            <div>
              <Text fw={600}>{label}</Text>
              {tier.description && <Text size="sm" c="dimmed">{tier.description}</Text>}
            </div>
            <InlineField
              kind="menu"
              label={label}
              value={picked[place]?.[key]?.[0] ?? ""}
              showSaved
              onCommit={(model, run) => onPick(place, key, model, run)}
              input={(menu) => (
                <Stack gap="xs">
                  <ModelMenu label={label} models={cheapestFirst(offered.map(priced))} first={{ label: "Muxxy's choice", model: tier.choice ? priced(tier.choice) : null }} {...menu} />
                  <AfterPick tier={tier} picked={menu.value} offered={offered} />
                </Stack>
              )}
            />
          </SimpleGrid>
        </Fragment>
      ))}
      {rows.length > 0 && (
        <>
          <Divider />
          <Text size="sm" c="dimmed" p="md">{SAYS.prices}</Text>
        </>
      )}
    </Paper>
  );
}
