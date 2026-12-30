"""Where the meta-harness run service finds its configuration and keeps local runs.

REPO_ROOT is the checkout this package runs from. The environment overrides
each path (HARNESS_PROFILES, AI_MODELS_CONFIG, RUNS_DIR), as a deployed
service does.
"""

import subprocess
from pathlib import Path

from meta_harness import environment

REPO_ROOT = Path(__file__).resolve().parents[3]


def deployed_commit() -> str | None:
    """MH_COMMIT, which the release stack sets to the deployed commit, else the local checkout's HEAD."""
    if commit := environment.MH_COMMIT():
        return commit
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None
