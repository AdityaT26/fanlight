"""One contract for both stores: SQLite (the default) and MongoDB (for hosts with
no lasting disk). MongoDB runs in memory through mongomock."""

from __future__ import annotations

import threading
import time

import httpx
import mongomock
import pytest
from fastapi.testclient import TestClient
from feedserver import FeedServer

from fanlight import store as store_module
from fanlight.api import EngineSlot, create_app
from fanlight.config import Settings
from fanlight.engine import Engine
from fanlight.feeds import FeedConfig
from fanlight.live import LiveNews
from fanlight.mongostore import MongoStore
from fanlight.store import Store, open_store


@pytest.fixture(params=["sqlite", "mongo"])
def store(request, tmp_path):
    if request.param == "sqlite":
        yield Store(tmp_path / "s.db")
    else:
        yield MongoStore(client=mongomock.MongoClient(), database="fanlight_test")


def test_readers_round_trip(store):
    reader = store.create_reader(
        "  Asha ", ["English", "hindi", "english", " "], {"sports": 1.0, "world": 0.5}
    )
    assert reader.id.startswith("r_") and len(reader.id) > 16
    assert reader.name == "Asha" and reader.languages == ("english", "hindi")
    again = store.get_reader(reader.id)
    assert again.name == "Asha" and again.languages == ("english", "hindi")
    assert again.categories == {"sports": 1.0, "world": 0.5}
    assert store.update_reader(reader.id, name="", categories={"science": 1.0})
    updated = store.get_reader(reader.id)
    assert (
        updated.name == "Asha"
        and updated.categories == {"science": 1.0}
        and updated.languages == ("english", "hindi")
    )
    assert not store.update_reader("r_missing", name="x")
    second = store.create_reader("", [], {})
    assert second.name == "Reader"
    assert next(r.id for r in store.list_readers()) == second.id  # newest first
    assert store.delete_reader(reader.id) and not store.delete_reader(reader.id)
    assert store.get_reader(reader.id) is None


def test_events_keep_order_undo_and_counts(store):
    reader = store.create_reader("A", ["english"], {})
    assert store.add_events(reader.id, [("a1", "view"), ("a1", "like"), ("a2", "view")], ts=100.0) == 3
    store.add_events(reader.id, [("a3", "save")], ts=200.0)
    assert [(e.article_id, e.action, e.ts) for e in store.events(reader.id)] == [
        ("a1", "view", 100.0),
        ("a1", "like", 100.0),
        ("a2", "view", 100.0),
        ("a3", "save", 200.0),
    ]
    with pytest.raises(ValueError):
        store.add_events(reader.id, [("a1", "teleport")])
    assert store.add_events(reader.id, []) == 0
    assert store.remove_events(reader.id, "a1", "like") == 1
    assert store.event_counts() == {"view": 2, "save": 1}
    assert store.clear_events(reader.id) == 3 and store.events(reader.id) == []
    store.add_events(reader.id, [("a9", "open")])
    store.delete_reader(reader.id)
    assert store.event_counts() == {}  # a reader's events go with them


def test_views_are_capped_per_reader(store, monkeypatch):
    monkeypatch.setattr(store_module, "MAX_VIEWS_PER_READER", 3)
    monkeypatch.setattr("fanlight.mongostore.MAX_VIEWS_PER_READER", 3)
    reader = store.create_reader("A", [], {})
    store.add_events(reader.id, [(f"a{n}", "view") for n in range(5)] + [("a0", "like")])
    kept = [(e.article_id, e.action) for e in store.events(reader.id)]
    assert kept == [
        ("a2", "view"),
        ("a3", "view"),
        ("a4", "view"),
        ("a0", "like"),
    ]  # newest views, every like


def _row(n: int, published: str, **extra) -> dict:
    return {
        "_id": f"l{n}",
        "title": f"Story {n}",
        "link": f"https://news.example/{n}",
        "date": published,
        "feed": "f",
        **extra,
    }


