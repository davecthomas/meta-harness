"""Reusing FastAPI's field checkers between the apps of a test run (tests/conftest.py, _reuse_field_checkers) gives no
field another field's limits or default."""

from collections.abc import Callable
from typing import Annotated, Literal

import pytest
from fastapi import Body, FastAPI, Query
from fastapi.testclient import TestClient
from pydantic import AfterValidator
from pydantic.errors import PydanticUserError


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


def test_two_fields_checked_by_classes_of_one_name_each_use_their_own() -> None:
    app = FastAPI()

    def held_to(most: int) -> Callable[..., int]:
        class Check(int):
            def __new__(cls, given: int) -> "Check":
                return super().__new__(cls, min(given, most))

        def route(limit: Annotated[int, AfterValidator(Check), Query()]) -> int:
            return limit

        return route

    app.get("/one")(held_to(1))
    app.get("/hundred")(held_to(100))
    asked = TestClient(app)
    assert [asked.get(path, params={"limit": 500}).json() for path in ("/one", "/hundred")] == [1, 100]


def test_a_name_that_only_the_test_setup_knows_is_not_found_for_a_field() -> None:
    """`Path` is imported by tests/conftest.py and not here, so the real app could not read this field either."""
    app = FastAPI()

    @app.post("/files")
    def files(names: Annotated[list["Path"], Body()]) -> int:  # noqa: F821  # pyright: ignore[reportUndefinedVariable]
        return len(names)

    with pytest.raises(PydanticUserError, match="Path"):
        TestClient(app).post("/files", json=["a"])


def test_a_second_app_uses_the_checkers_the_first_one_built() -> None:
    """Fails when FastAPI builds them another way, so an upgrade that makes the tests slow again is seen."""

    def checker() -> object:
        app = FastAPI()

        @app.get("/")
        def route(limit: Annotated[int, Query(ge=1, le=10)]) -> int:
            return limit

        return app.routes[-1].dependant.query_params[0]._type_adapter  # type: ignore[attr-defined]

    assert checker() is checker()
