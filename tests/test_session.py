"""The demo's cookie: a browser keeps its reader across visits until it resets."""

from __future__ import annotations

from conftest import key_of
from fastapi.testclient import TestClient

from fanlight.api import create_app
from fanlight.config import Settings
from fanlight.engine import Engine
from fanlight.session import COOKIE, Signer, session_key


def _client(engine: Engine) -> TestClient:
    return TestClient(create_app(engine))


def test_a_browser_keeps_its_reader_until_it_resets(engine, index):
    with _client(engine) as http:
        assert http.get("/api/demo/session").json() == {"reader": None, "saved": [], "tally": None}

        started = http.post(
            "/api/demo/session",
            json={"name": "Demo reader", "languages": ["english"], "categories": [key_of(index, "Sports")]},
        )
        assert started.status_code == 201
        rid = started.json()["reader"]["id"]
        set_cookie = started.headers["set-cookie"].lower()
        assert "httponly" in set_cookie and "samesite=lax" in set_cookie and "max-age=" in set_cookie
        assert rid not in http.cookies[COOKIE].split(".")[2]  # the id is signed, not just stored

        # Swipe a little, then come back: same reader, saved story and counts.
        items = http.post(f"/api/readers/{rid}/deck", json={"k": 3}).json()["items"]
        events = [
            {"article_id": items[0]["id"], "action": "view"},
            {"article_id": items[0]["id"], "action": "like"},
            {"article_id": items[1]["id"], "action": "view"},
            {"article_id": items[1]["id"], "action": "save"},
            {"article_id": items[2]["id"], "action": "view"},
        ]
        http.post(f"/api/readers/{rid}/deck", json={"events": events, "k": 3})
        back = http.get("/api/demo/session").json()
        assert back["reader"]["id"] == rid
        assert back["reader"]["stated"] == [key_of(index, "Sports")]
        assert [s["id"] for s in back["saved"]] == [items[1]["id"]]
        assert back["tally"] == {"like": 1, "pass": 0, "skip": 1, "save": 1}

        # Reset: the reader is gone and the cookie with it.
        assert http.delete("/api/demo/session").status_code == 204
        assert COOKIE not in http.cookies
        assert http.get(f"/api/readers/{rid}").status_code == 404
        assert http.get("/api/demo/session").json()["reader"] is None


def test_starting_again_replaces_the_old_reader(engine, index):
    with _client(engine) as http:
        body = {"languages": ["english"], "categories": [key_of(index, "Sports")]}
        first = http.post("/api/demo/session", json=body).json()["reader"]["id"]
        second = http.post("/api/demo/session", json=body).json()["reader"]["id"]
        assert first != second
        assert http.get(f"/api/readers/{first}").status_code == 404
        assert http.get("/api/demo/session").json()["reader"]["id"] == second


def test_a_forged_or_stale_cookie_is_a_first_visit(engine, index):
    with _client(engine) as http:
        rid = engine.create_reader("Someone", ["english"], [key_of(index, "Sports")]).id
        http.cookies.set(COOKIE, f"v1.{rid}.not-the-signature")
        assert http.get("/api/demo/session").json()["reader"] is None
        assert http.get(f"/api/readers/{rid}").status_code == 200  # untouched

        signed = Signer(session_key(engine.settings)).sign("r_deleted")
        http.cookies.set(COOKIE, signed)
        response = http.get("/api/demo/session")
        assert response.json()["reader"] is None
        assert 'fanlight_demo="";' in response.headers["set-cookie"]  # told to drop it


def test_the_signing_key_survives_a_restart(tmp_path):
    local = Settings(state_dir=tmp_path)
    assert session_key(local) == session_key(local)  # kept in state_dir
    assert (tmp_path / "session.key").stat().st_mode & 0o077 == 0
    hosted = Settings(state_dir=tmp_path / "wiped", store_uri="mongodb+srv://u:p@host/")
    assert session_key(hosted) == session_key(Settings(store_uri="mongodb+srv://u:p@host/"))
    assert session_key(Settings(session_secret="a")) != session_key(Settings(session_secret="b"))
    signer = Signer(session_key(local))
    assert signer.unsign(signer.sign("r_abc")) == "r_abc"
    assert Signer(b"x" * 32).unsign(signer.sign("r_abc")) is None
    assert signer.unsign("garbage") is None and signer.unsign(None) is None
