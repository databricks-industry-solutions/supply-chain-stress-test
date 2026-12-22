from types import SimpleNamespace

import pytest

from frontend_application.utils.chat_database import resolve_lakebase_endpoint

BRANCH = "projects/p/branches/production"


def fake_client(*hosts):
    endpoints = [SimpleNamespace(name=f"{BRANCH}/endpoints/ep{i}",
                                 status=SimpleNamespace(hosts=SimpleNamespace(host=h)))
                 for i, h in enumerate(hosts)]
    return SimpleNamespace(postgres=SimpleNamespace(list_endpoints=lambda parent: iter(endpoints)))


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("LAKEBASE_ENDPOINT", "LAKEBASE_RESOURCE", "PGHOST"):
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def test_explicit_endpoint_wins(clean_env):
    clean_env.setenv("LAKEBASE_ENDPOINT", f"{BRANCH}/endpoints/primary")
    assert resolve_lakebase_endpoint(fake_client()) == f"{BRANCH}/endpoints/primary"


def test_endpoint_found_by_host_from_database_resource(clean_env):
    clean_env.setenv("LAKEBASE_RESOURCE", f"{BRANCH}/databases/db")
    clean_env.setenv("PGHOST", "host-b")
    assert resolve_lakebase_endpoint(fake_client("host-a", "host-b")) == f"{BRANCH}/endpoints/ep1"


def test_missing_resource_is_an_error(clean_env):
    with pytest.raises(RuntimeError):
        resolve_lakebase_endpoint(fake_client("h"))
