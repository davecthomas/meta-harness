/**
 * The meta-harness's own pi tools, which a harness profile names beside pi's built-in tools.
 *
 * `submit_review` ends a meta-harness review run with its verdict. It records
 * the verdict and findings, and the harness server reports them in a
 * `review_submitted` event and in the run's `run_finished` event. It writes
 * nothing anywhere else: the meta-harness run service posts the review on the
 * code host after the run (technical design, principle 9). Its result asks pi
 * to stop, so the review run ends once the verdict is in.
 *
 * `blocked` ends a run that the sandbox stops. It records which wall the agent met: the sandbox, the run profile or
 * a missing permission refuses what the work needs (`refused`), which only a person can allow, or a tool or the
 * sandbox itself stopped working (`broken`), which a new run in a new sandbox would likely not meet. With it go
 * what stopped the work and what would let it go on, and the harness server ends the run with the outcome
 * `blocked`. The control plane asks a person about a refusal and retries a broken sandbox by itself.
 *
 * `needs_work` ends a run whose work needs a change that is not on the base branch yet, such as another task's
 * change that has not merged. It records what is missing, and the harness server ends the run with the outcome
 * `needs_work`. A run offers it only when its request says the control plane reads that outcome.
 *
 * `create_issue` lets a planning run propose an issue. It records the draft,
 * which the harness server reports in an `issue_drafted` event, and writes
 * nothing to the code host: the planner creates the issues once an operator
 * approves the plan. A second call with the same draft_id replaces the draft.
 *
 * `plan_issue` and `plan_summary` are the rest of a planning run's tools, and come with `create_issue`. The
 * first records the run's decision on an issue its goal already has (keep it, split it into drafts, or leave it
 * out), reported in an `issue_planned` event. The second records how the plan reaches the goal and what it does
 * not cover, reported in a `plan_summarized` event. Neither writes anywhere else.
 */

import type { Tool } from "@earendil-works/pi-ai";
import { defineTool, type ToolDefinition } from "@earendil-works/pi-coding-agent";
import { type TObject, Type } from "typebox";

export const OWNED_TOOLS = ["submit_review", "update_plan", "create_issue", "plan_issue", "plan_summary", "blocked", "needs_work"] as const;
/** The planning tools a profile gets with create_issue, without naming them. */
export const PLANNING_TOOLS = ["plan_issue", "plan_summary"] as const;

export const NOTE_LIMIT = 300;
const NOTE_INSTRUCTIONS =
	" Add a chat note only for an architectural choice that will guide future work. " +
	"Name the options, what each costs and what future developers would do differently. " +
	"Skip progress, routine fixes and edits to AGENTS.md or CLAUDE.md that make no such choice. " +
	"Send at most one note in a run. Never make another call just to send a note.";

/**
 * Adds the note to what the model is told about a tool, when this run may send its note on that tool. pi keeps the
 * original declaration and validates the arguments against it.
 */
export function offerChatNote(tool: Tool, noteTools?: ReadonlySet<string>): Tool {
	if (!noteTools?.has(tool.name)) return tool;
	// Every tool here declares an object. Its own `required` list stays, so the added field is optional.
	const declared = tool.parameters as TObject;
	return {
		...tool,
		description: tool.description + NOTE_INSTRUCTIONS,
		parameters: {
			...declared,
			properties: {
				...declared.properties,
				chat_note: Type.String({ minLength: 1, maxLength: NOTE_LIMIT, description: "Plain text only." }),
			},
		},
	};
}

export interface PlanStep {
	step: string;
	status: "pending" | "in_progress" | "done";
}

const PlanSchema = Type.Object({
	steps: Type.Array(
		Type.Object({
			step: Type.String({ minLength: 1, description: "One step, in a few words." }),
			status: Type.Union([Type.Literal("pending"), Type.Literal("in_progress"), Type.Literal("done")]),
		}),
		{ minItems: 1, description: "The whole plan, in order. Each call replaces the last." },
	),
});

