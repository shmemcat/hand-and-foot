"""Wave 3 hardening, scaling, query filtering, and optimization regression tests."""

import copy
import time
import uuid

import pytest
from sqlalchemy import event
from sqlalchemy.dialects import postgresql, sqlite
from werkzeug.middleware.proxy_fix import ProxyFix

from handandfoot_server import engine
from handandfoot_server.account_contracts import AccountIdentity
from handandfoot_server.application import LAST_SEEN_WRITE_INTERVAL, NAMESPACE, ROOT, SOCKET_RATE_LIMIT, create_app
from handandfoot_server.game_limits import open_games
from handandfoot_server.leaderboard import standings
from handandfoot_server.models import MatchResult, Room, db
from test_service import client, create, move


def make_app(tmp_path, name="wave3.sqlite", **extra):
    return create_app(
        {
            "TESTING": True,
            "START_WORKER": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / name}",
            "SECRET_KEY": "test-secret-" * 4,
            **extra,
        }
    )


def test_proxy_fix_and_trusted_proxy_hops_validation(tmp_path):
    app0 = make_app(tmp_path, "hops0.sqlite", TRUSTED_PROXY_HOPS=0)
    assert not isinstance(app0.wsgi_app, ProxyFix)

    app1 = make_app(tmp_path, "hops1.sqlite", TRUSTED_PROXY_HOPS=1)
    assert isinstance(app1.wsgi_app, ProxyFix)

    for bad in (-1, 4, True, False, "1", 1.5):
        with pytest.raises(ValueError, match="TRUSTED_PROXY_HOPS"):
            make_app(tmp_path, f"bad-{bad}.sqlite", TRUSTED_PROXY_HOPS=bad)


def test_cards_cookie_secure_derived_from_public_url_or_env(tmp_path, monkeypatch):
    monkeypatch.delenv("HANDANDFOOT_SECURE_COOKIE", raising=False)
    monkeypatch.delenv("CARDS_PUBLIC_URL", raising=False)
    https_app = make_app(tmp_path, "https.sqlite", CARDS_PUBLIC_URL="https://cards.shmem.dev")
    assert https_app.config["CARDS_COOKIE_SECURE"] is True

    http_app = make_app(tmp_path, "http.sqlite", CARDS_PUBLIC_URL="http://localhost:3000")
    assert http_app.config["CARDS_COOKIE_SECURE"] is False

    monkeypatch.setenv("HANDANDFOOT_SECURE_COOKIE", "1")
    env_app = make_app(tmp_path, "env.sqlite", CARDS_PUBLIC_URL="http://localhost:3000")
    assert env_app.config["CARDS_COOKIE_SECURE"] is True


def test_origin_enforcement_and_http_mutation_rate_limit(tmp_path):
    prod_like = make_app(
        tmp_path,
        "origin.sqlite",
        TESTING=False,
        RATE_LIMIT_ENABLED=True,
        HTTP_MUTATION_RATE_LIMIT=3,
        GAME_CREATIONS_PER_MINUTE=10,
    )
    http = prod_like.test_client()
    csrf = http.get(ROOT + "/session").json["csrf"]
    # Missing Origin is rejected when TESTING is False.
    missing_origin = http.post(
        ROOT + "/rooms",
        headers={"X-Handandfoot-CSRF": csrf},
        json={"name": "Emily", "capacity": 2, "scoringMode": "individual", "playMode": "online"},
    )
    assert missing_origin.status_code == 403

    # Good Origin passes up to HTTP_MUTATION_RATE_LIMIT, then returns 429 RATE_LIMITED.
    headers = {"X-Handandfoot-CSRF": csrf, "Origin": "http://localhost:3004"}
    for idx in range(2):
        res = http.post(
            ROOT + "/rooms",
            headers=headers,
            json={"name": f"Player {idx}", "capacity": 2, "scoringMode": "individual", "playMode": "online"},
        )
        assert res.status_code == 200
    limited = http.post(
        ROOT + "/rooms",
        headers=headers,
        json={"name": "TooFast", "capacity": 2, "scoringMode": "individual", "playMode": "online"},
    )
    assert limited.status_code == 429
    assert limited.json["code"] == "RATE_LIMITED"
    assert limited.headers["Retry-After"] == "60"


def test_socket_subscribe_rate_limit_and_disconnect_cleanup(tmp_path):
    app = make_app(tmp_path, "socket_rate.sqlite")
    http, headers = client(app)
    room = create(http, headers)
    socketio = app.extensions["socketio"]
    sock = socketio.test_client(
        app,
        namespace=NAMESPACE,
        flask_test_client=http,
        auth={"csrf": headers["X-Handandfoot-CSRF"]},
        headers={"Origin": "http://127.0.0.1:3004"},
    )
    assert sock.is_connected(NAMESPACE)
    for _ in range(SOCKET_RATE_LIMIT):
        reply = sock.emit("handandfoot:subscribe", {"code": room["code"]}, namespace=NAMESPACE, callback=True)
        assert reply == {"ok": True}
    blocked = sock.emit("handandfoot:subscribe", {"code": room["code"]}, namespace=NAMESPACE, callback=True)
    assert blocked["code"] == "RATE_LIMITED"
    sock.disconnect(namespace=NAMESPACE)
    fresh = socketio.test_client(
        app,
        namespace=NAMESPACE,
        flask_test_client=http,
        auth={"csrf": headers["X-Handandfoot-CSRF"]},
        headers={"Origin": "http://127.0.0.1:3004"},
    )
    assert fresh.emit("handandfoot:subscribe", {"code": room["code"]}, namespace=NAMESPACE, callback=True) == {"ok": True}
    fresh.disconnect(namespace=NAMESPACE)


