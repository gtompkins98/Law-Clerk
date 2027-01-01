import os

import pytest

from lawclerk.store import CloudStore, SqliteStore


def cloud(tmp_path):
    """Runs only when the Firestore emulator is up. See README.md."""
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST is not set.")
    from google.auth.credentials import AnonymousCredentials
    from google.cloud import firestore

    store = CloudStore.__new__(CloudStore)
    store._firestore = firestore
    store._db = firestore.Client(project="demo-law-clerk", credentials=AnonymousCredentials())
    return store


@pytest.fixture(params=[lambda path: SqliteStore(path / "x.db"), cloud], ids=["sqlite", "firestore"])
def store(request, tmp_path):
    store = request.param(tmp_path)
    yield store
    store.delete_check("one")


def test_checks_round_trip(store):
    authorities = [{"n": n, "uses": [{"diff": [{"side": "same", "text": "a"}]}]} for n in range(45)]
    store.create_check("one", {"owner": "me", "created": "2026"}, authorities)
    assert [a["n"] for a in store.authorities("one")] == list(range(45))
    store.save_authority("one", 3, {"n": 99})
    store.update_check("one", {"status": "done"})
    assert store.authorities("one")[3] == {"n": 99}
    assert store.get_check("one")["status"] == "done"
    assert [check["id"] for check in store.list_checks("me")] == ["one"]
    assert store.list_checks("you") == []


def test_only_one_lease_at_a_time(store):
    store.create_check("one", {"owner": "me", "created": "2026"}, [])
    assert store.lease("one", 60)
    assert not store.lease("one", 60)
    store.release("one")
    assert store.lease("one", 60)


def test_deleting_removes_authorities_and_later_writes_do_nothing(store):
    store.create_check("one", {"owner": "me", "created": "2026"}, [{"n": 1}])
    store.delete_check("one")
    store.update_check("one", {"status": "done"})
    assert store.get_check("one") is None and store.authorities("one") == []
    assert not store.lease("one", 60)


def test_removed_keys_are_gone(store):
    store.save_user("me", {"keys": {"a": "1", "b": "2"}, "model": "m"})
    store.save_user("me", {"keys": {"a": "1"}})
    assert store.get_user("me") == {"keys": {"a": "1"}, "model": "m"}