/**
 * The update_plan tool: the agent keeps its plan as a checklist, the whole plan on each call. The
 * harness server reports it in a `plan_updated` event, which the console shows as the task's plan.
 * It changes nothing in the workspace.
 */
export function updatePlanTool(onPlan: (steps: PlanStep[]) => void): ToolDefinition {
	return defineTool({
		name: "update_plan",
		label: "Update plan",
		description:
			"Record your plan as a checklist: the whole plan, every step with its status (pending, in_progress or " +
			"done). Call it when you make the plan and whenever a step starts or finishes.",
		promptSnippet: "update_plan: keep your plan as a checklist the operator can follow",
		parameters: PlanSchema,
		async execute(_toolCallId, params) {
			const steps = params.steps.map((s) => ({ step: s.step, status: s.status }));
			onPlan(steps);
			const done = steps.filter((s) => s.status === "done").length;
			return { content: [{ type: "text", text: `Plan recorded: ${done} of ${steps.length} steps done.` }], details: undefined };
		},
	});
}

/**
 * Which wall stopped the work. `refused`: the sandbox, the run profile or a missing permission refuses what the work
 * needs, and only a person can allow it. `broken`: a tool or the sandbox stopped working, and a new run would likely
 * not meet it.
 */
export const BLOCK_KINDS = ["refused", "broken"] as const;
export type BlockKind = (typeof BLOCK_KINDS)[number];

export interface Blocked {
	kind: BlockKind;
	what: string;
	needs: string;
}

const BlockedSchema = Type.Object({
	kind: Type.Union([Type.Literal("refused"), Type.Literal("broken")], {
		description:
			"refused: the sandbox, the run profile or a missing permission refuses what the work needs. A host the " +
			"egress proxy refuses and a tool the profile lacks are examples. Only a person can allow it. " +
			"broken: a tool or the sandbox stopped working. Commands return nothing, only \"...\", or garbled or " +
			"impossible output, or a service in the sandbox stopped answering. A new run would likely not meet it.",
	}),
	what: Type.String({ minLength: 1, description: "What stopped the work: the command or step that failed, and the error or output you saw." }),
	needs: Type.String({ minLength: 1, description: "What would let the work go on, such as a permission, an allowed host, a different run profile or a sandbox that works." }),
});

/**
 * The blocked tool: the agent says the sandbox refuses what the work needs, or stopped working. `onBlocked` receives
 * it once, and the result asks pi to stop, so the run ends. It changes nothing in the workspace.
 * `withNeedsWork`: the run also offers needs_work, so blocked's text sends a missing change there.
 */
export function blockedTool(onBlocked: (blocked: Blocked) => void, withNeedsWork = false): ToolDefinition {
	let called = false;
	const elsewhere = withNeedsWork
		? " When the work needs a change that is not on the base branch yet, use needs_work."
		: "";
	return defineTool({
		name: "blocked",
		label: "Blocked",
		description:
			"End the run because the sandbox stops the work. Say which wall you met. refused: the sandbox, the run " +
			"profile or a missing permission refuses what the work needs. A host the egress proxy refuses and a tool " +
			"the profile lacks are such walls. broken: a tool or the sandbox stopped working. Commands that return " +
			"nothing, only \"...\", or garbled output are such walls. Say what stopped you and what you need. Use it " +
			"only for these walls, and fix any other problem yourself." +
			elsewhere,
		promptSnippet: "blocked: end the run when the sandbox refuses what the work needs, or stops working",
		promptGuidelines: [
			"Use blocked(kind, what, needs) only when the sandbox stops the work. Kind refused: the sandbox, the run profile or a missing permission refuses what the work needs. Kind broken: a tool or the sandbox stopped working. It ends the run." +
				elsewhere,
			"Never invent what you could not read. If a file, page or output was out of reach, say so in your answer or with blocked, and do not guess its content. Use kind broken when your tools stopped working, and kind refused when the sandbox refused it.",
		],
		parameters: BlockedSchema,
		async execute(_toolCallId, params) {
			if (called) {
				return { content: [{ type: "text", text: "The run is already blocked. Stop now." }], details: undefined, isError: true, terminate: true };
			}
			called = true;
			onBlocked({ kind: params.kind, what: params.what.trim(), needs: params.needs.trim() });
			return { content: [{ type: "text", text: "Blocked recorded. Stop now." }], details: undefined, terminate: true };
		},
	});
}

