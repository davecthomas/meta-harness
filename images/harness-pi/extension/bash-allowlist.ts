/**
 * The bash allowlist: a harness profile's `bash_allow` names the commands pi's bash tool may run.
 *
 * The harness server loads this as an inline pi extension. Its `tool_call`
 * handler reads each bash command before pi runs it, splits it into simple
 * commands where bash would, and refuses the call when any of them starts with
 * a program the profile does not name. It reads quotes, backslashes, comments
 * and heredocs as bash does, so a `|` or `;` inside quotes splits nothing. A
 * command it cannot read is refused, with why. pi gets the refusal as the
 * tool's error result and can try another command.
 *
 * The allowlist keeps a run to the tools its task needs. It is not the
 * security boundary: an allowed `python` can do anything a shell can. The
 * per-run sandbox is the boundary. Command and process substitution, `$(...)`,
 * backticks and `<(...)`, are refused outright, because the program they run
 * is hidden from this check.
 */

import { type ExtensionAPI, isToolCallEventType } from "@earendil-works/pi-coding-agent";

/** Programs that only change how the next word runs. The check skips them and reads that word. */
const PREFIX_WORDS = new Set(["env", "time", "nice", "timeout", "command"]);
/** Words that open or close a group of commands where a program could be. The program is the word after. */
const GROUP_WORDS = new Set(["{", "}", "!"]);

const ASSIGNMENT = /^[A-Za-z_][A-Za-z0-9_]*\+?=/;
const SUBSTITUTION_REASON =
	"Command and process substitution ($(...), backticks, <(...)) is not allowed. Run each command on its own.";

/** A command the filter cannot read, or one that runs a program it cannot see. */
class Unreadable extends Error {}

/** One word as bash reads it: its text without quotes, whether any of it was quoted, and the part of it before
 * the first quote, which says whether it sets a variable. */
interface Word {
	text: string;
	quoted: boolean;
	plain: string;
}

/**
 * The simple commands of a bash command line, each as its words. Separators (`;`, `&`, `&&`, `||`, `|`, `|&`,
 * newlines, `(` and `)`) split only outside quotes. Redirections and their targets are left out.
 *
 * @throws Unreadable for a quote or heredoc with no end, and for substitution wherever bash would run it.
 */
function commandsIn(line: string): Word[][] {
	const commands: Word[][] = [];
	let words: Word[] = [];
	let text = "";
	let quoted = false;
	let plain = "";
	let inWord = false;
	// Marks the start of quoted text in the word being read.
	const quote = () => {
		if (!quoted) plain = text;
		quoted = inWord = true;
	};
	// Heredocs whose bodies start at the next newline: their end word, whether it was quoted, and whether "<<-".
	const heredocs: { end: string; quoted: boolean; tabs: boolean }[] = [];
	// Set after a redirection operator: the next word is its target, not part of the command.
	let target = false;
	let wantHeredoc: { tabs: boolean } | null = null;

	const endWord = () => {
		if (!inWord) return;
		const word = { text, quoted, plain: quoted ? plain : text };
		if (wantHeredoc) {
			heredocs.push({ end: text, quoted, tabs: wantHeredoc.tabs });
			wantHeredoc = null;
		} else if (target) target = false;
		else words.push(word);
		text = "";
		quoted = false;
		inWord = false;
	};
	const endCommand = () => {
		endWord();
		if (wantHeredoc || target) throw new Unreadable("a redirection with nothing after it");
		if (words.length) commands.push(words);
		words = [];
	};

	let i = 0;
	const at = (n = 0) => line[i + n] ?? "";
	while (i < line.length) {
		const c = at();
		if (c === "\\") {
			// A backslash keeps the next character, and a backslash before a newline joins the lines.
			if (at(1) === "\n") i += 2;
			else {
				quote();
				text += at(1);
				i += 2;
			}
			continue;
		}
		if (c === "'") {
			const end = line.indexOf("'", i + 1);
			if (end < 0) throw new Unreadable("a ' with no closing quote");
			quote();
			text += line.slice(i + 1, end);
			i = end + 1;
			continue;
		}
		if (c === '"') {
			quote();
			i += 1;
			for (;;) {
				if (i >= line.length) throw new Unreadable('a " with no closing quote');
				const d = at();
				if (d === '"') break;
				if (d === "\\" && "$`\"\\\n".includes(at(1))) {
					text += at(1);
					i += 2;
					continue;
				}
				if (d === "`" || (d === "$" && at(1) === "(")) throw new Unreadable(SUBSTITUTION_REASON);
				text += d;
				i += 1;
			}
			i += 1;
			continue;
		}
		if (c === "`" || (c === "$" && at(1) === "(") || ((c === "<" || c === ">") && at(1) === "(")) {
			throw new Unreadable(SUBSTITUTION_REASON);
		}
		if (c === "#" && !inWord) {
			// A comment runs to the end of the line.
			while (i < line.length && at() !== "\n") i += 1;
			continue;
		}
		if (c === "\n") {
			endCommand();
			i += 1;
			for (const doc of heredocs.splice(0)) i = heredocEnd(line, i, doc);
			continue;
		}
		if (c === " " || c === "\t") {
			endWord();
			i += 1;
			continue;
		}
		if (c === "<" || c === ">" || (c === "&" && at(1) === ">")) {
			// A number just before a redirection names a file descriptor, as in 2>&1.
			if (inWord && /^\d+$/.test(text) && !quoted) {
				text = "";
				inWord = false;
			} else endWord();
			if (line.startsWith("<<<", i)) {
				i += 3;
				target = true;
			} else if (line.startsWith("<<", i)) {
				const tabs = at(2) === "-";
				i += tabs ? 3 : 2;
				wantHeredoc = { tabs };
			} else {
				const op = /^(&>>|&>|>>|>&|<&|<>|>\||>|<)/.exec(line.slice(i))![0];
				i += op.length;
				// >&2, <&0 and >&- name a descriptor, which is no word of the command.
				const dup = op.endsWith("&") ? /^(\d+|-)/.exec(line.slice(i)) : null;
				if (dup) i += dup[0].length;
				else target = true;
			}
			continue;
		}
		const op = /^(&&|\|\||\|&|;;|[;&|()])/.exec(line.slice(i));
		if (op) {
			endCommand();
			i += op[0].length;
			continue;
		}
		text += c;
		inWord = true;
		i += 1;
	}
	endCommand();
	if (heredocs.length) throw new Unreadable(`a heredoc whose end word, ${heredocs[0]!.end}, never comes`);
	return commands;
}

