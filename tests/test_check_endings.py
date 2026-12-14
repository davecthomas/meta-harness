"""The code host says how a check ended, and nothing else reads a conclusion (docs/technical-design.md, GitHub).

`CheckRun.ended` is passed, failed or stopped, and a stopped check carries why (`stop`, `reason`, `limit_seconds`).
The GitHub adapter reads them from GitHub's conclusion and what GitHub wrote on the job. When nine files read the
conclusion themselves, they disagreed about a canceled check: one counted it as no failure, another sent a fix run.
"""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
# A read of a check's conclusion: an attribute, a key, or a list of conclusions kept by name.
READS_CONCLUSION = re.compile(
    r"\.conclusion\b|\[\s*[\"']conclusion[\"']\s*\]|\.get\(\s*[\"']conclusion[\"']|CONCLUSIONS"
)


def _outside_the_code_host() -> dict[str, str]:
    return {
        str(path.relative_to(SRC)): path.read_text()
        for path in SRC.rglob("*.py")
        if not path.relative_to(SRC).as_posix().startswith("code_hosts/")
    }


def test_no_file_outside_the_code_host_reads_a_conclusion() -> None:
    reading = sorted(name for name, text in _outside_the_code_host().items() if READS_CONCLUSION.search(text))
    assert not reading, (
        f"{', '.join(reading)} read a check's conclusion. Read how it ended from CheckRun.ended (passed, failed or "
        "stopped) and why a stopped one stopped from CheckRun.stop, or the same fields of check_details"
    )


def test_the_scan_finds_each_way_of_reading_one() -> None:
    for text in ('run.conclusion == "failure"', 'check["conclusion"]', "c.get('conclusion')", "PASSING_CONCLUSIONS"):
        assert READS_CONCLUSION.search(text), text
    assert not READS_CONCLUSION.search("run.ended == code_hosts.FAILED")