def test_live_articles_first_copy_wins_and_prune(store):
    assert (
        store.add_live_articles(
            [_row(1, "2026-12-01T10:00:00Z"), _row(2, "2026-12-03T10:00:00Z")], fetched=1.0
        )
        == 2
    )
    assert (
        store.add_live_articles(
            [_row(1, "2026-12-01T10:00:00Z", title="changed"), _row(3, "2026-12-02T10:00:00Z")]
        )
        == 1
    )
    assert (
        store.add_live_articles(
            [_row(4, "2026-12-04T10:00:00Z"), _row(4, "2026-12-04T10:00:00Z", title="dup")]
        )
        == 1
    )
    assert store.add_live_articles([]) == 0
    rows = store.live_articles()
    assert [r["_id"] for r in rows] == ["l1", "l3", "l2", "l4"]  # oldest first
    assert rows[0]["title"] == "Story 1" and rows[3]["title"] == "Story 4"
    cut = time.mktime(time.strptime("2026-12-02T12:00:00", "%Y-%m-%dT%H:%M:%S")) - time.timezone
    assert [r["_id"] for r in store.live_articles(since=cut)] == ["l2", "l4"]
    assert store.live_count() == 4
    assert store.prune_live(cut) == 2 and store.live_count() == 2


def test_live_details_fill_only_what_is_missing(store):
    store.add_live_articles(
        [
            _row(1, "2026-12-01T10:00:00Z"),
            _row(2, "2026-12-02T10:00:00Z", thumbnail_url="https://img.example/2.jpg"),
            _row(3, "2026-12-03T10:00:00Z", thumbnail_url="https://img.example/3.jpg", body_short="Has one."),
        ]
    )
    assert store.live_incomplete() == [
        ("l2", "https://news.example/2", "Story 2"),
        ("l1", "https://news.example/1", "Story 1"),
    ]
    assert store.live_incomplete(limit=1) == [("l2", "https://news.example/2", "Story 2")]
    added = store.set_live_details(
        {"l1": ("https://img.example/1.jpg", "A summary."), "l2": (None, None), "gone": ("x", "y")}
    )
    assert added == (1, 1)
    rows = {r["_id"]: r for r in store.live_articles()}
    assert (
        rows["l1"]["thumbnail_url"] == "https://img.example/1.jpg"
        and rows["l1"]["body_short"] == "A summary."
    )
    assert rows["l2"]["page_checked"] and not rows["l2"].get("body_short")
    assert store.live_incomplete() == []  # each page is looked up once
    assert store.set_live_details({}) == (0, 0)


def test_feed_state_keeps_validators_and_counts(store):
    store.record_fetch("bbc", ok=True, attempted=10.0, etag='"e1"', modified="Mon", items=40, new_items=40)
    store.record_fetch("bbc", ok=True, attempted=20.0, not_modified=True)  # a 304 keeps the item count
    store.record_fetch("bbc", ok=False, attempted=30.0, error="timeout")
    store.record_fetch("hindu", ok=False, attempted=30.0, error="HTTP 500")
    states = store.feed_states()
    assert states["bbc"]["etag"] == '"e1"' and states["bbc"]["modified"] == "Mon"
    assert states["bbc"]["items"] == 40 and states["bbc"]["last_success"] == 20.0
    assert states["bbc"]["last_attempt"] == 30.0 and states["bbc"]["last_error"] == "timeout"
    assert states["bbc"]["new_items"] == 0 and states["bbc"]["feed"] == "bbc"
    assert states["hindu"]["items"] == 0 and states["hindu"]["last_success"] is None


def test_open_store_picks_mongo_only_when_asked(tmp_path, monkeypatch):
    assert isinstance(open_store(Settings(state_dir=tmp_path)), Store)
    monkeypatch.setattr("pymongo.MongoClient", mongomock.MongoClient)
    chosen = open_store(Settings(state_dir=tmp_path, store_uri="mongodb://example", store_db="x"))
    assert isinstance(chosen, MongoStore)
    settings = Settings.from_env(
        {"FANLIGHT_STORE_URI": "mongodb+srv://u:p@c.example/", "FANLIGHT_BACKGROUND_START": "1"}
    )
    assert (
        settings.store_uri.startswith("mongodb+srv")
        and settings.store_db == "fanlight"
        and settings.background_start
    )
    assert not Settings.from_env({}).background_start and Settings.from_env({}).store_uri is None


# --------------------------------------------------------------------------- #
# What the Render setup relies on
# --------------------------------------------------------------------------- #


def _news(server_url: str, n: int) -> bytes:
    """An RSS feed of ``n`` recent business stories."""
    now = time.time()
    items = []
    for i in range(n):
        stamp = time.strftime("%a, %d %b %Y %H:%M:%S +0000", time.gmtime(now - 1800 * (i % 30)))
        items.append(
            f"<item><title>Budget story {i}: markets and ministers react</title>"
            f"<link>{server_url}/s/{i}</link><pubDate>{stamp}</pubDate>"
            f"<description>Ministers and markets reacted to budget story number {i} today.</description></item>"
        )
    return (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>Wire</title>'
        + "".join(items)
        + "</channel></rss>"
    ).encode()