export interface NeedsWork {
	what: string;
}

const NeedsWorkSchema = Type.Object({
	what: Type.String({
		minLength: 1,
		description:
			"The change the work needs that is not on the base branch yet: what it is, and the task, issue or pull request " +
			"that makes it when you know it.",
	}),
});

/**
 * The needs_work tool: the agent says the work needs a change that is not on the base branch yet. `onNeedsWork`
 * receives it once, and the result asks pi to stop, so the run ends. It changes nothing in the workspace.
 */
export function needsWorkTool(onNeedsWork: (needsWork: NeedsWork) => void): ToolDefinition {
	let called = false;
	return defineTool({
		name: "needs_work",
		label: "Needs work",
		description:
			"End the run because the work needs a change that is not on the base branch yet. Another task's change that " +
			"has not merged is one. Check the base branch first. Say what is missing. For a sandbox, run profile or " +
			"permission wall, or a sandbox that stopped working, use blocked.",
		promptSnippet: "needs_work: end the run when the work needs a change that is not on the base branch yet",
		promptGuidelines: [
			"Use needs_work(what) when the work needs a change that is not on the base branch yet. Name what is missing. It ends the run.",
		],
		parameters: NeedsWorkSchema,
		async execute(_toolCallId, params) {
			if (called) {
				return { content: [{ type: "text", text: "The missing work is already recorded. Stop now." }], details: undefined, isError: true, terminate: true };
			}
			called = true;
			onNeedsWork({ what: params.what.trim() });
			return { content: [{ type: "text", text: "Missing work recorded. Stop now." }], details: undefined, terminate: true };
		},
	});
}

/** An answer the author can choose to a finding that asks a question. */
export interface ReviewOption {
	/** The answer, short enough for a button. */
	answer: string;
	/** What choosing it changes. */
	changes: string;
	/** Whether it keeps everything the work already promises. */
	keeps: boolean;
}

/** What a finding may carry beside its evidence, each left out when the reviewer gave none. */
export interface PlainLines {
	/** What this part of the document, plan or change is for. */
	purpose?: string;
	/** What a person would see go wrong. */
	problem?: string;
	/** The fix, or for a question the choice the author must make. */
	fix?: string;
	/** Two to four answers to a question. */
	options?: ReviewOption[];
	/** The option that keeps what the work promises best, counting from 1. Only ever one that options holds. */
	recommended?: number;
	/** Why that option is recommended: what choosing it keeps or costs. Only ever beside recommended. */
	recommended_why?: string;
}

export interface ReviewFinding extends PlainLines {
	path: string | null;
	line: number | null;
	/** The evidence, whole. */
	body: string;
	/** False for a follow-up: worth changing, in a later pull request, and no reason to hold this one. */
	blocking: boolean;
}

/** The reviewer's judgment of one finding from the round before, named by the id the prompt gave it. */
export interface Judged {
	id: string;
	fixed: boolean;
}

export interface Review {
	verdict: "clean" | "changes";
	summary: string;
	findings: ReviewFinding[];
	/** Each finding of the round before, judged: fixed or not. Empty on a first review. */
	previous: Judged[];
}

const ReviewOptionSchema = Type.Object({
	answer: Type.String({ minLength: 1, description: "The answer, said as what happens, in eight words at most: it is a button." }),
	changes: Type.String({ minLength: 1, description: "What choosing it changes, in one plain sentence." }),
	keeps: Type.Boolean({ description: "true when it keeps everything the work already promises." }),
});

