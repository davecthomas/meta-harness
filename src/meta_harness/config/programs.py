# Created by the meta-harness in run t-8c664bfa94b0:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""The programs a harness image has, for a harness profile's bash allowlist to pick from.

A profile's `bash_allow` names the programs pi's bash tool may run (images/harness-pi/extension/bash-allowlist.ts
reads the first word of each simple command, a path by its last part). A name the image lacks allows nothing,
so the allowlist is picked from what the image has: every executable file on the image's PATH, and bash's
builtins (cd, echo, test), which the bash tool runs with no file behind them.

The list is read from the image itself, as a run sees it: a container of the image, with no network, no
capabilities and the sandbox's uid, runs a shell that lists them. Images are built on the machine and never
pulled, so the container is started with `--pull never`. The list is kept per image id: an unchanged image is
read once, and a rebuilt one is read again.

On the VM the planner runs as a user with no access to Docker (VL-14400), so it reads the list from a file.
mh-images.service, which builds the images and may use Docker, writes one file per image after each build
(`python -m meta_harness.config.programs`) into MH_IMAGE_PROGRAMS_DIR, and `listed` reads from there when that
is set. With it unset, as on a developer's machine, `listed` reads the image through Docker itself.
"""

import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from meta_harness import display, fallback, retrying
from meta_harness.config import images
from meta_harness import errors
from meta_harness import environment

log = logging.getLogger("meta_harness.config.programs")

# Every executable file on PATH, by its name, then bash's builtins when the image has bash.
LIST_SCRIPT = """IFS=:
for d in $PATH; do
  for f in "$d"/*; do
    [ -f "$f" ] && [ -x "$f" ] && printf '%s\\n' "${f##*/}"
  done
