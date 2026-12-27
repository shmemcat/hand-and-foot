"""Wave 3 hardening, scaling, query filtering, and optimization regression tests."""

import copy
from pathlib import Path
import time
import uuid

import pytest
from sqlalchemy import event
from sqlalchemy.dialects import postgresql, sqlite
from werkzeug.middleware.proxy_fix import ProxyFix

from handandfoot_server import engine
from handandfoot_server.account_contracts import AccountIdentity
from handandfoot_server.application import (
    LAST_SEEN_WRITE_INTERVAL,
    MAX_SOCKET_CONNECTIONS,
    NAMESPACE,
    ROOT,
    SOCKET_RATE_LIMIT,
    _bot_fallback_move,
    create_app,
)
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


def test_bot_fallback_move_replaces_red_three_when_stock_is_empty():
    game = engine.new_game(
        [
            {"id": "p1", "name": "Bot 1", "bot": True, "team": 0},
            {"id": "p2", "name": "Bot 2", "bot": True, "team": 1},
        ],
        "individual",
        seed=7,
    )
    for seat in (0, 1):
        game = engine.apply(game, seat, {"type": "choose", "pile": 0})
    game["openingComplete"] = True
    game = engine.apply(game, game["actor"], {"type": "draw"})
    seat = game["actor"]
    player = game["players"][seat]
    red_id = next(cid for cid, card in game["cards"].items() if card["redThree"])
    normal_id = next(cid for cid, card in game["cards"].items() if not card["redThree"])

    def prepare_empty_stock_case(base, *, opened, in_foot, keep_ids):
        state = copy.deepcopy(base)
        # Move all stock and seat hand cards into discard, then move keep_ids cleanly into seat hand.
        state["discard"].extend(state["stock"])
        state["stock"] = []
        state["discard"].extend(state["players"][seat]["hand"])
        state["players"][seat]["hand"] = []
        for cid in keep_ids:
            for zone in [
                state["discard"],
                state["replaced"],
                *(p["hand"] for p in state["players"]),
                *(p["foot"] for p in state["players"]),
                *(p["redThrees"] for p in state["players"]),
            ]:
                if cid in zone:
                    zone.remove(cid)
                    break
            state["players"][seat]["hand"].append(cid)
        state["sides"][player["team"]]["opened"] = opened
        state["players"][seat]["inFoot"] = in_foot
        return state

    # Case (a): stock empty, opened=True, inFoot=True with 2 cards and no going-out books.
    case_a = prepare_empty_stock_case(game, opened=True, in_foot=True, keep_ids=[red_id, normal_id])
    move_a = _bot_fallback_move(case_a, seat)
    assert move_a == {"type": "red_three", "cardId": red_id, "expose": False}
    after_a = engine.apply(case_a, seat, move_a)
    assert after_a["phase"] == "scoring"

    # Case (b): stock empty, opened=False, only a red three in hand.
    case_b = prepare_empty_stock_case(game, opened=False, in_foot=False, keep_ids=[red_id])
    move_b = _bot_fallback_move(case_b, seat)
    assert move_b == {"type": "red_three", "cardId": red_id, "expose": False}
    after_b = engine.apply(case_b, seat, move_b)
    assert after_b["phase"] == "scoring"


def test_socket_connect_missing_auth_skips_http_rate_limit_and_handles_non_ascii(tmp_path):
    prod_like = make_app(
        tmp_path,
        "socket_guard.sqlite",
        TESTING=False,
        RATE_LIMIT_ENABLED=True,
        HTTP_MUTATION_RATE_LIMIT=2,
        GAME_CREATIONS_PER_MINUTE=10,
        GAME_ACCOUNT_TOKENS={"handandfoot": "k" * 32},
    )
    http = prod_like.test_client()
    csrf = http.get(ROOT + "/session").json["csrf"]
    socketio = prod_like.extensions["socketio"]

    # Missing/empty/malformed/non-ASCII auth on Socket.IO connect must reject cleanly
    # without consuming HTTP mutation rate-limit slots or raising GameLimit/TypeError.
    for bad_auth in (None, {}, {"csrf": None}, {"csrf": "é"}, {"csrf": "\ud800"}, "not-a-dict"):
        sock = socketio.test_client(
            prod_like,
            namespace=NAMESPACE,
            flask_test_client=http,
            auth=bad_auth,
            headers={"Origin": "http://localhost:3004"},
        )
        assert not sock.is_connected(NAMESPACE)

    # All HTTP_MUTATION_RATE_LIMIT slots must still be available.
    headers = {"X-Handandfoot-CSRF": csrf, "Origin": "http://localhost:3004"}
    for idx in range(2):
        res = http.post(
            ROOT + "/rooms",
            headers=headers,
            json={"name": f"Player {idx}", "capacity": 2, "scoringMode": "individual", "playMode": "online"},
        )
        assert res.status_code == 200

    # Even once HTTP rate limit is exhausted, empty socket auth still rejects cleanly (no uncaught GameLimit).
    exhausted = socketio.test_client(
        prod_like,
        namespace=NAMESPACE,
        flask_test_client=http,
        auth={},
        headers={"Origin": "http://localhost:3004"},
    )
    assert not exhausted.is_connected(NAMESPACE)

    # Non-ASCII CSRF header returns 403 and non-ASCII internal Authorization token returns 401, not 500 TypeError.
    fresh_app = make_app(tmp_path, "non_ascii.sqlite", GAME_ACCOUNT_TOKENS={"handandfoot": "k" * 32})
    fresh_http = fresh_app.test_client()
    fresh_http.get(ROOT + "/session")
    bad_csrf = fresh_http.post(
        ROOT + "/rooms",
        headers={"X-Handandfoot-CSRF": "é", "Origin": "http://localhost:3004"},
        json={"name": "Emily", "capacity": 2, "scoringMode": "individual", "playMode": "online"},
    )
    assert bad_csrf.status_code == 403

    bad_cleanup = fresh_http.post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers={"X-Cards-Service": "accounts", "Authorization": "Bearer é"},
        json={"user_id": 1, "request_id": "a" * 32},
    )
    assert bad_cleanup.status_code == 401


