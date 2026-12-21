# Created by Muxxy in run t-6b1864f2e8f2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Whether a ref names an issue in some tracker, read through each adapter's own `parse_ref`."""

from collections.abc import Callable

from meta_harness.trackers import github, jira, own

# The adapters' readers. Each raises ValueError for a ref that is not its own.
_READERS: tuple[Callable[[str], object], ...] = (github.parse_ref, jira.parse_ref, own.parse_ref)
# A tracker's scheme, for a ref written without one.
_PLAIN_SCHEMES = ("github", "jira")


def is_ref(ref: str) -> bool:
    """Whether any adapter reads the ref as its own (jira:VL-12, github:owner/repo#12, mh:i-0123456789ab)."""
    for read in _READERS:
        try:
            read(ref)
        except ValueError:
            continue
        return True
    return False


def full(ref: str) -> str:
    """The ref with its tracker named: a plain owner/repo#12 is GitHub's and a plain VL-12 is Jira's. A ref
    that is already full, or that no tracker reads either way, comes back as given."""
    if is_ref(ref):
        return ref
    for scheme in _PLAIN_SCHEMES:
        if is_ref(f"{scheme}:{ref}"):
            return f"{scheme}:{ref}"
    return ref
