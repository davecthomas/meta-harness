import { Group, Stack, Text } from "@mantine/core";
import { InlineField } from "../../components/InlineField";
import { changed, type Staging } from "./ConfigViews";

// The planning configuration's `similar_goals`: whether New goal looks for open goals like the one being
// written, how alike a goal must be to show, and how many show. The embedding model that compares them is under
// AI models.

const DEFAULTS = { cutoff: 0.7, most: 3 };

export function SimilarGoalsSettings({ staging: s }: { staging: Staging }) {
  const config = (s.document.similar_goals ?? {}) as { enabled?: boolean; model?: string; cutoff?: number; most?: number };
  const on = config.enabled !== false;
  return (
    <Stack gap={4}>
      <InlineField
        kind="switch"
        label="New goal shows similar open goals"
        nameByLabel
        value={on}
        switchLabel={on ? "Shown while you write a goal's description" : "Off"}
        changed={changed(s, ["similar_goals", "enabled"])}
        reasons={s.reasons("similar_goals.enabled")}
        readOnly={s.readOnly}
        onCommit={(value) => s.stage(["similar_goals", "enabled"], value)}
      />
      {on && (
        <Group gap="lg" wrap="wrap">
          <InlineField
            kind="number"
            label="How alike a goal must be to show"
            value={Math.round((config.cutoff ?? DEFAULTS.cutoff) * 100)}
            min={0}
            max={100}
            decimalScale={0}
            unit="percent"
            suffix=" similar or more"
            changed={changed(s, ["similar_goals", "cutoff"])}
            reasons={s.reasons("similar_goals.cutoff")}
            readOnly={s.readOnly}
            onCommit={(value) => s.stage(["similar_goals", "cutoff"], value === null ? undefined : Number(value) / 100)}
          />
          <InlineField
            kind="number"
            label="How many goals show"
            value={config.most ?? DEFAULTS.most}
            min={1}
            max={5}
            decimalScale={0}
            suffix=" at most"
            changed={changed(s, ["similar_goals", "most"])}
            reasons={s.reasons("similar_goals.most")}
            readOnly={s.readOnly}
            onCommit={(value) => s.stage(["similar_goals", "most"], value ?? undefined)}
          />
        </Group>
      )}
      <Text size="sm" c="dimmed">
        Start with a low similarity percentage. Raise it once the answers on the Performance page show where duplicates begin.
      </Text>
    </Stack>
  );
}