def test_readers_and_stories_survive_a_restart_with_mongo(tmp_path):
    """Render wipes the disk when it sleeps; with MongoDB a woken server keeps its readers
    and stories, and fetches fresh news straight away."""
    client = mongomock.MongoClient()
    with FeedServer() as server:
        server.routes["/feed.xml"] = (200, _news(server.url, 30), '"v1"')
        feeds = [FeedConfig(id="wire", url=f"{server.url}/feed.xml", outlet="Wire", category="Business")]
        settings = Settings(state_dir=tmp_path, refresh_minutes=60)

        def boot() -> Engine:
            store = MongoStore(client=client, database="fanlight")
            live = LiveNews(store, feeds, client_factory=lambda: httpx.Client(timeout=5))
            if store.live_count() == 0:
                live.refresh()
            from fanlight.index import build_index
            from fanlight.ingest import build_corpus

            return Engine(
                build_index(build_corpus(live.raw()), as_of="now"),
                (),
                store=store,
                settings=settings,
                origin="live",
                live=live,
            )

        first = boot()
        reader = first.create_reader("Asha", ["english"], [first.meta()["categories"][0]["key"]])
        top = first.feed(reader.id, k=3)["items"][0]["id"]
        first.record(reader.id, [(top, "like")])

        # Asleep: the disk is gone, the database is not. New stories arrived meanwhile.
        server.routes["/feed.xml"] = (200, _news(server.url, 35), '"v2"')
        second = boot()
        assert second.profile(reader.id).name == "Asha"
        assert [(e.article_id, e.action) for e in second.store.events(reader.id)] == [(top, "like")]
        assert second.index.size == 30  # it starts from the stored stories...

        from fanlight.live import Refresher

        refresher = Refresher(second.live, second.rebuild, settings.refresh_minutes)
        refresher.start()  # ...and refreshes at once instead of an interval later
        deadline = time.time() + 10
        while second.index.size < 35 and time.time() < deadline:
            time.sleep(0.05)
        refresher.stop()
        assert second.index.size == 35


def test_background_start_serves_a_waiting_state_until_the_news_is_in(engine):
    slot = EngineSlot()
    client = TestClient(create_app(slot))
    assert client.get("/healthz").json() == {"ok": True, "ready": False, "articles": 0}
    waiting = client.get("/api/meta")
    assert waiting.status_code == 503 and waiting.headers["retry-after"] == "5" and waiting.json()["starting"]
    page = client.get("/")
    assert page.status_code == 200 and "Waking up" in page.text and 'http-equiv="refresh"' in page.text
    assert client.get("/demo").status_code == 200  # the demo page waits on its own
    assert client.get("/static/demo.js").status_code == 200

    loader = threading.Thread(target=slot.fill, args=(engine,))
    loader.start()
    loader.join()
    assert client.get("/healthz").json()["articles"] == engine.index.size
    assert client.get("/api/meta").status_code == 200
    assert "Waking up" not in client.get("/").text


def test_hosting_note_shows_only_while_waking(engine):
    note = "Free plan, so it is slow to wake. I'm a student.\nAditya"
    slot = EngineSlot(note=note)
    client = TestClient(create_app(slot))
    page = client.get("/").text
    assert "Why the wait?" in page and "I&#x27;m a student." in page and '<p class="by">Aditya</p>' in page
    assert client.get("/api/meta").json()["note"] == note  # the demo page shows it while it waits
    slot.fill(engine)
    assert "Why the wait?" not in client.get("/").text
    quiet = TestClient(create_app(EngineSlot()))
    assert "Why the wait?" not in quiet.get("/").text  # no note set, none shown
    assert Settings.from_env({"FANLIGHT_HOSTING_NOTE": "  hi \n"}).hosting_note == "hi"


def test_background_start_reports_a_failed_load(engine):
    slot = EngineSlot()
    slot.fail(RuntimeError("No live stories: none of the 20 feeds returned anything recent."))
    client = TestClient(create_app(slot))
    health = client.get("/healthz").json()
    assert health["ok"] is False and health["ready"] is False
    failed = client.get("/api/meta")
    assert (
        failed.status_code == 503
        and "could not load" in failed.json()["detail"]
        and not failed.json()["starting"]
    )
