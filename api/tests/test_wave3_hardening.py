"""Wave 3 hardening, scaling, query filtering, and optimization regression tests."""

import copy
import http.client
import json
from pathlib import Path
import threading
import time
import uuid

import pytest
import simple_websocket
from sqlalchemy import event
from sqlalchemy.dialects import postgresql, sqlite
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.serving import make_server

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
    assert https_app.config["SESSION_COOKIE_SECURE"] is True

    http_app = make_app(tmp_path, "http.sqlite", CARDS_PUBLIC_URL="http://localhost:3000")
    assert http_app.config["CARDS_COOKIE_SECURE"] is False
    assert http_app.config["SESSION_COOKIE_SECURE"] is False

    override_app = make_app(tmp_path, "override.sqlite", CARDS_PUBLIC_URL="https://cards.shmem.dev", SESSION_COOKIE_SECURE=False)
    assert override_app.config["CARDS_COOKIE_SECURE"] is True
    assert override_app.config["SESSION_COOKIE_SECURE"] is False

    monkeypatch.setenv("HANDANDFOOT_SECURE_COOKIE", "1")
    env_app = make_app(tmp_path, "env.sqlite", CARDS_PUBLIC_URL="http://localhost:3000")
    assert env_app.config["CARDS_COOKIE_SECURE"] is True
    assert env_app.config["SESSION_COOKIE_SECURE"] is True


