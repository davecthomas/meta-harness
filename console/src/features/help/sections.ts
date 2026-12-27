// Created by Muxxy in run t-c461d50d343e:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

// Help's sections: each has a page of its own at /help/<slug>, made of the topics it names. The menu reads this list too.
// The three opening topics (why, first-principles, how-it-works) stay on /help and are in no section.

export interface Section {
  name: string;
  slug: string;
  // The slugs of its topics (topics.ts), in the order the page shows them.
  topics: string[];
  // The menu group the section sits in. A group has no page.
  group?: string;
}

const SYSADMINS = "For sysadmins";

export const SECTIONS: Section[] = [
  { name: "Get started", slug: "get-started", topics: ["set-up", "settings", "github-admins"] },
  { name: "Create a goal", slug: "create-a-goal", topics: ["new-goal"] },
  { name: "Plans and approvals", slug: "plans-and-approvals", topics: ["autonomy", "plans"] },
  { name: "Issues", slug: "issues", topics: ["issues"] },
  { name: "Follow the work", slug: "follow-the-work", topics: ["follow-work", "goal-tabs"] },
  { name: "Reviews and merging", slug: "reviews-and-merging", topics: ["reviews"] },
  { name: "When something goes wrong", slug: "when-something-goes-wrong", topics: ["stuck-tasks"] },
  { name: "Talk and Agent Chat", slug: "talk-and-agent-chat", topics: ["talk", "agent-chat"] },
  { name: "Budgets and spending", slug: "budgets-and-spending", topics: ["spend-limits"] },
  { name: "Repos and performance", slug: "repos-and-performance", topics: ["repos", "performance"] },
  { name: "For Muxxy devs", slug: "for-muxxy-devs", topics: ["muxxy-devs"] },
  { name: "Setup and users", slug: "setup-and-users", topics: ["sysadmin-set-up", "sysadmin-users", "sysadmin-trust"], group: SYSADMINS },
  { name: "Models and configuration", slug: "models-and-configuration", topics: ["sysadmin-models", "sysadmin-configuration"], group: SYSADMINS },
  { name: "Health and logs", slug: "health-and-logs", topics: ["sysadmin-health", "sysadmin-operations"], group: SYSADMINS },
];

// The topics that stay on /help itself.
export const OPENING = ["why", "first-principles", "how-it-works"];

// The section that holds a topic.
export const sectionOf = (topic: string): Section | undefined => SECTIONS.find((s) => s.topics.includes(topic));
