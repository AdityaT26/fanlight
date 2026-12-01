"""The pieces behind the swipe demo: deck ranking options, story images and the image proxy."""

from __future__ import annotations

import copy
import itertools
import time

import httpx
import numpy as np
import pytest
from conftest import key_of
from fastapi.testclient import TestClient
from feedserver import FeedServer

from fanlight import images
from fanlight.api import create_app
from fanlight.config import RankingConfig
from fanlight.feeds import page_image, upgrade_image
from fanlight.index import build_index
from fanlight.ingest import build_corpus
from fanlight.live import LiveNews
from fanlight.profiles import Event, Profile, build_state
from fanlight.ranker import Ranker
from fanlight.store import Store

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


def reader(index, *names, events=()) -> Profile:
    return Profile(
        id="r", languages=("english",), categories={key_of(index, n): 1.0 for n in names}, events=list(events)
    )


# --------------------------------------------------------------------------- #
# Ranking options used by the deck
# --------------------------------------------------------------------------- #


def test_hide_seen_drops_shown_stories_and_their_other_copies(index):
    ranker = Ranker(index)
    first = ranker.rank(reader(index, "Sports"), k=10)
    shown = [index.article(item.index).id for item in first.items[:5]]
    now = index.as_of
    profile = reader(index, "Sports", events=[Event(a, "view", now) for a in shown])

    plain = ranker.rank(profile, k=10)
    assert {index.article(i.index).id for i in plain.items} & set(shown)  # views alone only fade a story

    config = RankingConfig().with_overrides({"hide_seen": True})
    deck = ranker.rank(profile, k=10, config=config, state=build_state(index, profile, config))
    stories = {int(index.story[index.position[a]]) for a in shown}
    assert all(int(index.story[item.index]) not in stories for item in deck.items)


def test_require_image_keeps_only_stories_with_images(raw):
    rows = copy.deepcopy(raw)
    for n, row in enumerate(rows["articles"]):
        if n % 3:
            row["thumbnail_url"] = None
    index = build_index(build_corpus(rows))
    ranker = Ranker(index)
    config = RankingConfig().with_overrides({"require_image": True})
    profile = reader(index, "Business")
    feed = ranker.rank(profile, k=20, config=config)
    assert len(feed.items) == 20
    assert all(index.article(item.index).image for item in feed.items)
    assert ranker.has_image.sum() < index.size


def test_deck_options_through_the_api(engine):
    client = TestClient(create_app(engine))
    sports = key_of(engine.index, "Sports")
    reader_id = client.post("/api/readers", json={"categories": [sports]}).json()["id"]
    params = {"k": 6, "hide_seen": "true", "require_image": "true"}
    first = client.get(f"/api/readers/{reader_id}/feed", params=params).json()
    assert first["config"]["hide_seen"] is True
    top = first["items"][0]
    assert top["image_url"] == f"/api/articles/{top['id']}/image"
    client.post(
        f"/api/readers/{reader_id}/events", json={"events": [{"article_id": top["id"], "action": "view"}]}
    )
    second = client.get(f"/api/readers/{reader_id}/feed", params=params).json()
    assert top["id"] not in [item["id"] for item in second["items"]]


def test_liking_moves_the_next_cards_towards_the_liked_story(engine):
    """The deck's promise: a swipe changes what comes next."""
    client = TestClient(create_app(engine))
    index = engine.index
    keys = [key_of(index, "Sports"), key_of(index, "Science")]
    reader_id = client.post("/api/readers", json={"categories": keys}).json()["id"]
    params = {"k": 8, "hide_seen": "true", "require_image": "true", "discovery": 0}
    science = key_of(index, "Science")
    for _ in range(6):  # like every science card, pass on everything else
        items = client.get(f"/api/readers/{reader_id}/feed", params=params).json()["items"]
        top = items[0]
        action = "like" if top["categories"][0]["key"] == science else "hide"
        client.post(
            f"/api/readers/{reader_id}/events",
            json={
                "events": [
                    {"article_id": top["id"], "action": "view"},
                    {"article_id": top["id"], "action": action},
                ]
            },
        )
    items = client.get(f"/api/readers/{reader_id}/feed", params=params).json()["items"]
    share = np.mean([item["categories"][0]["key"] == science for item in items])
    assert share >= 0.75