// The schema sets no count of options and no range for recommended: what cannot be used is left out (plainLines), so
// neither costs the review another turn.
const FindingSchema = Type.Object({
	path: Type.Optional(Type.String({ description: "The file the finding is about, relative to the repository root." })),
	line: Type.Optional(Type.Integer({ minimum: 1, description: "The line in that file, when one line is at fault." })),
	purpose: Type.Optional(
		Type.String({ description: "What this part of the document, plan or change is for, in one plain sentence. No code names." }),
	),
	problem: Type.Optional(
		Type.String({ description: "What a person would see go wrong, in one or two plain sentences. No code names." }),
	),
	fix: Type.Optional(
		Type.String({
			description: "The fix as an instruction, or for a question the choice the author must make, in one plain sentence. No code names.",
		}),
	),
	options: Type.Optional(
		Type.Array(ReviewOptionSchema, {
			description: "Two to four answers to a finding that asks the author a question. Left out for any other finding.",
		}),
	),
	recommended: Type.Optional(
		Type.Integer({
			description: "The option that keeps what the work promises best, counting from 1. Left out when none does.",
		}),
	),
	recommended_why: Type.Optional(
		Type.String({
			description:
				"Why you recommend that option, in one plain sentence: what choosing it keeps, or what it costs. Not the answer again. " +
				"No code names. Left out when recommended is.",
		}),
	),
	body: Type.String({
		minLength: 1,
		description:
			"The evidence, whole: what is wrong, the lines, names and text that show it, and what to change. " +
			"Never shortened because purpose, problem and fix say it plainly.",
	}),
	blocking: Type.Optional(
		Type.Boolean({
			description:
				"true when the pull request must not merge with this unfixed: the main branch would be worse with it " +
				"than without it. false for a follow-up, which a later pull request makes. Left out, it is true.",
		}),
	),
});

const JudgedSchema = Type.Object({
	id: Type.String({ minLength: 1, description: "The finding's id, as the round before lists it, such as 2.3." }),
	fixed: Type.Boolean({ description: "true when the change you are reviewing fixes it." }),
});

const ReviewSchema = Type.Object({
	verdict: Type.Union([Type.Literal("clean"), Type.Literal("changes")], {
		description: "clean: no finding blocks the merge. changes: at least one finding blocks it.",
	}),
	summary: Type.String({ minLength: 1, description: "The review in a few sentences." }),
	findings: Type.Array(FindingSchema, {
		description: "Each change worth making, blocking or follow-up. A clean review may list follow-ups.",
	}),
	previous: Type.Optional(
		Type.Array(JudgedSchema, {
			description:
				"On a review after the first: each finding of the round before, by its id, and whether it is fixed. " +
				"Left out on a first review.",
		}),
	),
});

/** The longest reason for a recommended option the review records: more than one plain sentence needs. */
const MAX_WHY_CHARS = 300;

/** A text kept to the limit, cut after a whole word, with a mark where it was cut. */
function capped(text: string, limit: number): string {
	return text.length <= limit ? text : `${text.slice(0, limit).replace(/\s+\S*$/, "")} …`;
}

/** A finding's plain lines and options as the review records them, trimmed. One that is blank is left out, and so are
 * options too few to choose between, a recommended that names none of them, and a reason with no recommended. */
function plainLines(given: PlainLines): PlainLines {
	const lines: PlainLines = {};
	for (const name of ["purpose", "problem", "fix"] as const) {
		const said = given[name]?.trim();
		if (said) lines[name] = said;
	}
	const options = (given.options ?? [])
		.slice(0, MAX_OPTIONS)
		.map((o) => ({ answer: o.answer.trim(), changes: o.changes.trim(), keeps: o.keeps }));
	if (options.length < 2) return lines;
	lines.options = options;
	if (given.recommended === undefined || !options[given.recommended - 1]) return lines;
	lines.recommended = given.recommended;
	const why = given.recommended_why?.trim();
	if (why) lines.recommended_why = capped(why, MAX_WHY_CHARS);
	return lines;
}

