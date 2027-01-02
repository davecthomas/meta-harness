import { useEffect, useRef, useState } from "react";
import { Group, Paper, Text, Title } from "@mantine/core";
import { IconArrowRight, IconCheck } from "@tabler/icons-react";
import type { Run } from "../../action";
import { ActionButton } from "../../components/ActionButton";
import { ModelMenu } from "../../components/ModelMenu";
import { Notice } from "../../components/Notice";
import { StateLabel } from "../../components/StateLabel";
import { counted, date, modelName, modelPrice, type PricedModel } from "../../display";
import type { ModelOffer, ModelPrices } from "./api";
import type { ModelsDraft } from "./modelsDraft";
import type { Listed } from "./PlaceModels";

// A replacement that saves alone is of the model that finds goals by meaning (config/ai_models.py `replace_only`), and
// the vectors kept for the goals are made again with the new one.
const EMBEDDING_WARNING = "The first search after the switch rebuilds the embeddings of every goal it looks through. That search takes longer and costs more.";
// The service says which replacement a draft cannot carry (`saves_alone`). With other changes on the page, its row waits
// for them.
const SAVES_ALONE = "Save or discard your changes first. This replacement saves by itself.";
const COSTS = { less: "Costs less", same: "Same price", more: "Costs more" } as const;

// When a model its provider is taking away stops working.
function goingAway(offer: ModelOffer): string {
  if (offer.standing === "retired") return "Retired. It no longer works.";
  if (!offer.sunset_date) return "Deprecated. No end date given.";
  return offer.standing === "overdue" ? `Deprecated. Was due ${date(offer.sunset_date)}.` : `Deprecated. Stops working ${date(offer.sunset_date)}.`;
}

// What the panel's title counts: models with a newer version, models going away, or both.
function titled(offers: ModelOffer[]): string {
  const one = offers.length === 1;
  const models = `${counted(offers.length, "model")} you use`;
  if (offers.every((offer) => !offer.standing)) return `${models} ${one ? "has" : "have"} a newer version`;
  if (offers.every((offer) => offer.standing)) return `${models} ${one ? "is" : "are"} going away`;
  return `${models} can be replaced`;
}