def test_max_socket_connections_cap_and_dockerfile_thread_headroom(tmp_path, monkeypatch):
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(encoding="utf-8")
    assert '"--threads", "128"' in dockerfile
    assert MAX_SOCKET_CONNECTIONS == 96
    assert 128 - MAX_SOCKET_CONNECTIONS >= 32

    monkeypatch.setenv("HANDANDFOOT_MAX_SOCKET_CONNECTIONS", "7")
    env_app = make_app(tmp_path, "env_cap.sqlite")
    assert env_app.config["MAX_SOCKET_CONNECTIONS"] == 7
    monkeypatch.delenv("HANDANDFOOT_MAX_SOCKET_CONNECTIONS")

    for bad in (0, -1, True, False, "10"):
        with pytest.raises(ValueError, match="MAX_SOCKET_CONNECTIONS"):
            make_app(tmp_path, f"bad_cap_{bad}.sqlite", MAX_SOCKET_CONNECTIONS=bad)

    app = make_app(tmp_path, "socket_cap.sqlite", MAX_SOCKET_CONNECTIONS=2)
    http, headers = client(app)
    socketio = app.extensions["socketio"]
    active = app.extensions["active_sockets"]

    def connect(auth=None):
        return socketio.test_client(
            app,
            namespace=NAMESPACE,
            flask_test_client=http,
            auth={"csrf": headers["X-Handandfoot-CSRF"]} if auth is None else auth,
            headers={"Origin": "http://127.0.0.1:3004"},
        )

    first = connect()
    second = connect()
    assert first.is_connected(NAMESPACE)
    assert second.is_connected(NAMESPACE)
    assert len(active) == 2

    # Excess connections are rejected cleanly while HTTP endpoints remain responsive.
    third = connect()
    assert not third.is_connected(NAMESPACE)
    assert len(active) == 2
    assert http.get("/ready").status_code == 200
    assert http.get(ROOT + "/session").status_code == 200
    assert http.get(ROOT + "/active").status_code == 200

    # Disconnecting frees a slot; failed auth attempts must not leak a slot.
    first.disconnect(namespace=NAMESPACE)
    assert len(active) == 1

    rejected = connect(auth={})
    assert not rejected.is_connected(NAMESPACE)
    assert len(active) == 1

    fourth = connect()
    assert fourth.is_connected(NAMESPACE)
    assert len(active) == 2

    second.disconnect(namespace=NAMESPACE)
    fourth.disconnect(namespace=NAMESPACE)
    assert len(active) == 0


def test_account_and_user_state_use_flask_g_without_mutating_request_environ(tmp_path):
    from flask import request as flask_request
    from handandfoot_server import account_remote

    calls = 0

    class CountingAccounts(account_remote.RemoteAccounts):
        def _call(self, path, data, browser=False):
            nonlocal calls
            calls += 1
            return {
                "version": 1,
                "user": {
                    "id": calls,
                    "username": f"User{calls}",
                    "profile_icon": "cat",
                    "email_verified": True,
                },
                "session": {"csrf_token": f"csrf-{calls}"},
                "valid_origin": True,
                "valid_csrf": True,
            }

    accounts = CountingAccounts("http://127.0.0.1:5678", "handandfoot-game", "private-token-" * 4)
    app = make_app(
        tmp_path,
        "flask_g.sqlite",
        CARDS_COOKIE_SECURE=False,
        ACCOUNTS_PROVIDER=accounts,
        GAME_ACCOUNT_TOKENS={"handandfoot": "k" * 32},
    )

    shared_environ = {
        "wsgi.url_scheme": "http",
        "SERVER_NAME": "localhost",
        "SERVER_PORT": "5104",
        "REQUEST_METHOD": "GET",
        "PATH_INFO": ROOT + "/session",
        "HTTP_COOKIE": "cards_session=opaque-session",
    }

    with app.request_context(shared_environ):
        assert accounts.cookie_user().id == 1
        assert accounts.cookie_user().id == 1  # cached within the same request context
        assert "cards.remote_accounts" not in flask_request.environ
        assert "handandfoot.user" not in flask_request.environ

    # A second event/request context reusing the exact same WSGI environ gets a fresh flask.g.
    with app.request_context(shared_environ):
        assert accounts.cookie_user().id == 2
        assert "cards.remote_accounts" not in flask_request.environ
        assert "handandfoot.user" not in flask_request.environ

    assert "cards.remote_accounts" not in shared_environ
    assert "handandfoot.user" not in shared_environ