/** The submit_review tool. `onReview` receives the review once, when pi calls the tool. */
export function submitReviewTool(onReview: (review: Review) => void): ToolDefinition {
	let submitted = false;
	return defineTool({
		name: "submit_review",
		label: "Submit review",
		description:
			"Submit your review of the pull request and end the review. Call it once, after you have read the " +
			"change and run the checks. Use verdict clean when no finding blocks the merge, and changes " +
			"when at least one finding blocks the merge. Mark each finding blocking or not. Open each finding in plain " +
			"words, in purpose, problem and fix, and give all of its evidence in body.",
		promptSnippet: "submit_review: submit the review's verdict and findings, and end the review",
		parameters: ReviewSchema,
		async execute(_toolCallId, params) {
			if (submitted) {
				return {
					content: [{ type: "text", text: "The review is already submitted. Stop now." }],
					details: undefined,
					isError: true,
					terminate: true,
				};
			}
			const findings = params.findings.map((f) => ({
				path: f.path ?? null,
				line: f.line ?? null,
				...plainLines(f),
				body: f.body,
				blocking: f.blocking ?? true,
			}));
			if (params.verdict === "changes" && !findings.some((f) => f.blocking)) {
				return {
					content: [
						{
							type: "text",
							text: "A changes verdict needs at least one blocking finding. Call submit_review again: with a finding that blocks, or with verdict clean and the follow-ups.",
						},
					],
					details: undefined,
					isError: true,
				};
			}
			submitted = true;
			const previous = (params.previous ?? []).map((p) => ({ id: p.id.trim(), fixed: p.fixed }));
			onReview({ verdict: params.verdict, summary: params.summary, findings, previous });
			return {
				content: [{ type: "text", text: `Review submitted: ${params.verdict}. Stop now.` }],
				details: undefined,
				terminate: true,
			};
		},
	});
}

export interface IssueDraft {
	/** The agent's own short name for the draft, which other drafts' depends_on may name. */
	draft_id: string;
	repo: string;
	title: string;
	body: string;
	labels: string[];
	/** Other drafts' ids, or existing issues as owner/repo#number. */
	depends_on: string[];
}

const DRAFT_ID = "^[a-z0-9][a-z0-9-]{0,39}$";

const IssueDraftSchema = Type.Object({
	draft_id: Type.String({
		pattern: DRAFT_ID,
		description: "Your own short name for this draft: lowercase letters, digits and hyphens. Other drafts name it in depends_on.",
	}),
	repo: Type.String({ minLength: 1, description: "The repository the issue belongs in, as owner/name." }),
	title: Type.String({ minLength: 1, maxLength: 200, description: "The issue's title." }),
	body: Type.String({
		minLength: 1,
		description: "The issue's body in Markdown. It states what to build and its acceptance checks, under '## Acceptance checks'.",
	}),
	labels: Type.Optional(Type.Array(Type.String({ minLength: 1 }), { description: "Labels for the issue, besides the goal's own." })),
	depends_on: Type.Optional(
		Type.Array(Type.String({ minLength: 1 }), {
			description: "What must be done first: other drafts' draft_id, or existing issues as owner/repo#number.",
		}),
	),
});

/**
 * The create_issue tool, for a planning run. `onDraft` receives each draft as it is recorded. Nothing is
 * created on the code host: a draft is a proposal, which the planner turns into an issue after approval.
 */
export function createIssueTool(onDraft: (draft: IssueDraft) => void): ToolDefinition {
	const drafted = new Set<string>();
	return defineTool({
		name: "create_issue",
		label: "Draft an issue",
		description:
			"Propose one issue for the plan. It is recorded as a draft: nothing is created on the code host until an " +
			"operator approves the plan. Give each draft its own draft_id, state its acceptance checks in the body, " +
			"and name what it depends on. Calling it again with the same draft_id replaces that draft.",
		promptSnippet: "create_issue: propose an issue for the plan, with its acceptance checks and what it depends on",
		parameters: IssueDraftSchema,
		async execute(_toolCallId, params) {
			const draft: IssueDraft = {
				draft_id: params.draft_id,
				repo: params.repo.trim(),
				title: params.title.trim(),
				body: params.body,
				labels: [...new Set(params.labels ?? [])],
				depends_on: [...new Set(params.depends_on ?? [])],
			};
			if (draft.depends_on.includes(draft.draft_id)) {
				return {
					content: [{ type: "text", text: `Draft ${draft.draft_id} cannot depend on itself. Call create_issue again.` }],
					details: undefined,
					isError: true,
				};
			}
			const replaced = drafted.has(draft.draft_id);
			drafted.add(draft.draft_id);
			onDraft(draft);
			return {
				content: [{ type: "text", text: `${replaced ? "Replaced" : "Recorded"} draft ${draft.draft_id}: ${JSON.stringify(draft)}` }],
				details: undefined,
			};
		},
	});
}

