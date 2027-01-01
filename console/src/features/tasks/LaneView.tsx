import { Box, Group, Stack, Text, UnstyledButton } from "@mantine/core";
import { IconArrowDown, IconChevronDown, IconChevronRight, IconPlayerPlay, IconSitemap } from "@tabler/icons-react";
import { useNow } from "../../clock";
import type { PullChecks } from "../../api";
import { Empty, StatusBadge, usePhone } from "../../components/ui";
import { duration, money } from "../../display";
import { cap } from "../../said";
import { NeedButton } from "../goals/needActions";
import { useNeedsYou } from "../overview/needsYou";
import { KIND_COLORS } from "./kinds";
import { clock, costOf, planningCost, shared, statusAt, type Lane, type LaneStep, type Worker } from "./lanes";
import { totals, withWait, type Step } from "./path";
import { SavedPlan, savesPlan } from "./PlanningBoard";
import { statusOf } from "./shownStatus";
import { calmed, Elapsed, inUnit, PathSteps, PathSummary, StepsViewControl, useStepsView, type Opening } from "./TaskPath";
import type { Folds } from "./useFolds";
import { rowSays, type IssuePage } from "./useIssuePage";

const TICK_MS = 1000;

const WORKERS: Record<Worker, { name: string; Icon: typeof IconSitemap; color: string; starts: string }> = {
  planner: { name: "Planner", Icon: IconSitemap, color: KIND_COLORS.planner, starts: "The Planner starts again" },
  builder: { name: "Builder", Icon: IconPlayerPlay, color: KIND_COLORS.run, starts: "The Builder starts" },
};

// The step a plan ends at while it waits for a person, in the words of the issue's row.
const ASKS = "asks";

// What planning cost over these lanes: each run's own steps, with how many issues share each.
function costs(page: IssuePage, lanes: readonly Lane[]): string {
  return planningCost(lanes.filter((lane) => lane.worker === "planner").flatMap((lane) => lane.tasks.map((task) => {
    const run = page.runs.find((r) => r.task_id === task);
    return { usd: costOf(lane, task), issues: run ? shared(run) : 1 };
  })));
}

// An issue's work on one page: its time and its cost, then a lane for each time the work changed hands, oldest first.
// Each lane holds the steps the task path draws, in the view the page shows. shown: the status of the task the page
// follows, which is in the last lane. waits, checks and system are that task's too. usd: what the build spent, as its
// Spend tab counts it.
export function Lanes({ page, shown, waits, checks, system, usd, pick, folds, needed, ...opening }: Opening & {
  page: IssuePage;
  shown: string;
  waits: { title: string; detail: string; parked?: string };
  checks?: PullChecks | null;
  system?: string | null;
  usd?: number;
  pick?: string | null;
  folds: Folds;
  needed?: ReadonlySet<string>;
}) {
  const { lanes, log, row, rows } = page;
  const [view, choose] = useStepsView();
  const needs = useNeedsYou().items;
  const last = lanes.at(-1)!;
  const task = page.task!;
  // Once the run has written its plan, what the issue waits for is the issue's own need, in its row's words. While the
  // run works, a need of its own shows on its panel.
  const asks = page.planning && !!task.ended && !!row?.need_key && !!last.end;
  const need = asks ? needs?.find((item) => item.need.key === row.need_key)?.need : undefined;
  const ask: LaneStep[] = asks ? [{
    key: ASKS, kind: "parked", column: 4, title: "Waiting for a person", detail: rowSays(row).replace(/\.$/, ""),
    tone: "warn", start: last.end!, end: null, notes: [], task: task.id,
  }] : [];
  const followed = calmed([...withWait(last.steps, waits), ...ask], system);
  const standing = { standing: task.standing, ended: task.ended, system };
  // A build in one lane costs what its spend report says, as the line above names it. A build planned again fills several
  // lanes, which the report does not tell apart: each then shows the cost of its own steps.
  const oneBuild = lanes.filter((lane) => lane.worker === "builder").length === 1;
  return (
    <div data-testid="task-path">
      <TimeAndCost page={page} usd={usd} />
      {followed.length > 0 && <PathSummary path={followed} view={view} {...standing} />}
      <StepsViewControl view={view} onChoose={choose} />
      <Stack gap="xs">
        {lanes.map((lane, i) => {
          const newest = rows.get(lane.tasks.at(-1)!);
          const live = lane === last;
          // A build made over is in several lanes: an earlier one says how the build stood when it was planned again.
          const before = !live && lane.worker === "builder" ? statusAt(log.of(lane.tasks[0]), lanes[i + 1].start) : null;
          return (
            <Box key={lane.key}>
              {i > 0 && (
                <Group gap={4} mb="xs" wrap="nowrap">
                  <IconArrowDown size={13} color="var(--mantine-color-dimmed)" aria-hidden />
                  <Text size="xs" c="dimmed">{WORKERS[lane.worker].starts}</Text>
                </Group>
              )}
              <LaneBox lane={lane} status={live ? shown : before ?? (newest && statusOf(newest, needed))} cost={lane.worker === "planner" ? costs(page, [lane]) : oneBuild && usd ? money(usd) : null} folded={folds.folded(lane.key)} onToggle={() => folds.toggle(lane.key)}>
                {(live ? followed : lane.steps).length > 0 ? (
                  <PathSteps
                    {...opening}
                    taskId={lane.tasks.at(-1)!}
                    path={live ? followed : lane.steps}
                    view={view}
                    events={lane.tasks.flatMap(log.of)}
                    pick={pick}
                    planner={lane.worker === "planner"}
                    // Only the last lane is at a step now.
                    {...(live ? { ...standing, checks } : { ended: true })}
                    inside={(step: Step) => (savesPlan(step) ? <SavedPlan events={log.of((step as LaneStep).task)} /> : null)}
                    press={(step) => (step.key === ASKS && need ? <Box ml={view === "list" ? 24 : 0}><NeedButton need={need} planning={false} goalId={need.goal_id} label={need.label} onDone={() => undefined} away onIssue /></Box> : null)}
                  />
                ) : !log.error && <Empty>Reading the steps…</Empty>}
              </LaneBox>
            </Box>
          );
        })}
      </Stack>
    </div>
  );
}

