import { Group, Stack, Text } from "@mantine/core";
import { InlineField } from "../../components/InlineField";
import { Facts } from "../../components/ui";
import { SimilarGoalsSettings } from "./SimilarGoalsSettings";
import { changed, type Staging } from "./ConfigViews";
import { decimal } from "../../display";

const TONES = [
  { value: "casual", label: "Casual and friendly" },
  { value: "balanced", label: "Plain and professional" },
  { value: "formal", label: "Formal" },
];
const DETAILS = [
  { value: "low", label: "Low detail" },
  { value: "medium", label: "Medium detail" },
  { value: "high", label: "High detail" },
];

const GOALS = [
  { value: "all", label: "Every goal" },
  { value: "from_description", label: "Only goals written as a description" },
];

// The planning configuration: what one planning task may spend, which goals are planned before their tasks run, where a plan's new tasks go
// unless the operator says otherwise, and how much of a goal's issues the planner is shown.
// The models planning uses are under AI models.
export function PlanningView({ staging: s }: { staging: Staging }) {
  const doc = s.document;
  const everyGoal = (doc.goals ?? "from_description") === "all";
  const tracks = doc.track_new_tasks !== false;
  const updatesOn = doc.updates?.enabled !== false;
  return (
    <Facts
      items={[
        [
          "Which goals are planned",
          <Stack gap={4}>
            <InlineField
              kind="select"
              label="Which goals are planned"
              value={doc.goals ?? "from_description"}
              data={GOALS}
              changed={changed(s, ["goals"])}
              reasons={s.reasons("goals")}
              readOnly={s.readOnly}
              onCommit={(v) => v && s.stage(["goals"], v)}
            />
            <Text size="sm" c="dimmed">
              {everyGoal
                ? "No task starts until you approve the goal's plan. Planning itself is a paid run."
                : "A goal made from existing issues runs them without a plan."}
            </Text>
          </Stack>,
          "Which goals get a plan from the planner before their tasks run.",
        ],
        [
          "A plan's new tasks",
          <Stack gap={4}>
            <InlineField
              kind="switch"
              label="A plan's new tasks go to the issue tracker"
              nameByLabel
              value={tracks}
              switchLabel={tracks ? "Added to the goal's issue tracker" : "Kept in Muxxy alone"}
              changed={changed(s, ["track_new_tasks"])}
              reasons={s.reasons("track_new_tasks")}
              readOnly={s.readOnly}
              onCommit={(on) => s.stage(["track_new_tasks"], on)}
            />
          </Stack>,
          "Whether the tasks a plan creates are also added to the goal's issue tracker.",
        ],
        [
          "How the planner talks",
          <Stack gap={4}>
            <Group gap="lg">
              <InlineField
                kind="select"
                label="Planner's tone"
                value={doc.voice?.tone ?? "casual"}
                data={TONES}
                changed={changed(s, ["voice", "tone"])}
                readOnly={s.readOnly}
                onCommit={(v) => v && s.stage(["voice", "tone"], v)}
              />
              <InlineField
                kind="select"
                label="Technical detail the planner shares"
                value={doc.voice?.detail ?? "low"}
                data={DETAILS}
                changed={changed(s, ["voice", "detail"])}
                reasons={s.reasons("voice")}
                readOnly={s.readOnly}
                onCommit={(v) => v && s.stage(["voice", "detail"], v)}
              />
            </Group>
            <Text size="sm" c="dimmed">
              Applies to the planner's updates and plan summaries. Task descriptions for agents stay exact.
            </Text>
          </Stack>,
          "The tone and technical detail of the planner's updates and plan summaries.",
        ],
        [
          "The planner's updates",
          <Stack gap={4}>
            <InlineField
              kind="switch"
              label="The planner writes updates on each goal's page"
              nameByLabel
              value={updatesOn}
              switchLabel={updatesOn ? "On" : "Off"}
              changed={changed(s, ["updates", "enabled"])}
              reasons={s.reasons("updates")}
              readOnly={s.readOnly}
              onCommit={(on) => s.stage(["updates", "enabled"], on)}
            />
            <Group gap="lg">
              <InlineField
                kind="number"
                label="Most updates a goal may have"
                value={doc.updates?.max_per_goal ?? 60}
                min={1}
                decimalScale={0}
                suffix=" per goal at most"
                changed={changed(s, ["updates", "max_per_goal"])}
                readOnly={s.readOnly}
                onCommit={(v) => s.stage(["updates", "max_per_goal"], v ?? undefined)}
              />
            </Group>
          </Stack>,
          "Whether the planner posts updates on each goal's page, and how many a goal may have.",
        ],
        [
          "Suggested fixes",
          <Stack gap={4}>
            <InlineField
              kind="switch"
              label="The planner drafts fixes to its plans"
              nameByLabel
              value={doc.suggest_fixes !== false}
              switchLabel={doc.suggest_fixes !== false ? "On" : "Off"}
              changed={changed(s, ["suggest_fixes"])}
              reasons={s.reasons("suggest_fixes")}
              readOnly={s.readOnly}
              onCommit={(on) => s.stage(["suggest_fixes"], on)}
            />
            <Text size="sm" c="dimmed">Each fix is one more planning run.</Text>
          </Stack>,
          "Whether the planner drafts fixes to its own plans.",
        ],
        [
          "Spend limit",
          <Stack gap={4}>
            <InlineField
              kind="number"
              label="A planning task's spend limit"
              value={doc.max_usd === undefined || doc.max_usd === null ? null : Number(doc.max_usd)}
              min={0.01}
              decimalScale={2}
              unit="dollars"
              changed={changed(s, ["max_usd"])}
              reasons={s.reasons("max_usd")}
              readOnly={s.readOnly}
              onCommit={(v) => s.stage(["max_usd"], v === null ? undefined : decimal(Number(v), 2))}
            />
            <Text size="sm" c="dimmed">For each planning run.</Text>
          </Stack>,
          "The most one planning run may spend.",
        ],
        ["Similar goals", <SimilarGoalsSettings staging={s} />, "Whether New goal shows open goals like the one you are writing, how alike they must be, and how many show."],
        [
          "Planner spending without asking",
          <Stack gap={4}>
            <InlineField
              kind="number"
              label="What planning may spend on a goal without asking"
              value={doc.max_unasked_usd === undefined || doc.max_unasked_usd === null ? 12 : Number(doc.max_unasked_usd)}
              min={0.01}
              decimalScale={2}
              unit="dollars"
              changed={changed(s, ["max_unasked_usd"])}
              reasons={s.reasons("max_unasked_usd")}
              readOnly={s.readOnly}
              onCommit={(v) => s.stage(["max_unasked_usd"], v === null ? undefined : decimal(Number(v), 2))}
            />
            <Text size="sm" c="dimmed">The most the planner may spend on one goal for runs it starts itself: plan reviews, continuing a stopped plan, resizing tasks and fixing gaps. The amount resets each time you ask for a planning run.</Text>
          </Stack>,
          "How much the planner may spend on a goal for runs it starts itself.",
        ],
        [
          "What the planner is shown",
          <Stack gap={4}>
            <Group gap="lg">
              <InlineField
                kind="number"
                label="Issues shown to the planner"
                value={doc.max_issues ?? 60}
                min={1}
                decimalScale={0}
                suffix=" issues"
                changed={changed(s, ["max_issues"])}
                reasons={s.reasons("max_issues")}
                readOnly={s.readOnly}
                onCommit={(v) => s.stage(["max_issues"], v ?? undefined)}
              />
              <InlineField
                kind="number"
                label="Characters of each issue shown to the planner"
                value={doc.issue_chars ?? 4000}
                min={1}
                decimalScale={0}
                suffix=" characters of each"
                changed={changed(s, ["issue_chars"])}
                reasons={s.reasons("issue_chars")}
                readOnly={s.readOnly}
                onCommit={(v) => s.stage(["issue_chars"], v ?? undefined)}
              />
            </Group>
          </Stack>,
          "How many of a goal's issues, and how much of each, the planner reads.",
        ],
      ]}
    />
  );
}