export interface IssueDecision {
	/** The existing issue's ref, as the task's description gives it. */
	ref: string;
	decision: "keep" | "split" | "leave_out";
	reason: string;
	/** What a kept issue waits on: other issues' refs, or drafts' ids. */
	depends_on: string[];
	/** For a split: the ids of the drafts that replace the issue. */
	replaced_by: string[];
	/** For keep, when the issue lacks them: the commands that prove it done. Left out when none are given. */
	checks?: string[];
	/** For keep, when the issue lacks them: the files or narrowest folders it changes. Left out when none are given. */
	paths?: string[];
}

const IssueDecisionSchema = Type.Object({
	ref: Type.String({ minLength: 1, description: "The issue's ref, exactly as the task shows it." }),
	decision: Type.Union([Type.Literal("keep"), Type.Literal("split"), Type.Literal("leave_out")], {
		description: "keep: it runs as it is. split: the drafts in replaced_by run in its place. leave_out: it is not run for this goal.",
	}),
	reason: Type.String({ minLength: 1, description: "Why, in a sentence an operator will read." }),
	depends_on: Type.Optional(
		Type.Array(Type.String({ minLength: 1 }), {
			description: "For keep: what must be done first, as other issues' refs or drafts' draft_id. Only what the work truly needs. " +
				"For leave_out: the issue it waits on, when it waits on one.",
		}),
	),
	replaced_by: Type.Optional(
		Type.Array(Type.String({ pattern: DRAFT_ID }), { description: "For split: the draft_id of each draft that replaces the issue." }),
	),
	checks: Type.Optional(
		Type.Array(Type.String({ minLength: 1 }), {
			description: "For keep: the commands that prove the issue done, when it states no acceptance checks.",
		}),
	),
	paths: Type.Optional(
		Type.Array(Type.String({ minLength: 1 }), {
			description: "For keep: the files, or the narrowest folders, the issue changes, when it has no Paths line.",
		}),
	),
});

/**
 * The plan_issue tool, for a planning run. `onDecision` receives each decision as it is recorded. Calling it
 * again for the same issue replaces the decision.
 */
export function planIssueTool(onDecision: (decision: IssueDecision) => void): ToolDefinition {
	const decided = new Set<string>();
	return defineTool({
		name: "plan_issue",
		label: "Decide on an issue",
		description:
			"Record your decision on one issue the goal already has: keep it, split it into drafts you wrote with " +
			"create_issue, or leave it out. Give the reason. Call it once for each issue; calling it again for the same " +
			"issue replaces the decision. Nothing changes until an operator approves the plan.",
		promptSnippet: "plan_issue: decide what the plan does with an existing issue (keep, split, leave out), and why",
		parameters: IssueDecisionSchema,
		async execute(_toolCallId, params) {
			const decision: IssueDecision = {
				ref: params.ref.trim(),
				decision: params.decision,
				reason: params.reason.trim(),
				depends_on: [...new Set(params.depends_on ?? [])],
				replaced_by: [...new Set(params.replaced_by ?? [])],
			};
			if (decision.decision === "keep") {
				const clean = (values: string[] | undefined) => [...new Set((values ?? []).map((value) => value.trim()).filter(Boolean))];
				const checks = clean(params.checks);
				const paths = clean(params.paths);
				if (checks.length > 0) decision.checks = checks;
				if (paths.length > 0) decision.paths = paths;
			}
			const refuse = (text: string) => ({ content: [{ type: "text" as const, text }], details: undefined, isError: true });
			if (decision.decision === "split" && decision.replaced_by.length === 0) {
				return refuse(`A split names the drafts that replace ${decision.ref} in replaced_by. Write them with create_issue, then call plan_issue again.`);
			}
			if (decision.depends_on.includes(decision.ref)) {
				return refuse(`${decision.ref} cannot depend on itself. Call plan_issue again.`);
			}
			const replaced = decided.has(decision.ref);
			decided.add(decision.ref);
			onDecision(decision);
			return {
				content: [{ type: "text", text: `${replaced ? "Replaced" : "Recorded"} the decision on ${decision.ref}: ${decision.decision}` }],
				details: undefined,
			};
		},
	});
}

