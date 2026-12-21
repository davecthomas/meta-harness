import { listed, read, send, shows } from "../../client";

// One notice for the signed-in person, as the planner serves it (planner/notices.py): the line that names it,
// the label of its link and where the link goes (a console path, or a page outside it), and whether the console
// celebrates it. A milestone, such as a first merged pull request, is celebrated.
export interface Notice {
  key: string;
  kind: string;
  says: string;
  label: string;
  link: string;
  celebrate: boolean;
  due_at: string;
}

export interface Notices {
  notices: Notice[];
}

// A sample of each milestone, for a sysadmin's preview from the View as strip: the line the planner serves for it
// (planner/notices.py KINDS, which tests/planner/test_notice_lines.py holds these to), with a sample label and no
// link. A preview sends nothing, so no notice is marked seen.
export const SAMPLES: { name: string; notice: Notice }[] = [
  {
    name: "First pull request merged",
    notice: { key: "sample:first_merge", kind: "first_merge", says: "Your first pull request on Muxxy merged:", label: "Sample pull request", link: "", celebrate: true, due_at: "" },
  },
  {
    name: "First goal met",
    notice: { key: "sample:first_goal_met", kind: "first_goal_met", says: "You met your first goal on Muxxy:", label: "Sample goal", link: "", celebrate: true, due_at: "" },
  },
  {
    name: "Trusted Muxxy dev",
    notice: { key: "sample:trusted", kind: "trusted", says: "You are a trusted Muxxy dev. Your changes to Muxxy now merge on their own at YOLO.", label: "Your trust level", link: "", celebrate: true, due_at: "" },
  },
];

// Read again when one comes due: the event that says so reaches its person alone.
const NOTICES = read<Notices>("/v1/me/notices", { on: ["notices"] }, (r: unknown) => ({ notices: listed<Notice>(r, "notices") }));

export const celebrateApi = {
  notices: () => NOTICES,
  // Marks one notice seen, on every device: the answer is the notices still due.
  markNoticeSeen: (key: string) =>
    send<Notices>(
      "/v1/me/notices/seen",
      { method: "POST", body: JSON.stringify({ key }) },
      { shows: shows(NOTICES, (answer: Notices) => answer) },
      (r: unknown) => ({ notices: listed<Notice>(r, "notices") }),
    ),
};