// One lane under its header. On a phone the header stays at the top of the screen while the lane's steps pass under it.
// The steps have the page's whole width, as they do on a page with no lanes: the diagram needs it.
function LaneBox({ lane, status, cost, folded, onToggle, children }: { lane: Lane; status?: string; cost: string | null; folded: boolean; onToggle: () => void; children: React.ReactNode }) {
  const phone = usePhone();
  const now = useNow(!lane.end, TICK_MS);
  const { name, Icon, color } = WORKERS[lane.worker];
  const Arrow = folded ? IconChevronRight : IconChevronDown;
  const sum = totals(lane.steps, now);
  const spent = cost ?? (sum.usd > 0 ? money(sum.usd) : "");
  const body = `lane-${lane.key}-steps`;
  return (
    <div data-testid={`lane-${lane.key}`}>
      <Box
        component="h2"
        m={0}
        fz="sm"
        style={{ background: "var(--mantine-color-body)", border: "1px solid var(--mantine-color-default-border)", borderRadius: "var(--mantine-radius-md)", ...(phone ? { position: "sticky", top: "var(--app-shell-header-height, 72px)", zIndex: 5 } : {}) }}
      >
        <UnstyledButton onClick={onToggle} aria-expanded={!folded} aria-controls={body} w="100%" mih={44} px="sm" py={6} style={{ display: "flex", alignItems: "center" }}>
          <Group gap="xs" wrap="wrap">
            <Arrow size={16} style={{ flexShrink: 0 }} aria-hidden />
            <Icon size={18} color={color} style={{ flexShrink: 0 }} aria-hidden />
            <Text span fw={700}>{name}</Text>
            {status && <StatusBadge status={status} />}
            {lane.steps.length > 0 && <Text span size="sm" ff="monospace" data-testid="lane-time">{duration(sum.elapsed)}</Text>}
            {spent && <Text span size="sm" ff="monospace" data-testid="lane-cost">{spent}</Text>}
          </Group>
        </UnstyledButton>
      </Box>
      <Box id={body} pt="xs" hidden={folded}>{!folded && children}</Box>
    </div>
  );
}

// How long the issue has taken since its first planning run started, part by part, and what planning and building cost.
// The two costs are never added: the task's cost is its build's, as every list shows it.
function TimeAndCost({ page, usd }: { page: IssuePage; usd?: number }) {
  const { lanes, row, left } = page;
  const waits = page.planning && row?.state === "open" && !row.replaced && !row.set_aside && !left;
  const live = waits || lanes.some((lane) => !lane.end);
  const now = useNow(live, TICK_MS);
  const spent = clock(lanes, now, waits);
  const { total, cut } = inUnit(spent.elapsed);
  const built = lanes.filter((lane) => lane.worker === "builder");
  // Each part is cut to the total's unit, and the last one takes what is left, so the parts add up to the total.
  const planning = cut(spent.planning);
  const waiting = built.length ? cut(spent.waiting) : total - planning;
  const parts = [`planning ${duration(planning)}`, waiting > 0 && `waiting ${duration(waiting)}`, built.length > 0 && `building ${duration(total - planning - waiting)}`];
  const planned = costs(page, lanes);
  const building = usd ?? built.reduce((sum, lane) => sum + totals(lane.steps).usd, 0);
  const cost = [planned && `Planning ${planned}.`, built.length > 0 && building > 0 && `Building ${money(building)}.`].filter(Boolean).join(" ");
  return (
    <Text size="sm" c="dimmed" mb="sm" data-testid="path-totals">
      <Elapsed ms={spent.elapsed} live={live} />{" "}
      <span data-testid="issue-time">{cap(parts.filter(Boolean).join(", "))}</span>
      {cost && <>{" · "}<span data-testid="issue-cost">{cost}</span></>}
    </Text>
  );
}
