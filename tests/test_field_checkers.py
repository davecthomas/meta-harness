"""Reusing FastAPI's field checkers between the apps of a test run (tests/conftest.py, _reuse_field_checkers) gives no
field another field's limits or default."""

from collections.abc import Callable
from typing import Annotated, Literal

import pytest
from fastapi import FastAPI, Query
from fastapi.testclient import TestClient


@pytest.fixture
def client() -> TestClient:
    """An app whose routes take fields that are alike but for one thing."""
    app = FastAPI()

    @app.get("/up-to-ten")
    def up_to_ten(limit: Annotated[int, Query(ge=1, le=10)] = 5) -> int:
        return limit

    @app.get("/up-to-hundred")
    def up_to_hundred(limit: Annotated[int, Query(ge=1, le=100)] = 5) -> int:
        return limit

    @app.get("/number-first")
    def number_first(at: Annotated[Literal[1, "a"], Query()]) -> str:
        return str(at)

    @app.get("/letter-first")
    def letter_first(at: Annotated[Literal["a", 1], Query()]) -> str:
        return str(at)

    def made_by(default: Callable[[], list[str]]) -> Callable[..., list[str]]:
        def route(names: Annotated[list[str], Query(default_factory=default)]) -> list[str]:
            return names

        return route

    app.get("/first")(made_by(lambda: ["first"]))
    app.get("/second")(made_by(lambda: ["second"]))
    return TestClient(app)


def test_two_fields_that_differ_in_a_limit_each_hold_their_own(client: TestClient) -> None:
    for path, most in (("/up-to-ten", 10), ("/up-to-hundred", 100)):
        assert client.get(path).json() == 5
        assert client.get(path, params={"limit": most}).json() == most
        refused = client.get(path, params={"limit": most + 1})
        assert refused.status_code == 422
        assert refused.json()["detail"][0]["ctx"] == {"le": most}


def test_two_types_that_are_equal_but_for_their_order_each_list_their_own(client: TestClient) -> None:
    for path, listed in (("/number-first", "1 or 'a'"), ("/letter-first", "'a' or 1")):
        refused = client.get(path, params={"at": "b"})
        assert refused.json()["detail"][0]["msg"] == f"Input should be {listed}"


def test_two_fields_that_differ_in_how_a_default_is_made_each_give_their_own(client: TestClient) -> None:
    for name in ("first", "second"):
        assert client.get(f"/{name}").json() == [name]
        assert client.get(f"/{name}", params={"names": "given"}).json() == ["given"]
