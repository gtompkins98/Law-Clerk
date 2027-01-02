"""Where data lives: Firestore and Cloud Storage in production, SQLite on your own machine.

Uploaded documents are files: in the bucket in production, in a folder on your own machine.
Records are plain dictionaries. Each authority in a check is its own record, because one
Firestore document can hold at most 1 MiB.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Protocol

Record = dict[str, Any]


class Store(Protocol):
    def get_user(self, user: str) -> Record: ...
    def save_user(self, user: str, fields: Record) -> None: ...
    def create_check(self, check_id: str, check: Record, authorities: list[Record]) -> None: ...
    def get_check(self, check_id: str) -> Record | None: ...
    def list_checks(self, user: str) -> list[Record]: ...
    def update_check(self, check_id: str, fields: Record) -> None: ...
    def delete_check(self, check_id: str) -> None: ...
    def authorities(self, check_id: str) -> list[Record]: ...
    def save_authority(self, check_id: str, number: int, authority: Record) -> None: ...
    def lease(self, item_id: str, seconds: float, kind: str = "checks") -> bool:
        """Claim a check, or a question, so that two open tabs do not work on it at once."""
        ...

    def release(self, item_id: str, kind: str = "checks") -> None: ...
    # Clients, matters, tasks, documents and questions. The kind is the name of the collection.
    def save_item(self, kind: str, item_id: str, item: Record) -> None: ...
    def get_item(self, kind: str, item_id: str) -> Record | None: ...
    def list_items(self, kind: str, user: str) -> list[Record]: ...
    def update_item(self, kind: str, item_id: str, fields: Record) -> None: ...
    def delete_item(self, kind: str, item_id: str) -> None: ...
    def save_file(self, file_id: str, data: bytes) -> None: ...
    def get_file(self, file_id: str) -> bytes | None: ...
    def delete_file(self, file_id: str) -> None: ...
    def cache_get(self, name: str) -> Any | None: ...
    def cache_put(self, name: str, value: Any) -> None: ...


class SqliteStore:
    def __init__(self, path: str | Path):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.RLock()
        self._files = Path(path).parent / "documents"
        with self._lock, self._db:
            self._db.execute("CREATE TABLE IF NOT EXISTS records (key TEXT PRIMARY KEY, value TEXT NOT NULL)")

    def _get(self, key: str) -> Any | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM records WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _put(self, key: str, value: Any) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO records VALUES (?, ?)", (key, json.dumps(value)))

    def _under(self, prefix: str) -> list[Any]:
        with self._lock:
            rows = self._db.execute(
                "SELECT value FROM records WHERE key >= ? AND key < ? ORDER BY key", (prefix, prefix + "\uffff")
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def get_user(self, user: str) -> Record:
        return self._get(f"user/{user}") or {}

    def save_user(self, user: str, fields: Record) -> None:
        with self._lock:
            self._put(f"user/{user}", self.get_user(user) | fields)

    def create_check(self, check_id: str, check: Record, authorities: list[Record]) -> None:
        for number, authority in enumerate(authorities):
            self.save_authority(check_id, number, authority)
        self._put(f"check/{check_id}", check | {"id": check_id})

    def get_check(self, check_id: str) -> Record | None:
        return self._get(f"check/{check_id}")

    def list_checks(self, user: str) -> list[Record]:
        mine = [check for check in self._under("check/") if check["owner"] == user]
        return sorted(mine, key=lambda check: check["created"], reverse=True)

    def update_check(self, check_id: str, fields: Record) -> None:
        with self._lock:
            check = self.get_check(check_id)
            if check is not None:
                self._put(f"check/{check_id}", check | fields)

    def delete_check(self, check_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM records WHERE key = ?", (f"check/{check_id}",))
            self._db.execute("DELETE FROM records WHERE key LIKE ?", (f"authority/{check_id}/%",))

    def authorities(self, check_id: str) -> list[Record]:
        return self._under(f"authority/{check_id}/")

    def save_authority(self, check_id: str, number: int, authority: Record) -> None:
        self._put(f"authority/{check_id}/{number:05}", authority)

    def lease(self, item_id: str, seconds: float, kind: str = "checks") -> bool:
        with self._lock:
            item = self.get_check(item_id) if kind == "checks" else self.get_item(kind, item_id)
            if item is None or item.get("lease", 0) > time.time():
                return False
            self._set_lease(kind, item_id, time.time() + seconds)
            return True

    def _set_lease(self, kind: str, item_id: str, until: float) -> None:
        if kind == "checks":
            self.update_check(item_id, {"lease": until})
        else:
            self.update_item(kind, item_id, {"lease": until})

    def release(self, item_id: str, kind: str = "checks") -> None:
        self._set_lease(kind, item_id, 0)

    def save_item(self, kind: str, item_id: str, item: Record) -> None:
        self._put(f"{kind}/{item_id}", item)

    def get_item(self, kind: str, item_id: str) -> Record | None:
        return self._get(f"{kind}/{item_id}")

    def list_items(self, kind: str, user: str) -> list[Record]:
        return [item for item in self._under(f"{kind}/") if item["owner"] == user]

    def update_item(self, kind: str, item_id: str, fields: Record) -> None:
        with self._lock:
            item = self.get_item(kind, item_id)
            if item is not None:
                self.save_item(kind, item_id, item | fields)

    def delete_item(self, kind: str, item_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM records WHERE key = ?", (f"{kind}/{item_id}",))

    def save_file(self, file_id: str, data: bytes) -> None:
        self._files.mkdir(mode=0o700, exist_ok=True)
        (self._files / file_id).write_bytes(data)

    def get_file(self, file_id: str) -> bytes | None:
        try:
            return (self._files / file_id).read_bytes()
        except FileNotFoundError:
            return None

    def delete_file(self, file_id: str) -> None:
        (self._files / file_id).unlink(missing_ok=True)

    def cache_get(self, name: str) -> Any | None:
        return self._get(f"cache/{name}")

    def cache_put(self, name: str, value: Any) -> None:
        self._put(f"cache/{name}", value)


class CloudStore:
    """Firestore for records, Cloud Storage for documents and the shared cache of public court opinions."""

    def __init__(self, project: str | None, bucket: str, database: str = "(default)"):
        from google.cloud import firestore, storage  # type: ignore[attr-defined]

        self._firestore = firestore
        self._db = firestore.Client(project=project, database=database)
        self._bucket = storage.Client(project=project).bucket(bucket)

    def _user(self, user: str) -> Any:
        return self._db.collection("users").document(user)

    def _check(self, check_id: str) -> Any:
        return self._db.collection("checks").document(check_id)

    def get_user(self, user: str) -> Record:
        return self._user(user).get().to_dict() or {}

    def save_user(self, user: str, fields: Record) -> None:
        # Merging by field name replaces each named field whole, so a removed key is gone.
        self._user(user).set(fields, merge=list(fields))

    def create_check(self, check_id: str, check: Record, authorities: list[Record]) -> None:
        # A batch raises an error if any record is refused, so none can go missing quietly.
        for start in range(0, len(authorities), 20):
            batch = self._db.batch()
            for number, authority in enumerate(authorities[start : start + 20], start):
                batch.set(self._check(check_id).collection("authorities").document(f"{number:05}"), authority)
            batch.commit()
        # The check goes last, so a half-written one is never listed.
        self._check(check_id).set(check | {"id": check_id})

    def get_check(self, check_id: str) -> Record | None:
        return self._check(check_id).get().to_dict()

    def list_checks(self, user: str) -> list[Record]:
        query = self._db.collection("checks").where(filter=self._firestore.FieldFilter("owner", "==", user))
        found = [snapshot.to_dict() or {} for snapshot in query.stream()]
        return sorted(found, key=lambda check: check["created"], reverse=True)

    def update_check(self, check_id: str, fields: Record) -> None:
        from google.api_core.exceptions import NotFound

        try:
            self._check(check_id).update(fields)
        except NotFound:
            pass  # deleted while it was being worked on

    def delete_check(self, check_id: str) -> None:
        self._db.recursive_delete(self._check(check_id))

    def authorities(self, check_id: str) -> list[Record]:
        documents = self._check(check_id).collection("authorities").order_by("__name__").stream()
        return [snapshot.to_dict() for snapshot in documents]

    def save_authority(self, check_id: str, number: int, authority: Record) -> None:
        self._check(check_id).collection("authorities").document(f"{number:05}").set(authority)

    def lease(self, item_id: str, seconds: float, kind: str = "checks") -> bool:
        reference = self._db.collection(kind).document(item_id)

        @self._firestore.transactional
        def claim(transaction: Any) -> bool:
            check = reference.get(transaction=transaction).to_dict()
            if check is None or check.get("lease", 0) > time.time():
                return False
            transaction.update(reference, {"lease": time.time() + seconds})
            return True

        return bool(claim(self._db.transaction()))

    def release(self, item_id: str, kind: str = "checks") -> None:
        self.update_item(kind, item_id, {"lease": 0})

    def save_item(self, kind: str, item_id: str, item: Record) -> None:
        self._db.collection(kind).document(item_id).set(item)

    def get_item(self, kind: str, item_id: str) -> Record | None:
        return self._db.collection(kind).document(item_id).get().to_dict()

    def list_items(self, kind: str, user: str) -> list[Record]:
        query = self._db.collection(kind).where(filter=self._firestore.FieldFilter("owner", "==", user))
        return [snapshot.to_dict() or {} for snapshot in query.stream()]

    def update_item(self, kind: str, item_id: str, fields: Record) -> None:
        from google.api_core.exceptions import NotFound

        try:
            self._db.collection(kind).document(item_id).update(fields)
        except NotFound:
            pass  # deleted in the meantime

    def delete_item(self, kind: str, item_id: str) -> None:
        self._db.collection(kind).document(item_id).delete()

    def save_file(self, file_id: str, data: bytes) -> None:
        self._bucket.blob(f"documents/{file_id}").upload_from_string(data, content_type="application/octet-stream")

    def get_file(self, file_id: str) -> bytes | None:
        from google.api_core.exceptions import NotFound

        try:
            return bytes(self._bucket.blob(f"documents/{file_id}").download_as_bytes())
        except NotFound:
            return None

    def delete_file(self, file_id: str) -> None:
        from google.api_core.exceptions import NotFound

        try:
            self._bucket.blob(f"documents/{file_id}").delete()
        except NotFound:
            pass

    def cache_get(self, name: str) -> Any | None:
        from google.api_core.exceptions import NotFound

        try:
            return json.loads(self._bucket.blob(f"cache/{name}.json").download_as_bytes())
        except NotFound:
            return None

    def cache_put(self, name: str, value: Any) -> None:
        self._bucket.blob(f"cache/{name}.json").upload_from_string(json.dumps(value), content_type="application/json")
