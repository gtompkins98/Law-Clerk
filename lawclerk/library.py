"""Clients, their matters, the tasks in each matter, and the documents in each task.

A document with no matter is "unfiled", and one in a matter can have no task yet. Documents kept before
there were tasks have no "task" field, which means the same. A document can be in several places: "matter" and
"task" are the first, and "also" lists any others. A name the app made up is marked default_name, and only
such names and blank details are ever filled in by AI, so nothing a person typed is replaced.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

from .details import squash
from .store import Record, Store

Place = tuple[str, str]  # a matter and a task in it; either can be empty

DETAILS = ("court", "case_number", "area")


def places_of(document: Record) -> list[Place]:
    first = (document["matter"], document.get("task", ""))
    return [first, *((place["matter"], place["task"]) for place in document.get("also", []))]


class Library:
    def __init__(self, store: Store, user: str):
        self.store = store
        self.user = user

    # --- Finding things -----------------------------------------------------------------

    def get(self, kind: str, item_id: str) -> Record | None:
        """The item, or None if it does not exist or belongs to someone else."""
        item = self.store.get_item(kind, item_id)
        return item if item and item["owner"] == self.user else None

    def clients(self) -> list[Record]:
        return sorted(self.store.list_items("clients", self.user), key=lambda c: c["name"].casefold())

    def matters(self, client: str | None = None) -> list[Record]:
        found = self.store.list_items("matters", self.user)
        return sorted((m for m in found if client is None or m["client"] == client), key=lambda m: m["name"].casefold())

    def tasks(self, matter: str | None = None) -> list[Record]:
        found = self.store.list_items("tasks", self.user)
        return sorted((t for t in found if matter is None or t["matter"] == matter), key=lambda t: t["name"].casefold())

    def documents(self, matter: str | None = None) -> list[Record]:
        found = self.store.list_items("documents", self.user)
        return sorted(
            (d for d in found if matter is None or any(m == matter for m, _ in places_of(d))),
            key=lambda d: d["created"],
            reverse=True,
        )

    def checks(self, document: str) -> list[Record]:
        return [check for check in self.store.list_checks(self.user) if check.get("document") == document]

    def questions(self, matter: str | None = None, thread: str | None = None) -> list[Record]:
        """Oldest first. A question and its follow-ups share a thread, named by the first one's id."""
        found = self.store.list_items("questions", self.user)
        return sorted(
            (q for q in found if matter in (None, q["matter"]) and thread in (None, q["thread"])),
            key=lambda q: q["created"],
        )

    def ai_allowed(self, matter_id: str) -> bool:
        if not matter_id:
            return True
        matter = self.get("matters", matter_id)
        return bool(matter and matter["ai"])

    def ai_allowed_for(self, document: Record) -> bool:
        """One matter set to no AI is enough to keep a document from AI, whatever other matters it is in."""
        return not document.get("no_ai") and all(self.ai_allowed(matter) for matter, _ in places_of(document))

    # --- Adding and changing ------------------------------------------------------------

    def _add(self, kind: str, fields: Record) -> Record:
        item = fields | {"id": secrets.token_urlsafe(12), "owner": self.user, "created": datetime.now(UTC).isoformat()}
        self.store.save_item(kind, item["id"], item)
        return item

    @staticmethod
    def _name(wanted: str, usual: str, taken: list[Record]) -> Record:
        if wanted:
            return {"name": wanted, "default_name": False}
        names = {item["name"] for item in taken}
        number = 1
        while (name := usual if number == 1 else f"{usual} {number}") in names:
            number += 1
        return {"name": name, "default_name": True}

    def add_client(self, name: str = "") -> Record:
        return self._add("clients", self._name(name, "New client", self.clients()) | {"ai_filled": {}})

    def add_matter(self, client: str, name: str = "") -> Record:
        blank = dict.fromkeys(DETAILS, "") | {"client": client, "ai": True, "ai_filled": {}, "note": ""}
        return self._add("matters", self._name(name, "New matter", self.matters(client)) | blank)

    def add_task(self, matter: str, name: str = "") -> Record:
        return self._add("tasks", self._name(name, "New task", self.tasks(matter)) | {"matter": matter})

    def add_question(self, fields: Record, thread: str = "") -> Record:
        item = fields | {"id": secrets.token_urlsafe(12), "owner": self.user, "created": datetime.now(UTC).isoformat()}
        item["thread"] = thread or item["id"]
        self.store.save_item("questions", item["id"], item)
        return item

    def add_document(self, matter: str, filename: str, data: bytes, task: str = "") -> Record:
        document: Record = {
            "id": secrets.token_urlsafe(12),
            "owner": self.user,
            "created": datetime.now(UTC).isoformat(),
            "matter": matter,
            "task": task,
            "title": filename,
            "size": len(data),
        }
        # The file goes first, so that a listed document always has one.
        self.store.save_file(document["id"], data)
        self.store.save_item("documents", document["id"], document)
        return document

    def set_places(self, document: Record, places: list[Place], **fields: bool) -> None:
        # In a matter, "no task" means only that it has none there yet.
        sorted_in = {matter for matter, task in places if task}
        kept = [p for p in dict.fromkeys(places) if p[1] or p[0] not in sorted_in]
        if len(kept) > 1:
            kept = [p for p in kept if p[0]]  # nor is it unfiled
        (matter, task), *others = kept
        also = [{"matter": m, "task": t} for m, t in others]
        self.store.update_item("documents", document["id"], {"matter": matter, "task": task, "also": also} | fields)

    def move(self, document: Record, source: Place, target: Place) -> None:
        fields = {"no_ai": False} if source[0] != target[0] and not document.get("also") else {}
        self.set_places(document, [target if p == source else p for p in places_of(document)], **fields)

    def leave(self, document: Record, gone: list[Place]) -> bool:
        """Take a document out of some of its places. False if it has no others, and then nothing changes.

        If it came from a matter set to no AI, it stays that way, so taking it out never loosens the setting.
        """
        rest = [p for p in places_of(document) if p not in gone]
        if not rest:
            return False
        self.set_places(document, rest, no_ai=not self.ai_allowed_for(document))
        return True

    def rename_client(self, client: Record, name: str) -> None:
        self.store.update_item("clients", client["id"], self._renamed(client, name, "New client", self.clients()))

    def rename_task(self, task: Record, name: str) -> None:
        self.store.update_item("tasks", task["id"], self._renamed(task, name, "New task", self.tasks(task["matter"])))

    def change_matter(self, matter: Record, fields: Record) -> None:
        name = self._renamed(matter, fields["name"], "New matter", self.matters(fields["client"]))
        self.store.update_item("matters", matter["id"], fields | name | {"note": ""})
        # The client is shown with these details, so saving them covers its name too.
        self.store.update_item("clients", fields["client"], {"ai_filled": {}})

    def _renamed(self, item: Record, name: str, usual: str, taken: list[Record]) -> Record:
        """Saving also says that the person has looked at what the AI filled in."""
        if name == item["name"]:
            return {"name": name, "default_name": item["default_name"], "ai_filled": {}}
        return self._name(name, usual, [other for other in taken if other["id"] != item["id"]]) | {"ai_filled": {}}

    # --- Filling in from a document -----------------------------------------------------

    def unfilled(self, matter: Record) -> bool:
        """Is there anything for the AI to fill in?"""
        client = self.get("clients", matter["client"])
        return bool(
            matter["default_name"] or not all(matter[name] for name in DETAILS) or (client and client["default_name"])
        )

    def fill(self, matter_id: str, details: dict[str, str], source: str) -> Record | None:
        """Fill in what is still blank. Reads the matter afresh, because a person may have just changed it."""
        matter = self.get("matters", matter_id)
        if matter is None:
            return None
        fields: Record = {name: details[name] for name in DETAILS if details.get(name) and not matter[name]}
        if matter["default_name"] and details.get("matter"):
            fields |= {"name": details["matter"]}
        marks = matter["ai_filled"] | dict.fromkeys(fields, source)
        if "name" in fields:
            fields["default_name"] = False
        note = "" if fields else f"The AI model found nothing to add in {source}."

        client = self.get("clients", matter["client"])
        if client and client["default_name"] and details.get("client"):
            name = details["client"]
            known = [c for c in self.clients() if not c["default_name"] and squash(c["name"]) == squash(name)]
            if known:
                fields["client"] = known[0]["id"]
                marks["client"] = source
                note = f"The document names {known[0]['name']}, so this matter was moved to that client."
            else:
                filled = {"name": name, "default_name": False, "ai_filled": {"name": source}}
                self.store.update_item("clients", client["id"], filled)
                note = ""
        number = squash(fields.get("case_number", ""))
        twins = [m for m in self.matters() if m["id"] != matter_id and number and squash(m["case_number"]) == number]
        if twins:
            note += (
                f" Another matter, {twins[0]['name']}, already has this case number. You can move the document there."
            )
        self.store.update_item("matters", matter_id, fields | {"ai_filled": marks, "note": note.strip()})
        # The made-up client is not needed once its only matter has moved to a real one.
        if client and "client" in fields and not self.matters(client["id"]):
            self.store.delete_item("clients", client["id"])
        return self.get("matters", matter_id)

    # --- Deleting -----------------------------------------------------------------------

    # Contents go first, so that if a step fails the thing is still listed and can be deleted again.

    def delete_document(self, document: Record) -> None:
        for check in self.checks(document["id"]):
            self.store.delete_check(check["id"])
        self.store.delete_file(f"{document['id']}.png")
        self.store.delete_file(document["id"])
        self.store.delete_item("documents", document["id"])

    def delete_task(self, task: Record) -> None:
        """Its documents stay in the matter, with no task."""
        for document in self.documents(task["matter"]):
            here = (task["matter"], task["id"])
            if here in places_of(document):
                self.set_places(document, [(here[0], "") if p == here else p for p in places_of(document)])
        self.store.delete_item("tasks", task["id"])

    def delete_questions(self, questions: list[Record]) -> None:
        # The first one goes last, because it is what the thread is listed by.
        for question in reversed(questions):
            self.store.delete_item("questions", question["id"])

    def delete_matter(self, matter: Record) -> None:
        """Deletes its documents too, except those that are also in another matter."""
        self.delete_questions(self.questions(matter["id"]))
        for document in self.documents(matter["id"]):
            if not self.leave(document, [p for p in places_of(document) if p[0] == matter["id"]]):
                self.delete_document(document)
        for task in self.tasks(matter["id"]):
            self.store.delete_item("tasks", task["id"])
        self.store.delete_item("matters", matter["id"])

    def delete_client(self, client: Record) -> None:
        for matter in self.matters(client["id"]):
            self.delete_matter(matter)
        self.store.delete_item("clients", client["id"])
