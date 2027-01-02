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
    store._bucket = Bucket()
    return store


class Bucket:
    """Cloud Storage has no emulator here, so this stands in for the few calls used."""

    def __init__(self):
        self.held = {}

    def blob(self, name):
        from types import SimpleNamespace

        from google.api_core.exceptions import NotFound

        def take(act):
            if name not in self.held:
                raise NotFound(name)
            return act(name)

        return SimpleNamespace(
            upload_from_string=lambda data, content_type: self.held.update({name: data}),
            download_as_bytes=lambda: take(self.held.get),
            delete=lambda: take(self.held.pop),
        )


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


def test_items_and_files_round_trip(store):
    store.save_item("clients", "c1", {"id": "c1", "owner": "me", "name": "Acme"})
    store.update_item("clients", "c1", {"name": "Acme Corp."})
    store.update_item("clients", "gone", {"name": "Nobody"})
    assert store.get_item("clients", "c1")["name"] == "Acme Corp." and store.get_item("clients", "gone") is None
    assert [item["id"] for item in store.list_items("clients", "me")] == ["c1"]
    assert store.list_items("clients", "you") == [] and store.list_items("matters", "me") == []
    store.delete_item("clients", "c1")
    assert store.get_item("clients", "c1") is None
    store.save_file("f1", b"%PDF")
    assert store.get_file("f1") == b"%PDF"
    store.delete_file("f1")
    store.delete_file("f1")
    assert store.get_file("f1") is None


def test_questions_are_leased_like_checks(store):
    store.save_item("questions", "q", {"id": "q", "owner": "me", "sources": [{"passages": [{"text": "a"}]}]})
    assert store.lease("q", 60, "questions") and not store.lease("q", 60, "questions")
    store.release("q", "questions")
    assert store.lease("q", 60, "questions")
    store.delete_item("questions", "q")
    assert not store.lease("q", 60, "questions")
    store.release("q", "questions")
    assert store.get_item("questions", "q") is None
