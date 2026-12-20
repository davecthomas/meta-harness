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

// Read again when one comes due: the event that says so reaches its person alone.
const NOTICES = read<Notices>("/v1/me/notices", { on: ["notices"] }, (r: unknown) => ({ notices: listed<Notice>(r, "notices") }));

export const celebrateApi = {
  notices: () => NOTICES,
  // Marks one notice seen, on every device: the answer is the notices still due.
  markSeen: (key: string) =>
    send<Notices>(
      "/v1/me/notices/seen",
      { method: "POST", body: JSON.stringify({ key }) },
      { shows: shows(NOTICES, (answer: Notices) => answer) },
      (r: unknown) => ({ notices: listed<Notice>(r, "notices") }),
    ),
};
