// The Advanced tab's settings, in sections, as the service declares them (config/advanced.py SETTINGS): each one's
// key, its field's name, what its info tip says, and its type. Their defaults and ranges come from the service
// (GET /v1/config), so no number is written here. tests/config/test_advanced.py fails when a key, a name or a
// section differs from the service's. Each setting is one line that starts with its key and name, which that test
// reads.

export type AdvancedType =
  | "amount"
  | "whole_dollars"
  | "whole_number"
  | "days"
  | "percent"
  | "seconds"
  | "switch"
  | "text"
  | "label"
  | "sizes"
  | "readers";

export interface AdvancedSetting {
  key: string;
  // The field's name, which every message that names the setting uses too.
  label: string;
  // What the info tip beside the name says: what the setting does and the range it takes.
  tip: string;
  type: AdvancedType;
  // For a size setting: the type of each size's value.
  each?: AdvancedType;
  // What follows a number, such as "per task".
  per?: string;
}

export interface AdvancedSection {
  key: string;
  title: string;
  settings: AdvancedSetting[];
}

export const ADVANCED_SECTIONS: AdvancedSection[] = [
  {
    key: "spending", title: "Spending",
    settings: [
      { key: "max_usd_by_size", label: "Task spend limit by size", type: "sizes", each: "amount", per: "per task", tip: "What a task of each size may spend, unless its issue names a spend limit. A size left empty takes Task spend limit with no size. None may pass the most one task may spend, on Task policy." },
      { key: "default_task_usd", label: "Task spend limit with no size", type: "amount", per: "per task", tip: "What a task may spend when neither its issue nor its size sets a limit. Muxxy holds it to the most one task may spend." },
    ],
  },
];

// The sizes of an issue, as the service serves them with a size setting; these when it serves none.
export const ISSUE_SIZES = ["small", "medium", "large"];

// Where `/config?kind=advanced&field=<key>` lands: the setting's row.
export function advancedRowId(key: string): string {
  return `advanced-${key}`;
}
