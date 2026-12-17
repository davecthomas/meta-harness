"""System health's label is spelled in one place, health/settings.py: filing, the Health page's calls and the
console read it from there (docs/specs/system-health-label-watch.md, "One constant for the label")."""

from pathlib import Path

import pytest

from meta_harness.health import settings

pytestmark = pytest.mark.console_source

ROOT = Path(__file__).resolve().parents[2]


def test_no_file_but_the_settings_spells_the_label() -> None:
    owner = Path(settings.__file__).resolve()
    code = [*(ROOT / "src").rglob("*.py"), *(ROOT / "console" / "src").rglob("*.ts*"), *(ROOT / "config").rglob("*")]
    spelled = [
        str(path.relative_to(ROOT))
        for path in code
        if path.is_file() and path.resolve() != owner and settings.LABEL in path.read_text(errors="ignore")
    ]
    assert spelled == [], "read the label from health/settings.py's LABEL"