# --------------------------------------------------------------------------- #
# Story images
# --------------------------------------------------------------------------- #


def test_page_image_reads_share_images():
    html = """<head><meta property="og:image" content="/img/a.jpg?w=1200&amp;h=630">
    <meta name="twitter:image" content="https://cdn.example.com/t.jpg"></head>"""
    assert (
        page_image(html, "https://news.example.com/world/1")
        == "https://news.example.com/img/a.jpg?w=1200&h=630"
    )
    assert page_image('<link rel="image_src" href="//cdn.example.com/b.png">', "https://x.example.com/") == (
        "https://cdn.example.com/b.png"
    )
    assert (
        page_image(
            '<meta property="og:image" content="https://x.example.com/logo.png">', "https://x.example.com/"
        )
        is None
    )
    assert page_image("<head><title>no image</title></head>", "https://x.example.com/") is None


def test_small_bbc_thumbnails_are_upgraded():
    assert upgrade_image("https://ichef.bbci.co.uk/ace/standard/240/cpsprodpb/a/live/b.jpg") == (
        "https://ichef.bbci.co.uk/ace/standard/800/cpsprodpb/a/live/b.jpg"
    )
    assert upgrade_image("https://example.com/240/x.jpg") == "https://example.com/240/x.jpg"


def test_find_images_looks_each_story_up_once(tmp_path):
    with FeedServer() as server:
        server.routes["/story/1"] = (
            200,
            b'<html><head><meta property="og:image" content="/pics/1.jpg"></head><body>x</body></html>',
            None,
            "text/html; charset=utf-8",
        )
        server.routes["/story/2"] = (
            200,
            b"<html><head></head><body>no image</body></html>",
            None,
            "text/html",
        )
        store = Store(tmp_path / "live.db")
        now = time.time()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3600))
        rows = [
            {
                "_id": f"l{n}",
                "title": f"Story {n}",
                "link": f"{server.url}/story/{n}",
                "date": stamp,
                "feed": "f",
            }
            for n in (1, 2)
        ]
        rows.append({**rows[0], "_id": "l3", "thumbnail_url": "https://img.example.com/3.jpg"})
        store.add_live_articles(rows, fetched=now)
        live = LiveNews(store, [], client_factory=lambda: httpx.Client(timeout=5))

        assert live.find_images() == 1
        stored = {row["_id"]: row for row in store.live_articles()}
        assert stored["l1"]["thumbnail_url"] == f"{server.url}/pics/1.jpg"
        assert not stored["l2"].get("thumbnail_url") and stored["l2"]["image_checked"]
        assert stored["l3"]["thumbnail_url"] == "https://img.example.com/3.jpg"
        hits = dict(server.hits)
        assert live.find_images() == 0  # nothing left to look up
        assert server.hits == hits


# --------------------------------------------------------------------------- #
# Image endpoint
# --------------------------------------------------------------------------- #


def test_synthetic_stories_get_drawn_covers(engine):
    client = TestClient(create_app(engine))
    article = engine.index.article(0)
    response = client.get(f"/api/articles/{article.id}/image")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert "max-age" in response.headers["cache-control"]
    assert response.text.startswith("<svg") and "</svg>" in response.text
    assert client.get("/api/articles/nope/image").status_code == 404


