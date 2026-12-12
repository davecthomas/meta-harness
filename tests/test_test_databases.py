"""Two test runs on one machine never share a test database (tests/conftest.py, _test_database_url).

Many tests empty a shared table or read every row of one, so each run needs databases of its own. Test
databases were named by xdist worker alone. Two checkouts that ran at once against one local Postgres used the
same databases, and one run's cleanup failed the other's tests. An explicit MH_TEST_DATABASE_URL put every worker
of a `-n` run in one database.
"""

import os
from pathlib import Path
from urllib.parse import urlsplit

import conftest

BASE = "postgresql://mh:mh@localhost:5432/mh"
# Postgres keeps the first 63 bytes of a longer name, so two longer names could meet in one database.
LONGEST = 63


def _name(url: str) -> str:
    return urlsplit(url).path.lstrip("/")


def test_two_checkouts_get_two_databases():
    for worker in ("", "gw0"):
        one = conftest._test_database_url(BASE, root=Path("/work/one"), worker=worker)
        two = conftest._test_database_url(BASE, root=Path("/work/two"), worker=worker)
        assert _name(one) != _name(two)
        assert _name(one).startswith("mh_test_") and _name(two).startswith("mh_test_")


def test_a_checkout_keeps_its_databases_between_runs():
    first = conftest._test_database_url(BASE, root=Path("/work/one"), worker="gw0")
    again = conftest._test_database_url(BASE, root=Path("/work/one"), worker="gw0")
    assert first == again


def test_two_workers_of_one_checkout_get_two_databases():
    gw0 = conftest._test_database_url(BASE, root=Path("/work/one"), worker="gw0")
    gw1 = conftest._test_database_url(BASE, root=Path("/work/one"), worker="gw1")
    alone = conftest._test_database_url(BASE, root=Path("/work/one"))
    assert len({_name(gw0), _name(gw1), _name(alone)}) == 3


def test_a_test_database_is_on_the_server_the_base_names():
    url = urlsplit(conftest._test_database_url(BASE, root=Path("/work/one"), worker="gw0"))
    assert (url.scheme, url.netloc) == ("postgresql", "mh:mh@localhost:5432")


def test_an_explicit_database_gets_the_workers_suffix():
    explicit = "postgresql://me@db:5433/mine?sslmode=disable"
    url = conftest._test_database_url(BASE, explicit=explicit, root=Path("/work/one"), worker="gw3")
    assert url == "postgresql://me@db:5433/mine_gw3?sslmode=disable"


def test_an_explicit_database_in_a_run_without_workers_is_used_as_it_is():
    explicit = "postgresql://me@db:5433/mine"
    assert conftest._test_database_url(BASE, explicit=explicit, root=Path("/work/one")) == explicit


def test_a_test_database_name_fits_in_postgres():
    deep = Path("/" + "/".join(["a-very-long-folder-name"] * 20))
    url = conftest._test_database_url(BASE, root=deep, worker="gw255")
    assert len(_name(url).encode()) <= LONGEST


def test_this_run_uses_a_database_of_its_own_checkout():
    if os.environ.get("MH_TEST_DATABASE_URL"):
        return  # the run named its own database
    worker = os.environ.get("PYTEST_XDIST_WORKER", "")
    expected = conftest._test_database_url(BASE, root=conftest.ROOT, worker=worker)
    assert _name(conftest.TEST_DATABASE_URL) == _name(expected)