/** Where the line goes on after a heredoc's body, which starts at `from`. An end word with no quotes lets bash
 * run substitution in the body, so that is refused. */
function heredocEnd(line: string, from: number, doc: { end: string; quoted: boolean; tabs: boolean }): number {
	let i = from;
	while (i <= line.length) {
		const next = line.indexOf("\n", i);
		const stop = next < 0 ? line.length : next;
		const text = line.slice(i, stop);
		if ((doc.tabs ? text.replace(/^\t+/, "") : text) === doc.end) return Math.min(stop + 1, line.length);
		if (!doc.quoted && /\$\(|`/.test(text)) throw new Unreadable(SUBSTITUTION_REASON);
		if (next < 0) break;
		i = next + 1;
	}
	throw new Unreadable(`a heredoc whose end word, ${doc.end}, never comes`);
}

/** The program each simple command in a bash command line runs, in order.
 *
 * @throws Error when the line cannot be read, saying why.
 */
export function programsIn(command: string): string[] {
	const programs: string[] = [];
	for (const words of commandsIn(command)) {
		let index = 0;
		while (index < words.length) {
			const { text, quoted, plain } = words[index]!;
			if ((!quoted && GROUP_WORDS.has(text)) || ASSIGNMENT.test(plain)) {
				index += 1;
				continue;
			}
			if (PREFIX_WORDS.has(text)) {
				index += 1;
				// `timeout 30 cmd`: skip the duration too.
				if (text === "timeout" && /^\d/.test(words[index]?.text ?? "")) index += 1;
				continue;
			}
			// A path such as ./scripts/x.sh or /usr/bin/git names its program by its last part.
			programs.push(text.split("/").pop() || text);
			break;
		}
	}
	return programs;
}

/** Why the command is refused, or undefined when every program in it is on the allowlist. */
export function refusal(command: string, allow: readonly string[]): string | undefined {
	let programs: string[];
	try {
		programs = programsIn(command);
	} catch (err) {
		if (!(err instanceof Unreadable)) throw err;
		if (err.message === SUBSTITUTION_REASON) return SUBSTITUTION_REASON;
		return `This command could not be read: it has ${err.message}. Close it, or write the text to a file and pass the file.`;
	}
	const allowed = new Set(allow);
	const refused = programs.filter((program) => !allowed.has(program));
	if (refused.length === 0) return undefined;
	return `This run's harness profile does not allow ${[...new Set(refused)].join(", ")}. Allowed: ${[...allowed].sort().join(", ")}.`;
}

/** The inline pi extension: refuses bash calls outside `allow`. */
export function bashAllowlist(allow: readonly string[]) {
	return (pi: ExtensionAPI) => {
		pi.on("tool_call", (event) => {
			if (!isToolCallEventType("bash", event)) return undefined;
			const reason = refusal(event.input.command, allow);
			return reason ? { block: true, reason } : undefined;
		});
	};
}