done
if command -v bash >/dev/null 2>&1; then bash -c 'compgen -b'; fi
exit 0
"""

# A docker call is local, but the daemon can be busy or restarting: a few quick tries, then a reason.
POLICY = retrying.Policy(attempts=3, base_seconds=0.5, cap_seconds=2.0, deadline_seconds=30.0)
TIMEOUT_SECONDS = 20.0

# Named so tests can take the waiting out.
_sleep = time.sleep

# The programs of each image read so far, by image id.
_by_id: dict[str, list[str]] = {}


class ProgramsUnreadable(errors.OutsideError):
    """The image's programs cannot be listed: it is not one the deployment builds, it is not built on this
    machine, or docker cannot run it."""


class _Missing(Exception):
    """docker answered that the image does not exist: trying again cannot help."""


def _docker(*args: str) -> tuple[int, str, str]:
    """Runs one docker command: its exit code, stdout and stderr."""
    try:
        done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
    except FileNotFoundError as err:
        raise ProgramsUnreadable("the docker command is not installed on this machine") from err
    except subprocess.TimeoutExpired:
        return 124, "", f"docker {args[0]} did not finish within {display.duration(TIMEOUT_SECONDS)}"
    return done.returncode, done.stdout, done.stderr


def _tried(what: str, *args: str) -> str:
    """The stdout of a docker command, tried again with backoff when it fails, since a busy or restarting
    daemon is transient. An image docker says does not exist is not tried again."""
    started = time.monotonic()
    attempt = 0
    while True:
        attempt += 1
        code, out, err = _docker(*args)
        if code == 0:
            if attempt > 1:
                log.info("%s succeeded on try %d", what, attempt)
            return out
        why = (err.strip().splitlines() or [f"exit code {code}"])[-1]
        if "no such image" in err.lower() or "unable to find image" in err.lower():
            raise _Missing(why)
        wait = retrying.backoff(POLICY, attempt)
        if attempt >= POLICY.attempts or time.monotonic() - started + wait >= POLICY.deadline_seconds:
            log.error("%s failed after %d tries: %s", what, attempt, why, extra={"problem": "outside"})
            raise ProgramsUnreadable(f"{what} failed: {why}")
        log.warning(
            "%s: %s; try %d of %d failed, trying again in %.1fs",
            what,
            why,
            attempt,
            POLICY.attempts,
            wait,
            extra={"problem": "outside"},
        )
        _sleep(wait)


def _parse(out: str) -> list[str]:
    """The program names in the listing, each once, sorted; a name with a space could never be a command's
    first word, so it is left out."""
    return sorted(
        {line.strip() for line in out.splitlines() if line.strip() and not any(c.isspace() for c in line.strip())}
    )


SETTING = "MH_IMAGE_PROGRAMS_DIR"


def directory() -> Path | None:
    """Where the image builder writes each image's programs, from MH_IMAGE_PROGRAMS_DIR: None when it is not
    set, and the image is then read through Docker. A value that is not an absolute path counts as not set,
    with the fallback recorded (meta_harness.fallback): the planner calls this at startup."""
    raw = environment.by_name(SETTING, "").strip()
    if not raw:
        return None
    if not Path(raw).is_absolute():
        return fallback.defaulted(SETTING, raw, None, "an absolute path to a directory")
    return Path(raw)


def _file(folder: Path, image: str) -> Path:
    """The file that holds an image's programs: the image's name with every other character as `_`."""
    return folder / (re.sub(r"[^A-Za-z0-9.-]", "_", image) + ".json")


def _from_file(folder: Path, image: str) -> list[str]:
    """The programs the image builder wrote for the image."""
    path = _file(folder, image)
    fix = (
        "It is written when the image is built: run `sudo systemctl restart mh-images` on the main server, then reload"
    )
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
        programs = held["programs"] if held.get("image") == image else None
    except FileNotFoundError as err:
        raise ProgramsUnreadable(f"the list of programs of {image} is not written yet ({path}). {fix}") from err
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as err:
        raise ProgramsUnreadable(f"the list of programs of {image} cannot be read ({path}: {err}). {fix}") from err
    if not isinstance(programs, list) or not programs or not all(isinstance(p, str) for p in programs):
        raise ProgramsUnreadable(f"the list of programs of {image} in {path} is empty or not a list. {fix}")
    return programs


def write(folder: Path) -> list[Path]:
    """Reads every image the deployment builds through Docker and writes its programs into folder, one file per
    image, each replaced in one step so a reader never sees half of one. Returns the files written.

    Raises:
        ProgramsUnreadable: An image cannot be listed or read, or a file cannot be written.
    """
    try:
        names = [i["name"] for i in images.built()]
    except images.ImagesUnreadable as err:
        raise ProgramsUnreadable(str(err)) from err
    written = []
    for name in names:
        programs = _read(name)
        path = _file(folder, name)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            partial = path.with_suffix(".json.new")
            partial.write_text(json.dumps({"image": name, "programs": programs}), encoding="utf-8")
            partial.chmod(0o644)
            partial.replace(path)
        except OSError as err:
            raise ProgramsUnreadable(f"could not write the programs of {name} to {path}: {err}") from err
        written.append(path)
    return written


def listed(image: str | None = None) -> dict[str, object]:
    """The programs a harness image has, for a profile's bash allowlist: {image, programs}. image is a name the
    deployment builds (meta_harness.config.images); empty is the default image, which a profile with no image
    runs. They come from the image builder's file when MH_IMAGE_PROGRAMS_DIR is set, else from Docker.

    Raises:
        ProgramsUnreadable: The image is not one the deployment builds, is not built here, or cannot be run.
    """
    image = (image or "").strip() or images.DEFAULT_IMAGE
    try:
        built = [i["name"] for i in images.built()]
    except images.ImagesUnreadable as err:
        raise ProgramsUnreadable(str(err)) from err
    if image not in built:
        raise ProgramsUnreadable(f"the deployment builds no harness image named {image}, so it has no programs to list")
    folder = directory()
    if folder is not None:
        return {"image": image, "programs": _from_file(folder, image)}
    return {"image": image, "programs": _read(image)}


def _read(image: str) -> list[str]:
    """The programs of an image built on this machine, read through Docker and kept per image id."""
    try:
        image_id = _tried(f"docker image inspect {image}", "image", "inspect", "--format", "{{.Id}}", image).strip()
    except _Missing as err:
        raise ProgramsUnreadable(f"the harness image {image} is not built on this machine yet: {err}") from err
    if image_id not in _by_id:
        try:
            out = _tried(
                f"listing the programs of {image}",
                "run", "--rm", "--pull", "never", "--network", "none",
                "--user", f"{os.getuid()}:{os.getgid()}",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--entrypoint", "sh", image, "-c", LIST_SCRIPT,
            )  # fmt: skip
        except _Missing as err:
            raise ProgramsUnreadable(f"the harness image {image} is not built on this machine yet: {err}") from err
        programs = _parse(out)
        if not programs:
            raise ProgramsUnreadable(f"the harness image {image} lists no programs on its PATH")
        _by_id[image_id] = programs
    return _by_id[image_id]


def main() -> int:
    """What mh-images.service runs after a build: writes every built image's programs into
    MH_IMAGE_PROGRAMS_DIR. Exits 1, saying why and what to do, when that is not set or an image cannot be read."""
    logging.basicConfig(level=logging.INFO)
    folder = directory()
    if folder is None:
        print(f"{SETTING} is not set to an absolute path: set it in the environment file, then run this again")
        return 1
    try:
        for path in write(folder):
            print(f"wrote {path}")
    except ProgramsUnreadable as err:
        print(f"{err}. Fix that, then run `sudo systemctl restart mh-images`")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