def test_get_room_throttles_last_seen_db_writes(tmp_path):
    app = make_app(tmp_path, "throttle.sqlite")
    http, headers = client(app)
    room = create(http, headers, playMode="practice", capacity=2, scoringMode="individual")
    code = room["code"]
    statements = []

    def listener(connection, cursor, statement, parameters, context, many):
        statements.append(statement)

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", listener)
        try:
            for _ in range(4):
                res = http.get(f"{ROOT}/rooms/{code}")
                assert res.status_code == 200
            updates = [s for s in statements if s.lstrip().upper().startswith("UPDATE")]
            assert updates == []

            # Once lastSeen is older than LAST_SEEN_WRITE_INTERVAL, one write refreshes it.
            row = db.session.get(Room, code)
            data = copy.deepcopy(row.payload)
            data["game"]["players"][0]["lastSeen"] = time.time() - LAST_SEEN_WRITE_INTERVAL - 5
            row.payload = data
            db.session.commit()
            statements.clear()
            assert http.get(f"{ROOT}/rooms/{code}").status_code == 200
            updates = [s for s in statements if s.lstrip().upper().startswith("UPDATE")]
            assert len(updates) == 1
        finally:
            event.remove(db.engine, "before_cursor_execute", listener)


def test_project_avoids_deepcopy_and_expected_token_matches_projection(tmp_path, monkeypatch):
    app = make_app(tmp_path, "project.sqlite")
    http, headers = client(app)
    room = create(http, headers, playMode="practice", capacity=2, scoringMode="individual")
    code = room["code"]
    with app.app_context():
        game = copy.deepcopy(db.session.get(Room, code).payload["game"])
        assert engine.expected_token(game, game["players"][0]["id"]) == engine.project(game, game["players"][0]["id"])["token"]
        for seat in range(2):
            game = engine.apply(game, seat, {"type": "choose", "pile": 0})
        game["openingComplete"] = True
        assert engine.expected_token(game, game["players"][0]["id"]) == engine.project(game, game["players"][0]["id"])["token"]
        game = engine.apply(game, game["actor"], {"type": "draw"})
        assert engine.expected_token(game, game["players"][0]["id"]) == engine.project(game, game["players"][0]["id"])["token"]

        real_deepcopy = copy.deepcopy
        calls = []

        def tracked_deepcopy(value, *args, **kwargs):
            if isinstance(value, dict) and "cards" in value and "sides" in value:
                calls.append(value)
            return real_deepcopy(value, *args, **kwargs)

        monkeypatch.setattr(engine.copy, "deepcopy", tracked_deepcopy)
        projected = engine.project(game, game["players"][0]["id"])
        assert projected["phase"] == "play"
        assert calls == []


def test_sql_status_filtering_compiles_for_sqlite_and_postgres_and_lobby_has_draw_count(tmp_path):
    app = make_app(tmp_path, "sql.sqlite")
    http, headers = client(app)
    lobby_room = create(http, headers, playMode="online", capacity=2, scoringMode="individual")
    assert lobby_room["drawCount"] == 2
    playing = create(http, headers, playMode="practice", capacity=2, scoringMode="individual")
    closed = create(http, headers, playMode="practice", capacity=2, scoringMode="individual")
    assert move(http, headers, closed, "concede").status_code == 200

    with app.app_context():
        key = db.session.get(Room, playing["code"]).payload["players"][0]["key"]
        assert open_games(key) == 1
        active = http.get(ROOT + "/active").json["rooms"]
        assert [r["code"] for r in active] == [playing["code"]]

        # Verify JSON status filter compiles cleanly for both SQLite and PostgreSQL dialects.
        for predicate in (
            Room.payload["status"].as_string() == "playing",
            Room.payload["status"].as_string() == "lobby",
        ):
            stmt = db.select(Room.code).where(predicate)
            sqlite_sql = str(stmt.compile(dialect=sqlite.dialect()))
            pg_sql = str(stmt.compile(dialect=postgresql.dialect()))
            assert "JSON_EXTRACT" in sqlite_sql
            assert "->>" in pg_sql


def test_wins_leaderboard_tie_breaker_uses_username_and_works_without_room_lock(tmp_path):
    class FakeAccounts:
        def public_profiles(self, ids):
            names = {1: "Zara", 2: "alice", 3: "Alice"}
            return {
                uid: AccountIdentity(uid, names[uid], "cat", True)
                for uid in ids
                if uid in names
            }

    app = make_app(tmp_path, "tiebreak.sqlite", ACCOUNTS_PROVIDER=FakeAccounts(), GAME_ACCOUNT_TOKENS={"handandfoot": "k" * 32})
    with app.app_context():
        for uid in (1, 2, 3):
            db.session.add(
                MatchResult(
                    id=uuid.uuid4().hex,
                    completed_at=time.time(),
                    payload={
                        "code": "ABCDEF",
                        "mode": "individual",
                        "playMode": "practice",
                        "botDifficulty": "medium",
                        "players": [{"key": f"account:{uid}", "accountId": uid, "team": 0}],
                        "winners": [0],
                        "scores": [10000, 5000],
                        "history": [],
                    },
                )
            )
        db.session.commit()
        data = standings("medium", FakeAccounts())
        assert [(row["username"], row["games_won"]) for row in data["all_time"]] == [
            ("alice", 1),
            ("Alice", 1),
            ("Zara", 1),
        ]
