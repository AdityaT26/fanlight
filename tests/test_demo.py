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
from fanlight.feeds import page_description, page_image, upgrade_image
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


def test_page_description_reads_the_publisher_summary():
    html = """<head><meta name="description" content="Short.">
    <meta property="og:description" content="Ministers met overnight and agreed on the budget, officials said &amp; more."></head>"""
    assert (
        page_description(html, "Budget agreed")
        == "Ministers met overnight and agreed on the budget, officials said & more."
    )
    assert (
        page_description(
            '<meta name="description" content="Budget agreed after long talks overnight">',
            "Budget agreed after long talks overnight",
        )
        is None
    )
    assert page_description("<head></head>") is None


def test_article_pages_fill_in_missing_images_and_summaries_once(tmp_path):
    summary = "Ministers met overnight and agreed on the budget after weeks of talks, officials said."
    with FeedServer() as server:
        server.routes["/story/1"] = (
            200,
            f'<html><head><meta property="og:image" content="/pics/1.jpg"><meta property="og:description" content="{summary}"></head></html>'.encode(),
            None,
            "text/html; charset=utf-8",
        )
        server.routes["/story/2"] = (
            200,
            b"<html><head></head><body>nothing</body></html>",
            None,
            "text/html",
        )
        server.routes["/story/4"] = (
            200,
            f'<html><head><meta name="description" content="{summary}"></head></html>'.encode(),
            None,
            "text/html",
        )
        store = Store(tmp_path / "live.db")
        now = time.time()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3600))

        def row(n, **extra):
            return {
                "_id": f"l{n}",
                "title": f"Story {n}",
                "link": f"{server.url}/story/{n}",
                "date": stamp,
                "feed": "f",
                **extra,
            }

        store.add_live_articles(
            [
                row(1),  # no image, no summary: both come from the page
                row(2),  # the page has neither
                row(
                    3,
                    thumbnail_url="https://img.example.com/3.jpg",
                    body_short="Already summarised by the feed.",
                ),
                row(4, thumbnail_url="https://img.example.com/4.jpg"),  # only the summary is missing
            ],
            fetched=now,
        )
        live = LiveNews(store, [], client_factory=lambda: httpx.Client(timeout=5))

        assert live.complete_stories() == 3  # one image and two summaries
        stored = {r["_id"]: r for r in store.live_articles()}
        assert stored["l1"]["thumbnail_url"] == f"{server.url}/pics/1.jpg"
        assert stored["l1"]["body_short"] == summary and stored["l1"]["body"].startswith(summary)
        assert (
            not stored["l2"].get("thumbnail_url")
            and not stored["l2"].get("body_short")
            and stored["l2"]["page_checked"]
        )
        assert stored["l3"]["body_short"] == "Already summarised by the feed."
        assert (
            stored["l4"]["thumbnail_url"] == "https://img.example.com/4.jpg"
            and stored["l4"]["body_short"] == summary
        )
        assert "/story/3" not in server.hits  # complete stories are never fetched
        hits = dict(server.hits)
        assert live.complete_stories() == 0  # each page is read once
        assert server.hits == hits

        index = build_index(build_corpus(live.raw()))
        assert index.article(index.position["l1"]).summary == summary


# --------------------------------------------------------------------------- #
# A break from habits
# --------------------------------------------------------------------------- #


def test_break_from_habits_shows_popular_stories_outside_the_readers_categories(engine):
    index = engine.index
    keys = [key_of(index, "Sports"), key_of(index, "Business")]
    reader_id = engine.create_reader("b", ["english"], keys).id
    normal = engine.feed(reader_id, k=12)
    away = engine.feed(reader_id, k=12, overrides={"break_from_habits": True})
    usual = {"Sports", "Business"}
    assert sum(item["categories"][0]["name"] in usual for item in normal["items"]) >= 8
    assert not any(item["categories"][0]["name"] in usual for item in away["items"])
    assert all(item["reasons"][0] == "A break from your usual reading" for item in away["items"])
    assert all(set(item["contributions"]) <= {"freshness", "source", "popularity"} for item in away["items"])
    assert len({item["categories"][0]["name"] for item in away["items"]}) >= 4  # variety still applies
    assert engine.profile(reader_id).categories == {
        k: 1.0 for k in keys
    }  # a break changes nothing about the reader


def test_deck_break_mode_through_the_api(engine):
    client = TestClient(create_app(engine))
    sports = key_of(engine.index, "Sports")
    reader_id = client.post("/api/readers", json={"categories": [sports]}).json()["id"]
    away = client.post(f"/api/readers/{reader_id}/deck", json={"break_from_habits": True}).json()
    assert away["config"]["break_from_habits"] is True and away["config"]["require_image"] is True
    assert all(item["categories"][0]["key"] != sports and item["discovery"] for item in away["items"])
    back = client.post(f"/api/readers/{reader_id}/deck", json={}).json()
    assert back["items"][0]["categories"][0]["key"] == sports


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
