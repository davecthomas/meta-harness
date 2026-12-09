import { MultiSelect, Stack, Text, TextInput } from "@mantine/core";
import { ErrorAlert } from "../../components/ui";
import { useData } from "../../data";
import { adminApi, type ConsoleUser } from "./api";

// Whose costs the sysadmin's Costs page shows: the picked registered users', or all users' when none is picked. The list is
// the console's users (GET /v1/admin/users), so a user whose work has cost nothing yet is there too. A removed user's
// past work still cost money, so they are listed after the others.

// A user as the picker names them: their first name and email, or the email alone before Google gave a name.
export function userLabel(user: Pick<ConsoleUser, "email" | "first_name">): string {
  return user.first_name ? `${user.first_name} (${user.email})` : user.email;
}

// The costs no person's email names (costs/api.py): the System health goals Muxxy starts are the sysadmin's, and
// the rest, such as a deploy's smoke task, are Muxxy's own. Each is picked beside the users.
const SHARED: Record<string, string> = { sysadmin: "Sysadmin", muxxy: "Muxxy" };
const known = (users: ConsoleUser[], email: string) => email in SHARED || users.some((u) => u.email === email);

// Whose costs a title names: the users' first names, or the email of one Google gave no name, or "all users".
export function whose(picked: string[], users: ConsoleUser[] | undefined): string {
  if (picked.length === 0) return "all users";
  const names = picked.map((email) => SHARED[email] ?? (users?.find((u) => u.email === email)?.first_name || email));
  return names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

// The picker's groups: the users who can sign in, the sysadmin's work and Muxxy's own, then the removed users. A picked email the list no
// longer holds is kept as a choice of its own, so the page still says whose costs it shows.
export function userChoices(users: ConsoleUser[], picked: string[]) {
  const byLabel = (a: ConsoleUser, b: ConsoleUser) => userLabel(a).localeCompare(userLabel(b));
  const current = users.filter((u) => u.status !== "deprovisioned").sort(byLabel);
  const removed = users.filter((u) => u.status === "deprovisioned").sort(byLabel);
  const groups = [
    { group: "Users", items: current.map((u) => ({ value: u.email, label: userLabel(u) })) },
    { group: "Muxxy", items: Object.entries(SHARED).map(([value, label]) => ({ value, label })) },
    { group: "Removed users", items: removed.map((u) => ({ value: u.email, label: userLabel(u) })) },
  ].filter((g) => g.items.length > 0);
  const other = picked.filter((email) => !known(users, email));
  if (other.length > 0) groups.push({ group: "Other", items: other.map((email) => ({ value: email, label: email })) });
  return groups;
}

export function CostUser({ value, onChange, width }: { value: string[]; onChange: (emails: string[]) => void; width: number | string }) {
  const users = useData("admin-users", adminApi.users);
  if (users.error && !users.data) {
    return (
      <Stack gap={4} w={width}>
        <ErrorAlert
          error={`Could not read the users: ${users.error}`}
          remedy={<Text size="xs">Type the users&apos; emails below, separated by commas, to see their costs. The list comes back when the page reloads.</Text>}
        />
        <TextInput
          size="xs"
          aria-label="Users"
          placeholder="All users"
          defaultValue={value.join(", ")}
          onBlur={(e) => onChange(e.currentTarget.value.split(",").map((s) => s.trim()).filter(Boolean))}
        />
      </Stack>
    );
  }
  const unknown = value.filter((email) => users.data && !known(users.data, email));
  return (
    <MultiSelect
      size="xs"
      w={width}
      aria-label="Users"
      placeholder={value.length ? undefined : "All users"}
      searchable
      clearable
      nothingFoundMessage="No user by that name"
      // The list is as wide as its longest name, so no email is cut, and the picked users stay on one line, so the
      // box keeps the height of the controls beside it: the chart's title names them all.
      comboboxProps={{ width: "max-content", position: "bottom-start" }}
      styles={{ pillsList: { flexWrap: "nowrap", overflow: "hidden" } }}
      data={userChoices(users.data ?? [], value)}
      value={value}
      onChange={onChange}
      error={unknown.length ? `Not a user now: ${unknown.join(", ")}` : undefined}
    />
  );
}