export interface PlanSummary {
	summary: string;
	gaps: string[];
	/** The answers offered for a gap that is a choice: the gap's text, and two to four short answers. */
	choices: { gap: string; options: string[] }[];
	/** What a person does or checks once the work has shipped. It asks nobody anything. */
	notes: string[];
}

/** How many answers a gap or a review's question may offer, and how long a gap's may be: they are buttons. */
const MAX_OPTIONS = 4;
const MAX_OPTION_CHARS = 60;

const PlanSummarySchema = Type.Object({
	summary: Type.String({
		minLength: 1,
		description: "How the plan reaches the goal, in a few sentences an operator reads before approving it.",
	}),
	gaps: Type.Optional(
		Type.Array(Type.String({ minLength: 1 }), {
			description: "What the goal asks for that no task covers, any risk you see, and anything you assumed. One per entry.",
		}),
	),
	choices: Type.Optional(
		Type.Array(
			Type.Object({
				gap: Type.String({ minLength: 1, description: "The gap's text, exactly as in gaps." }),
				options: Type.Array(Type.String({ minLength: 1 }), {
					description:
						"Two to four answers, each a few words an operator would press as a button. The first is what the plan does now.",
				}),
			}),
			{
				description:
					"For a gap that is a choice between a few answers, those answers. Leave a gap out when no short list covers it.",
			},
		),
	),
	notes: Type.Optional(
		Type.Array(Type.String({ minLength: 1 }), {
			description:
				"What a person does or checks once the work has shipped, such as a page to look at. One step per entry. A note asks nothing, so it is never in gaps.",
		}),
	),
});

/** The plan_summary tool, for a planning run. `onSummary` receives the summary; a later call replaces it. */
export function planSummaryTool(onSummary: (summary: PlanSummary) => void): ToolDefinition {
	return defineTool({
		name: "plan_summary",
		label: "Summarize the plan",
		description:
			"Record how the plan reaches the goal and what it leaves uncovered. Call it once, when the plan is complete. " +
			"Calling it again replaces the summary.",
		promptSnippet: "plan_summary: say how the plan reaches the goal, and its gaps, once the plan is complete",
		parameters: PlanSummarySchema,
		async execute(_toolCallId, params) {
			const gaps = [...new Set((params.gaps ?? []).map((g) => g.trim()).filter(Boolean))];
			// Only for a gap the summary has, with at least two answers that differ: one answer is no choice.
			const choices = (params.choices ?? [])
				.map((c) => ({
					gap: c.gap.trim(),
					options: [...new Set(c.options.map((o) => o.trim().slice(0, MAX_OPTION_CHARS)).filter(Boolean))].slice(0, MAX_OPTIONS),
				}))
				.filter((c) => gaps.includes(c.gap) && c.options.length >= 2);
			const notes = [...new Set((params.notes ?? []).map((n) => n.trim()).filter(Boolean))];
			const summary: PlanSummary = { summary: params.summary.trim(), gaps, choices, notes };
			onSummary(summary);
			return { content: [{ type: "text", text: "Recorded the plan's summary." }], details: undefined };
		},
	});
}