def test_image_proxy_fetches_caches_and_refuses_non_images(monkeypatch):
    monkeypatch.setattr(images, "ALLOW_PRIVATE_HOSTS", True)
    with FeedServer() as server:
        server.routes["/a.png"] = (200, PNG, None, "image/png")
        server.routes["/page"] = (200, b"<html></html>", None, "text/html")
        server.routes["/mislabelled"] = (200, PNG, None, "application/octet-stream, image/webp")
        server.routes["/junk"] = (200, b"not an image at all", None, "image/jpeg")
        proxy = images.ImageProxy(httpx.Client(timeout=5))
        body, kind = proxy.get(f"{server.url}/a.png")
        assert body == PNG and kind == "image/png"
        proxy.get(f"{server.url}/a.png")
        assert server.hits["/a.png"] == 1  # second read came from the cache
        assert proxy.get(f"{server.url}/mislabelled")[1] == "image/png"  # the bytes win over the header
        for path in ("/page", "/junk"):
            with pytest.raises(images.ImageError):
                proxy.get(f"{server.url}{path}")
        with pytest.raises(images.ImageError):
            proxy.get(f"{server.url}/missing")
        proxy.close()


def test_image_proxy_refuses_private_addresses():
    proxy = images.ImageProxy(httpx.Client(timeout=2))
    for url in (
        "http://127.0.0.1/x.png",
        "http://localhost/x.png",
        "http://10.0.0.8/x.png",
        "file:///etc/passwd",
    ):
        with pytest.raises(images.ImageError):
            proxy.get(url)
    proxy.close()


def test_demo_page_is_served(engine):
    client = TestClient(create_app(engine))
    page = client.get("/demo")
    assert page.status_code == 200 and "/static/demo.js" in page.text
    assert client.get("/static/demo.js").status_code == 200
    assert 'href="/demo"' in client.get("/").text


def _deal(engine, reader_id, cards, choose):
    """Play the deck: take the top card, act on it, repeat. Returns first categories."""
    seen = []
    for _ in range(cards):
        top = engine.feed(reader_id, k=8, overrides={"hide_seen": True, "diversity": 0.6})["items"][0]
        category = top["categories"][0]["name"]
        seen.append(category)
        engine.record(reader_id, [(top["id"], "view"), (top["id"], choose(category))])
    return seen


def test_deck_varies_topics_but_follows_the_swipes(engine):
    index = engine.index
    keys = [key_of(index, name) for name in ("Business", "Sports", "World News")]
    liked_all = _deal(engine, engine.create_reader("a", ["english"], keys).id, 16, lambda c: "like")
    longest = max(len(list(run)) for _, run in itertools.groupby(liked_all))
    assert longest <= 3 and len(set(liked_all)) >= 3  # a few likes do not lock the deck onto one topic

    picky = _deal(
        engine,
        engine.create_reader("b", ["english"], keys).id,
        20,
        lambda c: "like" if c == "Sports" else "hide",
    )
    assert picky[10:].count("Sports") >= 6  # but it does learn


def test_deck_spaces_discovery_slots_across_the_session(engine):
    keys = [key_of(engine.index, "Business")]
    reader_id = engine.create_reader("c", ["english"], keys).id
    found = []
    for _ in range(25):
        top = engine.feed(reader_id, k=4, overrides={"hide_seen": True})["items"][0]
        found.append(top["discovery"])
        engine.record(reader_id, [(top["id"], "view")])
    assert 2 <= sum(found) <= 3  # about one card in ten, not one per request


def test_deck_endpoint_logs_swipes_and_ranks_in_one_call(engine):
    client = TestClient(create_app(engine))
    sports = key_of(engine.index, "Sports")
    reader_id = client.post("/api/readers", json={"categories": [sports]}).json()["id"]
    first = client.post(f"/api/readers/{reader_id}/deck", json={}).json()
    assert len(first["items"]) == 8
    assert (
        first["config"]["hide_seen"]
        and first["config"]["require_image"]
        and first["config"]["diversity"] == 0.6
    )
    top = first["items"][0]["id"]
    swipe = [{"article_id": top, "action": "view"}, {"article_id": top, "action": "like"}]
    second = client.post(f"/api/readers/{reader_id}/deck", json={"events": swipe, "k": 5}).json()
    assert len(second["items"]) == 5 and top not in [item["id"] for item in second["items"]]
    assert second["reader"]["activity"]["like"] == 1
    assert client.post(f"/api/readers/{reader_id}/deck", json={"k": 99}).status_code == 422
