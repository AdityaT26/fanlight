"""MongoDB persistence, a drop-in for the SQLite :class:`~fanlight.store.Store`.

For hosts whose disk does not survive a restart (Render's free plan wipes it
whenever the service sleeps), point ``FANLIGHT_STORE_URI`` at a MongoDB
database, such as a free Atlas cluster, and readers, their events, the stored
stories and the feeds' conditional-request state all outlive the server.

The methods and their behaviour match ``Store`` one for one; the same contract
tests run against both. Writes are batched where Atlas's free tier would
otherwise spend its 100 operations a second one document at a time.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Iterable, Mapping
from typing import Any

from .profiles import ACTIONS, Event, Profile
from .store import MAX_VIEWS_PER_READER, _timestamp


class MongoStore:
    """Thread-safe store backed by MongoDB (pymongo clients are thread-safe)."""

    def __init__(self, uri: str | None = None, database: str = "fanlight", client: Any = None):
        if client is None:
            try:
                from pymongo import MongoClient
            except ImportError as exc:  # pragma: no cover - depends on the install
                raise RuntimeError('MongoDB storage needs pymongo: pip install "fanlight[mongo]"') from exc
            if not uri:
                raise RuntimeError("Set FANLIGHT_STORE_URI to a MongoDB connection string")
            client = MongoClient(uri, serverSelectionTimeoutMS=15_000, appname="fanlight")
        self._client = client
        db = client[database]
        self._readers = db["readers"]
        self._events = db["events"]
        self._live = db["live_articles"]
        self._feeds = db["feed_state"]
        self._events.create_index([("reader_id", 1), ("_id", 1)])
        self._events.create_index([("action", 1)])
        self._live.create_index([("published", 1)])

    def close(self) -> None:
        self._client.close()

    # ------------------------------------------------------------------ #
    # Readers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _languages(values: Iterable[str]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(str(x).strip().lower() for x in values if str(x).strip()))

    def create_reader(self, name: str, languages: Iterable[str], categories: dict[str, float]) -> Profile:
        reader_id = "r_" + secrets.token_urlsafe(16)  # doubles as the reader's key in public mode
        langs = self._languages(languages)
        self._readers.insert_one(
            {
                "_id": reader_id,
                "name": name.strip() or "Reader",
                "languages": list(langs),
                "categories": {str(k): float(v) for k, v in categories.items()},
                "created_at": time.time(),
            }
        )
        return Profile(
            id=reader_id, name=name.strip() or "Reader", languages=langs, categories=dict(categories)
        )

    def update_reader(
        self,
        reader_id: str,
        name: str | None = None,
        languages: Iterable[str] | None = None,
        categories: dict[str, float] | None = None,
    ) -> bool:
        current = self.get_reader(reader_id)
        if current is None:
            return False
        changes = {
            "name": current.name if name is None else (name.strip() or current.name),
            "languages": list(current.languages if languages is None else self._languages(languages)),
            "categories": current.categories
            if categories is None
            else {str(k): float(v) for k, v in categories.items()},
        }
        self._readers.update_one({"_id": reader_id}, {"$set": changes})
        return True

    def delete_reader(self, reader_id: str) -> bool:
        self._events.delete_many({"reader_id": reader_id})
        return self._readers.delete_one({"_id": reader_id}).deleted_count > 0

    def get_reader(self, reader_id: str) -> Profile | None:
        doc = self._readers.find_one({"_id": reader_id})
        return self._profile(doc) if doc else None

    def list_readers(self) -> list[Profile]:
        return [self._profile(doc) for doc in self._readers.find().sort("created_at", -1)]

    @staticmethod
    def _profile(doc: Mapping[str, Any]) -> Profile:
        return Profile(
            id=doc["_id"],
            name=doc["name"],
            kind="reader",
            languages=tuple(doc.get("languages") or ()),
            categories={str(k): float(v) for k, v in (doc.get("categories") or {}).items()},
        )

    # ------------------------------------------------------------------ #
    # Events
    # ------------------------------------------------------------------ #

    def add_events(self, reader_id: str, events: Iterable[tuple[str, str]], ts: float | None = None) -> int:
        """Append (article_id, action) pairs. Unknown actions raise ValueError."""
        now = time.time() if ts is None else ts
        docs = []
        for article_id, action in events:
            if action not in ACTIONS:
                raise ValueError(f"unknown action '{action}'")
            docs.append({"reader_id": reader_id, "article_id": str(article_id), "action": action, "ts": now})
        if not docs:
            return 0
        self._events.insert_many(docs)  # ordered: ObjectIds keep the order they were given in
        if any(doc["action"] == "view" for doc in docs):
            self._prune_views(reader_id)
        return len(docs)

    def _prune_views(self, reader_id: str) -> None:
        query = {"reader_id": reader_id, "action": "view"}
        if self._events.count_documents(query) <= MAX_VIEWS_PER_READER:
            return
        old = [
            doc["_id"]
            for doc in self._events.find(query, {"_id": 1}).sort("_id", -1).skip(MAX_VIEWS_PER_READER)
        ]
        if old:
            self._events.delete_many({"_id": {"$in": old}})

    def remove_events(self, reader_id: str, article_id: str, action: str) -> int:
        """Undo an action (for example un-like)."""
        query = {"reader_id": reader_id, "article_id": article_id, "action": action}
        return self._events.delete_many(query).deleted_count

    def events(self, reader_id: str) -> list[Event]:
        cursor = self._events.find({"reader_id": reader_id}).sort("_id", 1)
        return [Event(doc["article_id"], doc["action"], doc["ts"]) for doc in cursor]

    def clear_events(self, reader_id: str) -> int:
        return self._events.delete_many({"reader_id": reader_id}).deleted_count

    def event_counts(self) -> dict[str, int]:
        counts = {action: self._events.count_documents({"action": action}) for action in ACTIONS}
        return {action: n for action, n in counts.items() if n}

    # ------------------------------------------------------------------ #
    # Live articles
    # ------------------------------------------------------------------ #

    def add_live_articles(self, rows: Iterable[dict[str, Any]], fetched: float | None = None) -> int:
        """Store feed rows; returns how many were new. Existing stories keep their first copy."""
        now = time.time() if fetched is None else fetched
        docs: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row["_id"] in docs:
                continue  # first copy wins, as in SQLite's INSERT OR IGNORE
            docs[row["_id"]] = {
                "_id": row["_id"],
                "feed": row.get("feed", ""),
                "published": _timestamp(row.get("date"), now),
                "fetched": now,
                "data": json.dumps(row, ensure_ascii=False),
            }
        if not docs:
            return 0
        known = {doc["_id"] for doc in self._live.find({"_id": {"$in": list(docs)}}, {"_id": 1})}
        new = [doc for key, doc in docs.items() if key not in known]
        if new:
            self._live.insert_many(new, ordered=False)
        return len(new)

    def live_articles(self, since: float = 0.0) -> list[dict[str, Any]]:
        cursor = self._live.find({"published": {"$gte": since}}, {"data": 1}).sort("published", 1)
        return [json.loads(doc["data"]) for doc in cursor]

    def live_incomplete(self, since: float = 0.0, limit: int = 200) -> list[tuple[str, str, str]]:
        """(id, link, title) of recent stories missing an image or a summary that
        nobody has looked up yet, newest first."""
        missing = []
        for doc in self._live.find({"published": {"$gte": since}}, {"data": 1}).sort("published", -1):
            data = json.loads(doc["data"])
            complete = data.get("thumbnail_url") and data.get("body_short")
            if not complete and not data.get("page_checked") and data.get("link"):
                missing.append((doc["_id"], data["link"], data.get("title") or ""))
                if len(missing) >= limit:
                    break
        return missing

    def set_live_details(self, found: Mapping[str, tuple[str | None, str | None]]) -> tuple[int, int]:
        """Record page lookups as {id: (image, description)}; None means looked, found
        nothing. Only fills what the feed left empty. Returns (images, summaries) added."""
        if not found:
            return 0, 0
        images = summaries = 0
        updates: dict[str, str] = {}
        for doc in self._live.find({"_id": {"$in": list(found)}}, {"data": 1}):
            image, description = found[doc["_id"]]
            data = json.loads(doc["data"])
            data["page_checked"] = True
            if image and not data.get("thumbnail_url"):
                data["thumbnail_url"] = image
                images += 1
            if description and not data.get("body_short"):
                data["body_short"] = description
                data["body"] = (description + " " + (data.get("body") or "")).strip()
                summaries += 1
            updates[doc["_id"]] = json.dumps(data, ensure_ascii=False)
        # One read for all, then one write each: this runs in the background after a
        # refresh, for the stories that are new, so Atlas's rate limit is no concern.
        for article_id, data in updates.items():
            self._live.update_one({"_id": article_id}, {"$set": {"data": data}})
        return images, summaries

    def live_count(self) -> int:
        return self._live.count_documents({})

    def prune_live(self, before: float) -> int:
        return self._live.delete_many({"published": {"$lt": before}}).deleted_count

    # ------------------------------------------------------------------ #
    # Feed state
    # ------------------------------------------------------------------ #

    _FEED_FIELDS = ("etag", "modified", "last_attempt", "last_success", "last_error", "items", "new_items")

    def feed_states(self) -> dict[str, dict[str, Any]]:
        states = {}
        for doc in self._feeds.find():
            state = {"feed": doc["_id"], **{key: doc.get(key) for key in self._FEED_FIELDS}}
            state["items"] = state["items"] or 0
            state["new_items"] = state["new_items"] or 0
            states[doc["_id"]] = state
        return states

    def record_fetch(
        self,
        feed: str,
        ok: bool,
        attempted: float,
        etag: str | None = None,
        modified: str | None = None,
        error: str | None = None,
        items: int = 0,
        new_items: int = 0,
        not_modified: bool = False,
    ) -> None:
        if ok:
            changes: dict[str, Any] = {
                "last_attempt": attempted,
                "last_success": attempted,
                "last_error": None,
                "new_items": new_items,
            }
            if etag is not None:
                changes["etag"] = etag
            if modified is not None:
                changes["modified"] = modified
            if not not_modified:
                changes["items"] = items
        else:
            changes = {"last_attempt": attempted, "last_error": error, "new_items": 0}
        update: dict[str, Any] = {"$set": changes}
        if "items" not in changes:
            update["$setOnInsert"] = {"items": 0}
        self._feeds.update_one({"_id": feed}, update, upsert=True)
