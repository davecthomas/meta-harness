"""Every text a model writes for people goes through the writing pass before anyone reads it: each module that
calls a model sends what it got through the outbound pipeline, or says why no person reads it."""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "meta_harness"
ASKS = re.compile(r"\b(ai|skill_chain)\.ask\(")
CLEANS = re.compile(r"\boutbound\.(prepare|for_tracker|plain)\(")
# The module that asks through ai.ask for its caller and hands the answer back whole. Each caller of it is held to this.
ASKS_FOR_A_CALLER = "skill_chain.py"
# Modules whose model answers no person reads, each with why. The list only shrinks.
NO_PERSON_READS = {
    "ai.py": "the one place a model is called",
    "run_service/writing.py": "it is the writing pass: its answer is the rewrite, checked by the scanner again",
}


def test_every_module_that_calls_a_model_cleans_its_text_for_people():
    asking = {str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if ASKS.search(p.read_text(encoding="utf-8"))}
    asking.remove(ASKS_FOR_A_CALLER)
    skipped = sorted(
        name for name in asking - set(NO_PERSON_READS) if not CLEANS.search((SRC / name).read_text(encoding="utf-8"))
    )
    assert not skipped, (
        f"{', '.join(skipped)} call a model and send nothing through the writing pass. Pass each text a person "
        "reads to outbound.prepare, outbound.for_tracker or outbound.plain, or add the module to NO_PERSON_READS "
        "with why no person reads its answers"
    )
    assert set(NO_PERSON_READS) <= asking | {"ai.py"}, "a module listed here no longer calls a model: take it out"