def test_origin_enforcement_and_http_mutation_rate_limit(tmp_path):
    prod_like = make_app(
        tmp_path,
        "origin.sqlite",
        TESTING=False,
        CARDS_PUBLIC_URL="http://localhost:3004",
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
        CARDS_PUBLIC_URL="http://localhost:3004",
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


def _eio_open(http, headers=None):
    res = http.get(
        "/hand-and-foot/socket.io/?EIO=4&transport=polling",
        headers=headers or {"Origin": "http://127.0.0.1:3004"},
    )
    if res.status_code != 200:
        return res, None
    body = res.get_data(as_text=True)
    first_packet = body.split("\x1e", 1)[0]
    assert first_packet.startswith("0")
    payload = json.loads(first_packet[1:])
    return res, payload["sid"]


def _eio_send(http, sid, packet_text, headers=None):
    return http.post(
        f"/hand-and-foot/socket.io/?EIO=4&transport=polling&sid={sid}",
        data=packet_text,
        content_type="text/plain; charset=UTF-8",
        headers=headers or {"Origin": "http://127.0.0.1:3004"},
    )


def test_default_and_unknown_namespaces_rejected_and_eio_session_closed(tmp_path):
    app = make_app(tmp_path, "default_ns.sqlite", MAX_SOCKET_CONNECTIONS=2)
    socketio = app.extensions["socketio"]
    eio = socketio.server.eio
    active = app.extensions["active_sockets"]
    try:
        http, headers = client(app)

        # Default "/" namespace via SocketIOTestClient is explicitly rejected.
        default_sock = socketio.test_client(app, flask_test_client=http, headers={"Origin": "http://127.0.0.1:3004"})
        assert not default_sock.is_connected("/")
        assert not default_sock.is_connected(NAMESPACE)
        assert active == set()
        assert len(eio.sockets) == 0

        # Raw Engine.IO handshake followed by Socket.IO CONNECT to "/" closes eio_sid immediately.
        res, sid_default = _eio_open(http)
        assert res.status_code == 200
        assert len(eio.sockets) == 1
        assert _eio_send(http, sid_default, "40").status_code == 200
        assert len(eio.sockets) == 0
        assert sid_default not in socketio.server.environ
        assert active == set()
        assert http.get(f"/hand-and-foot/socket.io/?EIO=4&transport=polling&sid={sid_default}").status_code == 400

        # Unknown namespace connect also rejects and tears down the Engine.IO session.
        res, sid_unknown = _eio_open(http)
        assert res.status_code == 200
        assert _eio_send(http, sid_unknown, "40/other").status_code == 200
        assert len(eio.sockets) == 0
        assert sid_unknown not in socketio.server.environ

        # Rejected /hand-and-foot connect (missing CSRF) also tears down the Engine.IO session.
        res, sid_bad_auth = _eio_open(http)
        assert res.status_code == 200
        assert _eio_send(http, sid_bad_auth, f"40{NAMESPACE},{{}}").status_code == 200
        assert len(eio.sockets) == 0
        assert sid_bad_auth not in socketio.server.environ
        assert active == set()

        # A valid /hand-and-foot connection stays open even if the client probes "/" on the same eio_sid.
        res, sid_valid = _eio_open(http)
        assert res.status_code == 200
        auth_json = json.dumps({"csrf": headers["X-Handandfoot-CSRF"]})
        assert _eio_send(http, sid_valid, f"40{NAMESPACE},{auth_json}").status_code == 200
        assert len(eio.sockets) == 1
        assert len(active) == 1
        assert socketio.server.manager.sid_from_eio_sid(sid_valid, NAMESPACE) is not None

        assert _eio_send(http, sid_valid, "40").status_code == 200
        assert socketio.server.manager.sid_from_eio_sid(sid_valid, "/") is None
        assert socketio.server.manager.sid_from_eio_sid(sid_valid, NAMESPACE) is not None
        assert len(eio.sockets) == 1
        assert len(active) == 1

        # Clean Engine.IO close tears down both layers.
        assert _eio_send(http, sid_valid, "1").status_code == 200
        assert len(eio.sockets) == 0
        assert len(active) == 0
    finally:
        socketio.server.shutdown()


def test_engineio_layer_enforces_max_socket_connections_and_blocks_excess_handshakes(tmp_path):
    app = make_app(tmp_path, "eio_cap.sqlite", MAX_SOCKET_CONNECTIONS=1)
    socketio = app.extensions["socketio"]
    eio = socketio.server.eio
    active = app.extensions["active_sockets"]
    try:
        http, headers = client(app)

        # Attack 1: idle raw Engine.IO handshake without sending 40/hand-and-foot consumes the single slot.
        res1, sid1 = _eio_open(http)
        assert res1.status_code == 200
        assert len(eio.sockets) == 1
        assert len(active) == 0

        # Additional polling handshake is rejected with HTTP 503 before creating an Engine.IO session.
        res2, sid2 = _eio_open(http)
        assert res2.status_code == 503
        assert sid2 is None
        assert res2.get_json()["code"] == "SOCKET_CAPACITY"
        assert len(eio.sockets) == 1

        # Additional direct WebSocket handshake is also rejected with HTTP 503 before upgrading.
        ws_res = http.get(
            "/hand-and-foot/socket.io/?EIO=4&transport=websocket",
            headers={
                "Origin": "http://127.0.0.1:3004",
                "Upgrade": "websocket",
                "Connection": "Upgrade",
            },
        )
        assert ws_res.status_code == 503
        assert ws_res.get_json()["code"] == "SOCKET_CAPACITY"
        assert len(eio.sockets) == 1

        # HTTP health and API endpoints remain responsive while sockets are at capacity.
        assert http.get("/ready").status_code == 200
        assert http.get(ROOT + "/session").status_code == 200

        # Attack 2: rejected namespace connect on sid1 immediately closes sid1 and frees capacity.
        assert _eio_send(http, sid1, f"40{NAMESPACE},{{}}").status_code == 200
        assert len(eio.sockets) == 0
        assert len(active) == 0

        # Legitimate client can now connect and holds the single Engine.IO + namespace slot.
        res3, sid3 = _eio_open(http)
        assert res3.status_code == 200
        auth_json = json.dumps({"csrf": headers["X-Handandfoot-CSRF"]})
        assert _eio_send(http, sid3, f"40{NAMESPACE},{auth_json}").status_code == 200
        assert len(eio.sockets) == 1
        assert len(active) == 1

        # Excess handshake while legitimate client is connected returns 503 and never grows eio.sockets.
        res4, sid4 = _eio_open(http)
        assert res4.status_code == 503
        assert sid4 is None
        assert len(eio.sockets) == 1

        # Closing sid3 releases the slot.
        assert _eio_send(http, sid3, "1").status_code == 200
        assert len(eio.sockets) == 0
        assert len(active) == 0

        res5, sid5 = _eio_open(http)
        assert res5.status_code == 200
        assert len(eio.sockets) == 1
        assert _eio_send(http, sid5, "1").status_code == 200
        assert len(eio.sockets) == 0
    finally:
        socketio.server.shutdown()


def test_engineio_cap_is_enforced_under_concurrent_handshakes(tmp_path):
    app = make_app(tmp_path, "eio_concurrent.sqlite", MAX_SOCKET_CONNECTIONS=2)
    socketio = app.extensions["socketio"]
    eio = socketio.server.eio
    barrier = threading.Barrier(6)
    statuses = []
    status_lock = threading.Lock()

    def attempt():
        local_client = app.test_client()
        barrier.wait()
        res, _ = _eio_open(local_client)
        with status_lock:
            statuses.append(res.status_code)

    try:
        threads = [threading.Thread(target=attempt) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert statuses.count(200) == 2
        assert statuses.count(503) == 4
        assert len(eio.sockets) == 2
    finally:
        socketio.server.shutdown()


def _raw_http_get(port, path, headers):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, body
    finally:
        conn.close()


def _wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_malformed_websocket_upgrade_returns_400_and_never_leaks_eio_sessions(tmp_path):
    app = make_app(tmp_path, "malformed_ws.sqlite", MAX_SOCKET_CONNECTIONS=2)
    socketio = app.extensions["socketio"]
    sio = socketio.server
    eio = sio.eio
    active = app.extensions["active_sockets"]
    server = make_server("127.0.0.1", 0, app, threaded=True)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ws_path = "/hand-and-foot/socket.io/?EIO=4&transport=websocket"
    polling_path = "/hand-and-foot/socket.io/?EIO=4&transport=polling"
    ws_url = f"ws://127.0.0.1:{port}{ws_path}"

    try:
        # 1. WSGI check: malformed WebSocket upgrade headers return 400 with no session leak.
        for headers in (
            {"Upgrade": "websocket"},
            {"Upgrade": "websocket", "Connection": "keep-alive"},
            {"Connection": "Upgrade"},
        ):
            wsgi_resp = app.test_client().get(ws_path, headers=headers)
            assert wsgi_resp.status_code == 400
            assert len(eio.sockets) == 0
            assert len(sio.environ) == 0
            assert len(active) == 0

        # 2. Live server: missing/non-upgrade Connection header returns 400 and never leaks.
        for headers in (
            {"Upgrade": "websocket"},
            {"Upgrade": "websocket", "Connection": "keep-alive"},
        ):
            status, _body = _raw_http_get(port, ws_path, headers)
            assert status == 400
            assert len(eio.sockets) == 0
            assert len(sio.environ) == 0
            assert len(active) == 0

        # 3. Live server: Upgrade: websocket + Connection: Upgrade without valid Sec-WebSocket-*
        #    headers returns 400 (not 500) and cleans up any newly created Engine.IO session.
        for headers in (
            {"Upgrade": "websocket", "Connection": "Upgrade"},
            {"Upgrade": "websocket", "Connection": "keep-alive, Upgrade", "Sec-WebSocket-Version": "13"},
            {"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="},
            {
                "Upgrade": "websocket",
                "Connection": "Upgrade",
                "Sec-WebSocket-Version": "99",
                "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            },
        ):
            status, _body = _raw_http_get(port, ws_path, headers)
            assert status == 400
            assert len(eio.sockets) == 0
            assert len(sio.environ) == 0
            assert len(active) == 0

        # 4. Under MAX_SOCKET_CONNECTIONS=2, subsequent legitimate polling + WebSocket connects succeed.
        poll_status, poll_body = _raw_http_get(port, polling_path, {})
        assert poll_status == 200
        assert poll_body.startswith(b"0")
        assert len(eio.sockets) == 1

        ws_client = simple_websocket.Client.connect(ws_url)
        try:
            open_pkt = ws_client.receive(timeout=2)
            assert open_pkt.startswith("0")
            assert len(eio.sockets) == 2
        finally:
            if ws_client.connected:
                ws_client.close()
        assert _wait_for(lambda: len(eio.sockets) == 1)
    finally:
        for sid, sock in list(eio.sockets.items()):
            eio.sockets.pop(sid, None)
            sock.close(wait=False, abort=True)
        socketio.server.shutdown()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _raw_http_get_with_headers(port, path, headers, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, dict(resp.getheaders()), body
    finally:
        conn.close()


def test_existing_sid_malformed_and_duplicate_websocket_upgrades_return_400(tmp_path):
    from wsproto.utilities import RemoteProtocolError

    app = make_app(tmp_path, "existing_sid_ws.sqlite", MAX_SOCKET_CONNECTIONS=4)
    socketio = app.extensions["socketio"]
    sio = socketio.server
    eio = sio.eio
    active = app.extensions["active_sockets"]
    server = make_server("127.0.0.1", 0, app, threaded=True)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        sess_status, sess_headers, sess_body = _raw_http_get_with_headers(port, ROOT + "/session", {})
        assert sess_status == 200
        csrf = json.loads(sess_body.decode("utf-8"))["csrf"]
        cookie_header = sess_headers.get("Set-Cookie", "").split(";", 1)[0]
        assert cookie_header

        poll_status, poll_body = _raw_http_get(
            port,
            "/hand-and-foot/socket.io/?EIO=4&transport=polling",
            {"Origin": "http://127.0.0.1:3004", "Cookie": cookie_header},
        )
        assert poll_status == 200
        first_packet = poll_body.decode("utf-8").split("\x1e", 1)[0]
        assert first_packet.startswith("0")
        poll_sid = json.loads(first_packet[1:])["sid"]
        assert poll_sid in eio.sockets
        assert not eio.sockets[poll_sid].upgraded
        assert not eio.sockets[poll_sid].upgrading

        ws_sid_path = f"/hand-and-foot/socket.io/?EIO=4&transport=websocket&sid={poll_sid}"
        poll_sid_path = f"/hand-and-foot/socket.io/?EIO=4&transport=polling&sid={poll_sid}"

        # 1. transport=websocket on existing sid without valid Connection: Upgrade returns 400
        #    immediately (never blocks in socket.poll()) and leaves the polling session intact.
        for headers in (
            {"Upgrade": "websocket"},
            {"Upgrade": "websocket", "Connection": "keep-alive"},
            {},
        ):
            started = time.monotonic()
            status, resp_headers, _body = _raw_http_get_with_headers(port, ws_sid_path, headers, timeout=1.5)
            elapsed = time.monotonic() - started
            assert status == 400
            assert elapsed < 1.0
            assert resp_headers.get("Cache-Control") == "no-store"
            assert resp_headers.get("X-Content-Type-Options") == "nosniff"
            assert poll_sid in eio.sockets
            assert not eio.sockets[poll_sid].closed
            assert not eio.sockets[poll_sid].upgraded
            assert not eio.sockets[poll_sid].upgrading

        # 2. Malformed WebSocket upgrade headers on existing polling sid (both transport=websocket
        #    and transport=polling) return 400 (never 500) and keep sock.upgrading False.
        malformed_upgrade_headers = (
            {"Upgrade": "websocket", "Connection": "Upgrade"},
            {"Upgrade": "websocket", "Connection": "keep-alive, Upgrade", "Sec-WebSocket-Version": "13"},
            {"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="},
            {
                "Upgrade": "websocket",
                "Connection": "Upgrade",
                "Sec-WebSocket-Version": "99",
                "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            },
        )
        for path in (ws_sid_path, poll_sid_path):
            for headers in malformed_upgrade_headers:
                status, resp_headers, _body = _raw_http_get_with_headers(port, path, headers, timeout=1.5)
                assert status == 400
                assert resp_headers.get("Cache-Control") == "no-store"
                assert resp_headers.get("X-Content-Type-Options") == "nosniff"
                assert poll_sid in eio.sockets
                assert not eio.sockets[poll_sid].closed
                assert not eio.sockets[poll_sid].upgraded
                assert not eio.sockets[poll_sid].upgrading

        # 3. RemoteProtocolError raised mid-upgrade clears sock.upgrading and returns 400.
        poll_sock = eio.sockets[poll_sid]
        orig_upgrade = poll_sock._upgrade_websocket

        def fail_upgrade(_environ, _start_response):
            poll_sock.upgrading = True
            raise RemoteProtocolError("Simulated bad WebSocket handshake")

        poll_sock._upgrade_websocket = fail_upgrade
        try:
            status, resp_headers, _body = _raw_http_get_with_headers(
                port,
                ws_sid_path,
                {
                    "Upgrade": "websocket",
                    "Connection": "Upgrade",
                    "Sec-WebSocket-Version": "13",
                    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
                },
                timeout=1.5,
            )
            assert status == 400
            assert resp_headers.get("Cache-Control") == "no-store"
            assert resp_headers.get("X-Content-Type-Options") == "nosniff"
            assert poll_sock.upgrading is False
            assert poll_sock.upgraded is False
        finally:
            poll_sock._upgrade_websocket = orig_upgrade

        # 4. Legitimate polling-to-WebSocket upgrade on that same sid still succeeds cleanly.
        upgrade_url = f"ws://127.0.0.1:{port}{ws_sid_path}"
        ws_upgraded = simple_websocket.Client.connect(
            upgrade_url,
            headers={"Origin": "http://127.0.0.1:3004", "Cookie": cookie_header},
        )
        try:
            ws_upgraded.send("2probe")
            assert ws_upgraded.receive(timeout=2) == "3probe"
            ws_upgraded.send("5")
            assert _wait_for(lambda: poll_sid in eio.sockets and eio.sockets[poll_sid].upgraded)

            ws_upgraded.send(f'40{NAMESPACE},{json.dumps({"csrf": csrf})}')
            reply = ws_upgraded.receive(timeout=2)
            if reply == "6":
                reply = ws_upgraded.receive(timeout=2)
            assert reply.startswith(f"40{NAMESPACE},")
            assert _wait_for(lambda: len(active) == 1)

            # 5. Duplicate WebSocket upgrade on already-upgraded sid returns 400 without dropping session.
            valid_upgrade_headers = {
                "Upgrade": "websocket",
                "Connection": "Upgrade",
                "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            }
            for dup_path in (ws_sid_path, poll_sid_path):
                status, resp_headers, _body = _raw_http_get_with_headers(port, dup_path, valid_upgrade_headers)
                assert status == 400
                assert resp_headers.get("Cache-Control") == "no-store"
                assert resp_headers.get("X-Content-Type-Options") == "nosniff"
            assert poll_sid in eio.sockets
            assert eio.sockets[poll_sid].upgraded
            assert len(active) == 1
        finally:
            if ws_upgraded.connected:
                ws_upgraded.close()
    finally:
        for sid, sock in list(eio.sockets.items()):
            eio.sockets.pop(sid, None)
            sock.close(wait=False, abort=True)
        socketio.server.shutdown()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