function OfferRow({ offer, kinds, listed, replace, readOnly, staged }: {
  offer: ModelOffer;
  // The kinds of work the places that use the model need, which its price is written for.
  kinds: string[];
  listed: Listed;
  replace: (run: Run, swap: Record<string, string>) => Promise<void>;
  readOnly: boolean;
  // Whether the page holds unsaved changes.
  staged: boolean;
}) {
  const [picked, setPicked] = useState("");
  const waits = staged && offer.saves_alone;
  const priced = (prices: ModelPrices): PricedModel => ({ kinds, ...prices });
  const found = picked ? listed(picked) : undefined;
  const to = offer.to ?? (picked ? modelName(picked) : null);
  const toPrice = offer.to_price ? modelPrice(priced(offer.to_price)) : found ? modelPrice(found) : "";
  const swap = offer.to ? offer.swap : Object.fromEntries(offer.names.map((name) => [name, picked]));
  const names = (places: { name: string }[]) => places.map((place) => place.name).join(", ");
  return (
    <div className="mh-offer" role="group" aria-label={offer.model} data-testid="offer">
      <div>
        <Text size="sm" c="dimmed">{offer.model}</Text>
        {to && (
          <Group gap={6} wrap="nowrap">
            <IconArrowRight size={16} color="var(--mantine-color-anchor)" aria-hidden />
            <Text fw={700}>{to}</Text>
          </Group>
        )}
        {offer.standing && <div><StateLabel state="warn">{goingAway(offer)}</StateLabel></div>}
        {offer.costs ? (
          <>
            {offer.costs === "same"
              ? <Text size="sm"><Text span fw={600}>{COSTS.same}:</Text> {toPrice}</Text>
              : <div><StateLabel state={offer.costs === "less" ? "good" : "warn"}>{COSTS[offer.costs]}: {toPrice}</StateLabel></div>}
            {offer.costs !== "same" && <Text size="sm" c="dimmed">Was {modelPrice(priced(offer.price))}</Text>}
          </>
        ) : (
          <>
            {toPrice && <Text size="sm">{toPrice}</Text>}
            <Text size="sm" c="dimmed">{to ? "Was" : "Now"} {modelPrice(priced(offer.price))}</Text>
          </>
        )}
      </div>
      <div>
        <Text size="sm" c="dimmed">Used for</Text>
        <Text size="sm">{names(offer.used_by)}</Text>
        {offer.keeps.length > 0 && (
          <>
            <Text size="sm" c="dimmed" mt={4}>Stays on {offer.model}</Text>
            <Text size="sm">{names(offer.keeps)}</Text>
          </>
        )}
      </div>
      {!readOnly && (
        <div className="mh-offer-act">
          {!offer.to && (offer.choices.length ? (
            <ModelMenu label={`Replace ${offer.model} with`} value={picked} empty="Pick a model" onChange={setPicked}
              models={offer.choices.map((value) => ({ value, listed: listed(value) }))} />
          ) : <Text size="sm">No active model can do this work. Add a provider's key, then reload this page.</Text>)}
          <ActionButton doing="Replacing…" disabled={waits || (!offer.to && !picked)} aria-label={`Replace ${offer.model} everywhere`} run={(run) => replace(run, swap)}>
            Replace everywhere
          </ActionButton>
          {waits && <Text size="sm">{SAVES_ALONE}</Text>}
        </div>
      )}
      {/* Replace everywhere is beside it, for whoever can change the models. */}
      {offer.saves_alone && <Notice tone="warning" className="mh-offer-wide" action={readOnly ? { none: "elsewhere" } : { none: "beside" }}>{EMBEDDING_WARNING}</Notice>}
    </div>
  );
}

// The panel at the top of AI models: each model in use that has a newer version, and each that its provider is
// taking away, with the places that use it. Replace everywhere swaps one row in every job, tier and classifier, and
// Replace all does each row that costs the same or less. The service decides the rows, their order and what Replace
// all holds (config/replacements.py).
export function Offers({ draft, listed, replace, upToDate }: {
  draft: ModelsDraft;
  listed: Listed;
  // Replaces the models of a swap, its send through `run`.
  replace: (run: Run, swap: Record<string, string>) => Promise<void>;
  // Whether the gateway's list has been read, so a panel with no rows can say that every model is current.
  upToDate: boolean;
}) {
  const panel = useRef<HTMLElement>(null);
  // A link from a notice or from what needs the sysadmin opens on the panel.
  useEffect(() => {
    if (window.location.hash === "#models-to-replace") panel.current?.scrollIntoView?.({ block: "start" });
  }, []);
  const { offers, replace_all: all, places } = draft.state;
  const kinds = (offer: ModelOffer) => [...new Set(offer.used_by.flatMap((used) => places.find((place) => place.at === used.at)?.kind ?? []))];
  if (!offers.length) {
    return upToDate ? (
      <Paper p="md" mb="lg" data-testid="offers-none">
        <Group gap="xs" wrap="nowrap">
          <IconCheck size={18} aria-hidden />
          <Text fw={600}>Every model is on its newest version</Text>
        </Group>
      </Paper>
    ) : null;
  }
  return (
    <Paper component="section" ref={panel} p={0} mb="lg" className="mh-offers" id="models-to-replace" aria-label="Models to replace" data-testid="offers">
      <Group className="mh-offers-head" justify="space-between" gap="sm" p="md">
        <Title order={2} size="h4">{titled(offers)}</Title>
        {Object.keys(all).length > 0 && (
          <ActionButton doing="Replacing…" run={(run) => replace(run, all)}>Replace all</ActionButton>
        )}
      </Group>
      {offers.map((offer) => (
        <OfferRow key={offer.names.join()} offer={offer} kinds={kinds(offer)} listed={listed} replace={replace} readOnly={draft.readOnly} staged={draft.staged} />
      ))}
    </Paper>
  );
}
