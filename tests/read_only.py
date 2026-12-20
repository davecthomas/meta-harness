"""What the tests of goals a role may read but not change share (tests/planner/test_read_only_goals.py,
tests/tasks/test_read_only_tasks.py): a person in a role, the words a reader is refused with, and a request for every
write route of an app."""

import re
import uuid
from typing import Any

from meta_harness import db

# What a reader is told when they send a change, and who makes a change to a goal Muxxy runs on itself.
READ_ONLY = "You can read this goal, but you cannot"
SYSADMIN_DOES_IT = "Only a sysadmin can do that. Ask a sysadmin."


def person(role: str) -> str:
    """A console user who may sign in, in this role: admin, muxxy_dev or user."""
    email = f"{role.replace('_', '-')}-{uuid.uuid4().hex[:6]}@example.com"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, muxxy_dev, status, invited_by) "
            "VALUES (%s, %s, %s, 'active', 'test')",
            (email, "admin" if role == "admin" else "user", role == "muxxy_dev"),
        )
    return email


# Path parts that name what a route acts on: a goal, a task or an issue.
NAMES = ("{goal_id}", "{task_id}", "{ref}", "{id}")
# What fills each other path part of a write route: an id no route finds, since the goal's check comes first.
OTHER_PART = re.compile(r"\{[^}]+\}")


def example(schema: dict[str, Any], parts: dict[str, Any]) -> Any:
    """The smallest value a JSON schema takes, from an OpenAPI answer's schemas (parts), for a body a route
    accepts as far as its model goes."""
    if "$ref" in schema:
        return example(parts[schema["$ref"].rsplit("/", 1)[1]], parts)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "default" in schema and schema["default"] is not None:
        return schema["default"]
    for key in ("anyOf", "oneOf"):
        if key in schema:
            options = [s for s in schema[key] if s.get("type") != "null"]
            return example(options[0], parts) if options else None
    if "allOf" in schema:
        return example(schema["allOf"][0], parts)
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        props = schema.get("properties", {})
        return {name: example(props[name], parts) for name in schema.get("required", []) if name in props}
    if kind == "array":
        least = int(schema.get("minItems", 0))
        return [example(schema.get("items", {}), parts) for _ in range(least)]
    if kind == "string":
        # A pattern of a few words, such as ^(paths|testable_outcome)$, takes its first.
        if words := re.fullmatch(r"\^\(([\w|]+)\)\$", schema.get("pattern", "")):
            return words.group(1).split("|")[0]
        if schema.get("format") == "date-time":
            return "2026-01-01T00:00:00Z"
        if schema.get("format") == "date":
            return "2026-01-01"
        return "x" * max(int(schema.get("minLength", 1)), 1)
    if kind == "integer":
        return int(schema.get("minimum", schema.get("exclusiveMinimum", 0) + 1))
    if kind == "number":
        return float(schema.get("minimum", schema.get("exclusiveMinimum", 0) + 1))
    if kind == "boolean":
        return False
    return None


def url(path: str, given: dict[str, str]) -> str:
    """The path with what each part names: the reader's goal, its task and its issue, and "1" for any other."""
    for name, value in given.items():
        path = path.replace(name, value)
    return OTHER_PART.sub("1", path)
