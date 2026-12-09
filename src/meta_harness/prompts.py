"""Every prompt Muxxy sends a model, read from one folder (docs/technical-design.md, "Prompts in one folder").

A prompt is a text file in config/prompts, changed by pull request like the code that fills it. Code picks the
prompt and gives the values; the file holds the words:

    prompt = prompts.render("review-v8", repo=repo, title=title, ...)
    prompt.text, prompt.name, prompt.digest

`render` refuses a value the text needs and did not get, and a value the text never uses, so the text and the
code that fills it cannot drift apart. `check_settings` renders every prompt at startup, so a missing or broken
file stops the service with its name.

A prompt is often given a smaller one as a value: a block that is there only sometimes, or a line for each item.
Given the Prompt itself, not its text, the larger prompt's digest covers the smaller one's file, so a change to
either changes the name@digest the call records. Text built from several prompts is `joined`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import Path
from string import Template
from collections.abc import Iterable
from typing import TypeVar

from meta_harness import errors

FOLDER = Path(__file__).resolve().parents[2] / "config" / "prompts"
SUFFIX = ".txt"


class PromptError(errors.Fault):
    """A prompt's text and the code that fills it disagree, or the prompt is not in the folder."""


@dataclass(frozen=True)
class Prompt:
    """A filled prompt: the text a model is sent, the prompt's name, and a digest of its file and of every prompt
    given to it as a value, which says which text a call used. Text `joined` from several prompts has no name of
    its own: `parts` names the prompts in it."""

    name: str
    text: str
    digest: str
    parts: tuple[str, ...] = ()

    @property
    def used(self) -> str:
        """Which prompt and which text of it a call used, as its cost record keeps it: name@digest."""
        return f"{self.name}@{self.digest}"

    @property
    def uses(self) -> tuple[str, ...]:
        """The prompts in this text, each as name@digest: the prompt itself, or for joined text, each in it."""
        return (self.used,) if self.name else self.parts

    def __str__(self) -> str:
        """Its words, as an f-string or str() reads it."""
        return self.text

    def __bool__(self) -> bool:
        """True when it has words, as a str is: `given or default` picks the default for an empty prompt."""
        return bool(self.text)

    def __add__(self, other: str | Prompt) -> Prompt:
        """The text with more after it. Text code adds keeps the prompt as it is; another prompt joins it."""
        if isinstance(other, Prompt):
            return joined("", [self, other])
        return replace(self, text=self.text + other)

    def __radd__(self, other: str) -> Prompt:
        """The text with code's text before it, the prompt kept as it is."""
        return replace(self, text=other + self.text)


# A value a prompt is given: code's own text, or a prompt.
Piece = str | Prompt


def text_of(piece: Piece) -> str:
    """The words of a value, whichever it is."""
    return piece.text if isinstance(piece, Prompt) else piece


def joined(separator: str, pieces: Iterable[Piece]) -> Prompt:
    """Several pieces of text as one value for a prompt, keeping which prompts went into it."""
    given = list(pieces)
    uses = tuple(dict.fromkeys(use for piece in given if isinstance(piece, Prompt) for use in piece.uses))
    return Prompt(name="", text=separator.join(text_of(piece) for piece in given), digest="", parts=uses)


# A prompt as text, or as prompts.render returned it.
Text = TypeVar("Text", str, Prompt)


def then(prompt: Text, more: Piece) -> Text:
    """The prompt with a block after it, a blank line between, or as it is when the block is empty. A rendered
    prompt keeps its name. Its digest takes in a block that is a prompt; code's text, the charter and the writing
    rules, each a file of its own, leave it as it was."""
    if not text_of(more):
        return prompt
    if isinstance(prompt, Prompt):
        added = list(more.uses) if isinstance(more, Prompt) else []
        text = f"{prompt.text}\n\n{text_of(more)}"
        if not prompt.name:
            return replace(prompt, text=text, parts=tuple(dict.fromkeys([*prompt.parts, *added])))
        return replace(prompt, text=text, digest=digest(prompt.digest, added) if added else prompt.digest)
    return f"{prompt}\n\n{text_of(more)}"


def one_of(name: str, read: tuple[str, ...] | frozenset[str]) -> str:
    """A name a prompt gives the model that the code reads back, such as an action's: refused when the code no
    longer reads it, so a prompt never asks for an answer its parser drops.

    Raises:
        PromptError: The code reads no such name.
    """
    if name not in read:
        raise PromptError(f"a prompt names {name!r}, which the code that reads the answer does not know")
    return name


def path(name: str) -> Path:
    """Where the prompt's file is."""
    return FOLDER / f"{name}{SUFFIX}"


def exists(name: str) -> bool:
    """Whether the folder holds a prompt of that name."""
    return bool(name) and "/" not in name and path(name).is_file()


def source(name: str) -> str:
    """The prompt's file as written, with its placeholders.

    Raises:
        PromptError: No prompt of that name is in the folder.
    """
    if not exists(name):
        raise PromptError(f"There is no prompt {name}. Add {name}{SUFFIX} to config/prompts, or name one it holds.")
    return path(name).read_text(encoding="utf-8")


def needs(name: str) -> frozenset[str]:
    """The values the prompt's text uses."""
    return frozenset(Template(source(name)).get_identifiers())


def render(name: str, /, **values: Piece) -> Prompt:
    """The prompt filled with the values, which must be exactly the ones its text uses. A value that is a prompt
    puts its text in, and its digest into this prompt's.

    Raises:
        PromptError: No prompt of that name is in the folder, or the values are not the ones its text uses.
    """
    text = source(name)
    template = Template(text)
    used = set(template.get_identifiers())
    missing, unused = sorted(used - values.keys()), sorted(values.keys() - used)
    if missing or unused:
        said = "; ".join(
            part
            for part in (
                f"it uses {', '.join(missing)}, which the code did not give" if missing else "",
                f"the code gave {', '.join(unused)}, which it never uses" if unused else "",
            )
            if part
        )
        raise PromptError(f"The prompt {name} and its code disagree: {said}. Change one to match the other.")
    inside = sorted({use for value in values.values() if isinstance(value, Prompt) for use in value.uses})
    filled = template.substitute({key: text_of(value) for key, value in values.items()}).strip()
    return Prompt(name=name, text=filled, digest=digest(text, inside))


def digest(text: str, inside: list[str] | None = None) -> str:
    """A short digest of a prompt's file and of the prompts put into it, each as name@digest: equal for equal
    text. A prompt given none keeps its file's digest."""
    covered = text + "".join(f"\n{use}" for use in inside or [])
    return hashlib.sha256(covered.encode("utf-8")).hexdigest()[:16]


def names() -> list[str]:
    """Every prompt in the folder."""
    return sorted(p.stem for p in FOLDER.glob(f"*{SUFFIX}"))


def check_settings() -> None:
    """Raises RuntimeError when the folder is missing or a prompt in it is empty or cannot be filled, naming
    the file to fix."""
    if not FOLDER.is_dir():
        raise RuntimeError(f"There is no prompts folder at {FOLDER}. Restore config/prompts")
    for name in names():
        try:
            text = source(name)
            template = Template(text)
            if not text.strip():
                raise ValueError("it is empty")
            if not template.is_valid():
                raise ValueError("a $ in it is neither a value's name nor written $$")
            render(name, **{value: "x" for value in template.get_identifiers()})
        except (OSError, ValueError, PromptError) as err:
            raise RuntimeError(f"config/prompts/{name}{SUFFIX} cannot be used: {err}. Fix the file") from err
