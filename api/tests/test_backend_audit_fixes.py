"""Targeted regression tests for backend audit findings (#742-1..#742-9, #758-1..#758-5, #767-1..#767-3, #775-1..#775-2)."""

import copy
import http.cookiejar
import inspect
import json
import threading
import time
import urllib.request
import uuid

import pytest
import simple_websocket
from werkzeug.serving import make_server

from handandfoot_server import bots, engine
from handandfoot_server.account_contracts import AccountIdentity
from handandfoot_server.application import (
    LOBBY_RECONNECT_SECONDS,
    NAMESPACE,
    ROOT,
    create_app,
)
from handandfoot_server.leaderboard import (
    achievement_rankings,
    invalidate_leaderboard_cache,
    standings,
)
from handandfoot_server.models import AchievementUnlock, DeletedAccount, MatchResult, Receipt, Room, db
from handandfoot_server.storage_cleanup import (
    ABANDONED_ACCOUNT_PRACTICE_SECONDS,
    ABANDONED_PRACTICE_SECONDS,
    cleanup_closed_games,
)
from test_accounts import Accounts, sign_in
from test_play_modes import confirm, prepare_last_round
from test_service import client, create, move


def make_app(tmp_path, name="audit.sqlite", *, with_accounts=False, **extra):
    config = {
        "TESTING": True,
        "START_WORKER": False,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / name}",
        "SECRET_KEY": "test-secret-" * 4,
    }
    provider = None
    if with_accounts:
        provider = Accounts()
        config["ACCOUNTS_PROVIDER"] = provider
        config["GAME_ACCOUNT_TOKENS"] = {"handandfoot": "callback-key-" * 4}
    config.update(extra)
    app = create_app(config)
    if provider is not None:
        provider.app = app
    return app


def _connect_socket(app, http, headers):
    sock = app.extensions["socketio"].test_client(
        app,
        namespace=NAMESPACE,
        flask_test_client=http,
        auth={"csrf": headers["X-Handandfoot-CSRF"]},
        headers={"Origin": "http://127.0.0.1:3004"},
    )
    assert sock.is_connected(NAMESPACE)
    return sock


def _run_while_room_lock_held(app, fn, *, max_elapsed=0.5):
    lock_acquired = threading.Event()
    release_lock = threading.Event()
    lock_released = threading.Event()
    holder_timed_out = [False]

    def hold_lock():
        with app.extensions["room_lock"]:
            lock_acquired.set()
            if not release_lock.wait(timeout=5.0):
                holder_timed_out[0] = True
        lock_released.set()

    holder = threading.Thread(target=hold_lock)
    holder.start()
    assert lock_acquired.wait(timeout=2.0)
    try:
        start = time.monotonic()
        result = fn()
        elapsed = time.monotonic() - start
        assert not holder_timed_out[0], "room_lock holder timed out before request completed"
        assert not lock_released.is_set(), "room_lock was released before request completed"
        assert elapsed < max_elapsed, f"request took {elapsed:.3f}s while room_lock was held"
        return result
    finally:
        release_lock.set()
        holder.join(timeout=2.0)
        assert not holder.is_alive()


def _eio_open(http, headers=None, environ_base=None):
    kwargs = {"headers": headers if headers is not None else {"Origin": "http://127.0.0.1:3004"}}
    if environ_base is not None:
        kwargs["environ_base"] = environ_base
    res = http.get("/hand-and-foot/socket.io/?EIO=4&transport=polling", **kwargs)
    if res.status_code != 200:
        return res, None
    first_packet = res.get_data(as_text=True).split("\x1e", 1)[0]
    assert first_packet.startswith("0")
    return res, json.loads(first_packet[1:])["sid"]


def _eio_send(http, sid, packet_text, headers=None, environ_base=None):
    kwargs = {
        "data": packet_text,
        "content_type": "text/plain; charset=UTF-8",
        "headers": headers if headers is not None else {"Origin": "http://127.0.0.1:3004"},
    }
    if environ_base is not None:
        kwargs["environ_base"] = environ_base
    return http.post(f"/hand-and-foot/socket.io/?EIO=4&transport=polling&sid={sid}", **kwargs)


# ---------------------------------------------------------------------------
# #742-1 [HIGH]: resolve_identity() marks disconnected guest away in live game
# ---------------------------------------------------------------------------

def test_resolve_identity_marks_guest_away_in_live_playing_game_and_prevents_softlock(tmp_path, monkeypatch):
    app = make_app(tmp_path, "fix1.sqlite", with_accounts=True)
    guest, guest_auth = client(app)
    bob, bob_auth = client(app)
    sign_in(bob, "2")

    # Guest and Bob create & start a 2-player online game and choose piles.
    game1 = create(guest, guest_auth, capacity=2, scoringMode="individual", playMode="online")
    code1 = game1["code"]
    assert bob.post(f"{ROOT}/rooms/{code1}/join", headers=bob_auth, json={"name": "Bob", "seat": 1}).status_code == 200
    started = move(guest, guest_auth, guest.get(f"{ROOT}/rooms/{code1}").json, "start").json
    assert move(guest, guest_auth, started, "choose", pile=0).status_code == 200
    bob_view = bob.get(f"{ROOT}/rooms/{code1}").json
    assert move(bob, bob_auth, bob_view, "choose", pile=1).status_code == 200

    guest_sock = _connect_socket(app, guest, guest_auth)
    bob_sock = _connect_socket(app, bob, bob_auth)
    assert guest_sock.emit("handandfoot:subscribe", {"code": code1}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert bob_sock.emit("handandfoot:subscribe", {"code": code1}, namespace=NAMESPACE, callback=True) == {"ok": True}
    bob_sock.get_received(NAMESPACE)

    # Guest also creates a waiting lobby, then signs into account:1.
    lobby2 = create(guest, guest_auth, capacity=2, scoringMode="individual", playMode="online")
    assert lobby2["status"] == "lobby"

    socketio = app.extensions["socketio"]
    orig_emit = socketio.emit
    emit_lock_states = []

    def track_emit(event, *args, **kwargs):
        if event == "handandfoot:updated":
            emit_lock_states.append((args[0]["code"], app.extensions["room_lock"]._is_owned()))
        return orig_emit(event, *args, **kwargs)

    monkeypatch.setattr(socketio, "emit", track_emit)

    guest.set_cookie("cards_session", "1")
    assert guest.get(ROOT + "/session").status_code == 200

    assert not guest_sock.is_connected(NAMESPACE)
    assert (code1, False) in emit_lock_states
    assert any(
        ev["name"] == "handandfoot:updated" and ev["args"][0]["code"] == code1
        for ev in bob_sock.get_received(NAMESPACE)
    )

    # Guest seat in GAME1 must now be away=True so Bob's opening_ready unblocks draw.
    after_bob = bob.get(f"{ROOT}/rooms/{code1}").json
    guest_player = next(p for p in after_bob["players"] if p["id"] != after_bob["viewerId"])
    assert guest_player["away"] is True

    ready_res = move(bob, bob_auth, after_bob, "opening_ready")
    assert ready_res.status_code == 200
    with app.app_context():
        row = db.session.get(Room, code1)
        data = copy.deepcopy(row.payload)
        game_state = data["game"]
        assert game_state["openingComplete"] is True
        assert not engine.opening_pending(game_state)
        game_state["actor"] = 1
        row.payload = data
        db.session.commit()
    bob_after = bob.get(f"{ROOT}/rooms/{code1}").json
    assert move(bob, bob_auth, bob_after, "draw").status_code == 200

    bob_sock.disconnect(namespace=NAMESPACE)


# ---------------------------------------------------------------------------
# #742-2 [HIGH]: zero background threads spawned in schedule_lobby_disconnect
# ---------------------------------------------------------------------------

def test_rapid_lobby_switching_spawns_zero_background_threads_and_sweeps_on_deadline(tmp_path, monkeypatch):
    app = make_app(tmp_path, "fix2.sqlite")
    now = [5000.0]
    monkeypatch.setattr("handandfoot_server.application.time.monotonic", lambda: now[0])
    spawned = []
    monkeypatch.setattr(app.extensions["socketio"], "start_background_task", lambda fn, *a, **kw: spawned.append(fn))

    http, headers = client(app)
    lobby1 = create(http, headers, playMode="online")
    lobby2 = create(http, headers, playMode="online")
    sock = _connect_socket(app, http, headers)

    for idx in range(20):
        target = lobby1["code"] if idx % 2 == 0 else lobby2["code"]
        assert sock.emit("handandfoot:subscribe", {"code": target}, namespace=NAMESPACE, callback=True) == {"ok": True}

    assert spawned == []
    assert len(app.extensions["lobby_departures"]) == 1

    sock.disconnect(namespace=NAMESPACE)
    assert spawned == []
    assert len(app.extensions["lobby_departures"]) == 2

    now[0] += LOBBY_RECONNECT_SECONDS + 1
    app.extensions["tick"]()
    with app.app_context():
        assert db.session.get(Room, lobby1["code"]).payload["status"] == "closed"
        assert db.session.get(Room, lobby2["code"]).payload["status"] == "closed"
    assert app.extensions["lobby_departures"] == {}
    assert app.extensions["empty_lobbies"] == {}


# ---------------------------------------------------------------------------
# #742-3 [HIGH]: per-IP Engine.IO cap, Origin/session gate, connect timeout
# ---------------------------------------------------------------------------

def test_engineio_per_ip_cap_respects_proxy_fix_and_allows_other_ips(tmp_path):
    app = make_app(
        tmp_path,
        "fix3_ip.sqlite",
        MAX_SOCKET_CONNECTIONS=10,
        MAX_SOCKET_CONNECTIONS_PER_IP=2,
        TRUSTED_PROXY_HOPS=1,
    )
    socketio = app.extensions["socketio"]
    eio = socketio.server.eio
    try:
        http = app.test_client()
        ip1_headers = {"Origin": "http://127.0.0.1:3004", "X-Forwarded-For": "203.0.113.10"}
        ip2_headers = {"Origin": "http://127.0.0.1:3004", "X-Forwarded-For": "203.0.113.20"}

        res1, sid1 = _eio_open(http, headers=ip1_headers)
        res2, sid2 = _eio_open(http, headers=ip1_headers)
        assert res1.status_code == 200 and res2.status_code == 200

        blocked, sid3 = _eio_open(http, headers=ip1_headers)
        assert blocked.status_code == 429
        assert sid3 is None
        assert blocked.get_json()["code"] == "SOCKET_IP_LIMIT"
        assert blocked.headers["Retry-After"] == "10"

        # Another IP is unaffected by IP 1 hitting its per-IP limit.
        other_res, other_sid = _eio_open(http, headers=ip2_headers)
        assert other_res.status_code == 200 and other_sid is not None
        assert len(eio.sockets) == 3

        # Closing one of IP 1's sessions frees its per-IP slot.
        assert _eio_send(http, sid1, "1", headers=ip1_headers).status_code == 200
        res4, sid4 = _eio_open(http, headers=ip1_headers)
        assert res4.status_code == 200 and sid4 is not None

        for sid, hdrs in ((sid2, ip1_headers), (sid4, ip1_headers), (other_sid, ip2_headers)):
            _eio_send(http, sid, "1", headers=hdrs)
        assert len(eio.sockets) == 0
    finally:
        socketio.server.shutdown()


def test_engineio_allows_fresh_visitor_without_session_cookie_and_enforces_origin_and_namespace_auth(tmp_path):
    app = make_app(
        tmp_path,
        "fix3_origin.sqlite",
        TESTING=False,
        CARDS_PUBLIC_URL="http://localhost:3004",
        MAX_SOCKET_CONNECTIONS=10,
        MAX_SOCKET_CONNECTIONS_PER_IP=4,
    )
    socketio = app.extensions["socketio"]
    eio = socketio.server.eio
    server = make_server("127.0.0.1", 0, app, threaded=True)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        unauthed = app.test_client()

        # Disallowed Origin is rejected before creating an Engine.IO session.
        bad_origin, sid = _eio_open(unauthed, headers={"Origin": "https://evil.example"})
        assert bad_origin.status_code in (400, 403) and sid is None
        assert len(eio.sockets) == 0

        # WebSocket upgrade without Origin is rejected in non-testing mode.
        ws_no_origin = unauthed.get(
            "/hand-and-foot/socket.io/?EIO=4&transport=websocket",
            headers={
                "Upgrade": "websocket",
                "Connection": "Upgrade",
                "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            },
        )
        assert ws_no_origin.status_code == 403
        assert len(eio.sockets) == 0

        # #758-1: Fresh visitor with NO handandfoot_session cookie gets polling (200) accepted,
        # while namespace CONNECT without valid session/CSRF is still rejected by socket_connect().
        fresh_poll, fresh_sid = _eio_open(unauthed, headers={"Origin": "http://localhost:3004"})
        assert fresh_poll.status_code == 200 and fresh_sid is not None
        assert _eio_send(
            unauthed,
            fresh_sid,
            f"40{NAMESPACE},{{}}",
            headers={"Origin": "http://localhost:3004"},
        ).status_code == 200
        assert len(app.extensions["active_sockets"]) == 0
        assert fresh_sid not in eio.sockets

        # #758-1: Fresh visitor with NO handandfoot_session cookie also gets WebSocket (101) accepted.
        ws_url = f"ws://127.0.0.1:{port}/hand-and-foot/socket.io/?EIO=4&transport=websocket"
        ws_client = simple_websocket.Client.connect(
            ws_url,
            headers={"Origin": "http://localhost:3004"},
        )
        try:
            open_pkt = ws_client.receive(timeout=2)
            assert open_pkt.startswith("0")
            # Namespace CONNECT without CSRF/session is still refused.
            ws_client.send(f"40{NAMESPACE},{{}}")
            reply = None
            try:
                for _ in range(4):
                    pkt = ws_client.receive(timeout=2)
                    if pkt == "2":
                        continue
                    reply = pkt
                    break
            except simple_websocket.ConnectionClosed:
                reply = None
            assert reply is None or reply == "1" or reply.startswith(f"44{NAMESPACE}")
        finally:
            if ws_client.connected:
                ws_client.close()
        deadline = time.monotonic() + 2.0
        while len(eio.sockets) > 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(eio.sockets) == 0
        assert len(app.extensions["active_sockets"]) == 0

        # Legitimate client with a signed /session cookie and allowed Origin connects cleanly.
        authed, headers = client(app)
        ok_res, ok_sid = _eio_open(authed, headers={"Origin": "http://localhost:3004"})
        assert ok_res.status_code == 200 and ok_sid is not None
        auth_pkt = f'40{NAMESPACE},{json.dumps({"csrf": headers["X-Handandfoot-CSRF"]})}'
        assert _eio_send(authed, ok_sid, auth_pkt, headers={"Origin": "http://localhost:3004"}).status_code == 200
        assert len(app.extensions["active_sockets"]) == 1
        assert _eio_send(authed, ok_sid, "1", headers={"Origin": "http://localhost:3004"}).status_code == 200
        assert len(eio.sockets) == 0
    finally:
        for eio_sid, sock in list(eio.sockets.items()):
            eio.sockets.pop(eio_sid, None)
            sock.close(wait=False, abort=True)
        socketio.server.shutdown()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_engineio_unauthenticated_namespace_timeout_reaps_idle_sessions(tmp_path, monkeypatch):
    now = [2000.0]
    monkeypatch.setattr("handandfoot_server.application.time.monotonic", lambda: now[0])
    app = make_app(
        tmp_path,
        "fix3_timeout.sqlite",
        MAX_SOCKET_CONNECTIONS=10,
        MAX_SOCKET_CONNECTIONS_PER_IP=2,
        SOCKET_CONNECT_TIMEOUT=10.0,
    )
    socketio = app.extensions["socketio"]
    eio = socketio.server.eio
    try:
        http, headers = client(app)

        # Open 1 authenticated session and 1 idle unauthenticated raw Engine.IO session.
        res_auth, sid_auth = _eio_open(http)
        assert res_auth.status_code == 200
        auth_pkt = f'40{NAMESPACE},{json.dumps({"csrf": headers["X-Handandfoot-CSRF"]})}'
        assert _eio_send(http, sid_auth, auth_pkt).status_code == 200

        res_idle, sid_idle = _eio_open(http)
        assert res_idle.status_code == 200
        assert len(eio.sockets) == 2

        # Before timeout, IP cap blocks a 3rd connection.
        now[0] += 5.0
        blocked, _ = _eio_open(http)
        assert blocked.status_code == 429

        # Once SOCKET_CONNECT_TIMEOUT passes, tick()/new connect reaps only the idle session.
        now[0] += 6.0
        reaped = app.extensions["prune_unauthed_sockets"]()
        assert reaped == 1
        assert sid_idle not in eio.sockets
        assert sid_auth in eio.sockets
        assert len(app.extensions["active_sockets"]) == 1

        # Fresh connection now succeeds immediately.
        res_new, sid_new = _eio_open(http)
        assert res_new.status_code == 200
        assert _eio_send(http, sid_new, "1").status_code == 200
        assert _eio_send(http, sid_auth, "1").status_code == 200
    finally:
        socketio.server.shutdown()


# ---------------------------------------------------------------------------
# #742-4 [MEDIUM]: delete_user scrubs MatchResult history after leave+rematch
# ---------------------------------------------------------------------------

def test_delete_user_scrubs_match_result_history_after_leave_and_rematch(tmp_path):
    app = make_app(tmp_path, "fix4_rematch.sqlite", with_accounts=True)
    host, host_auth = client(app)
    bob, bob_auth = client(app)
    carol, carol_auth = client(app)
    sign_in(host, "1")
    sign_in(bob, "2")
    sign_in(carol, "3")

    room = create(host, host_auth, capacity=3, scoringMode="individual", playMode="online")
    code = room["code"]
    assert bob.post(f"{ROOT}/rooms/{code}/join", headers=bob_auth, json={"name": "Bob", "seat": 1}).status_code == 200
    assert carol.post(f"{ROOT}/rooms/{code}/join", headers=carol_auth, json={"name": "Carol", "seat": 2}).status_code == 200
    move(host, host_auth, host.get(f"{ROOT}/rooms/{code}").json, "start")

    # Finish the match with Player1 going out first, recording "Player1 went out first." in history.
    prepare_last_round(app, code)
    with app.app_context():
        row = db.session.get(Room, code)
        data = copy.deepcopy(row.payload)
        data["game"]["scoring"]["reason"] = "Player1 went out first."
        row.payload = data
        db.session.commit()
    confirm(host, host_auth, code)
    confirm(bob, bob_auth, code)
    confirm(carol, carol_auth, code)

    # Player1 leaves, then Bob (new host) rematches with Carol so Room drops Player1 completely.
    assert move(host, host_auth, host.get(f"{ROOT}/rooms/{code}").json, "leave").status_code == 200
    assert move(bob, bob_auth, bob.get(f"{ROOT}/rooms/{code}").json, "rematch").status_code == 200

    with app.app_context():
        assert "Player1" not in str(db.session.get(Room, code).payload)
        assert "Player1 went out first." in str(MatchResult.query.one().payload)

    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    res = host.post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers=auth,
        json={"user_id": 1, "request_id": uuid.uuid4().hex},
    )
    assert res.status_code == 200 and res.json["deleted"] is True

    with app.app_context():
        payload = MatchResult.query.one().payload
        assert "Player1" not in str(payload)
        assert "account:1" not in str(payload)
        assert payload["history"][-1]["reason"] == "Deleted player went out first."
        assert all(p.get("accountId") != 1 for p in payload["players"])


def test_delete_user_scrubs_legacy_match_result_without_room_or_player_name(tmp_path):
    app = make_app(tmp_path, "fix4_legacy.sqlite", with_accounts=True)
    with app.app_context():
        db.session.add(
            MatchResult(
                id="legacy-minimal",
                completed_at=time.time(),
                payload={
                    "players": [{"key": "account:1", "accountId": 1, "team": 0}],
                    "history": [{"reason": "User1 went out first."}],
                },
            )
        )
        db.session.add(
            MatchResult(
                id="legacy-with-scores",
                completed_at=time.time(),
                payload={
                    "players": [
                        {"key": "account:1", "accountId": 1, "team": 0},
                        {"key": "account:2", "accountId": 2, "team": 1},
                    ],
                    "history": [
                        {
                            "round": 1,
                            "reason": "User1 went out first.",
                            "scores": [
                                {"team": 0, "goingOut": 100},
                                {"team": 1, "goingOut": 0},
                            ],
                        },
                        {
                            "round": 2,
                            "reason": "Player2 went out first.",
                            "scores": [
                                {"team": 0, "goingOut": 0},
                                {"team": 1, "goingOut": 100},
                            ],
                        },
                    ],
                },
            )
        )
        db.session.commit()

    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    res = app.test_client().post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers=auth,
        json={"user_id": 1, "request_id": uuid.uuid4().hex},
    )
    assert res.status_code == 200 and res.json["deleted"] is True

    with app.app_context():
        minimal = db.session.get(MatchResult, "legacy-minimal").payload
        assert minimal["players"][0]["key"] is None
        assert minimal["players"][0]["accountId"] is None
        assert minimal["history"][0]["reason"] == "Deleted player went out first."

        scored = db.session.get(MatchResult, "legacy-with-scores").payload
        assert scored["history"][0]["reason"] == "Deleted player went out first."
        assert scored["history"][1]["reason"] == "Player2 went out first."


# ---------------------------------------------------------------------------
# #742-5 [MEDIUM]: leaderboard releases DB transaction, caches, drops lock arg
# ---------------------------------------------------------------------------

def test_leaderboard_releases_db_transaction_before_public_profiles_and_caches_with_invalidation(tmp_path, monkeypatch):
    assert "lock" not in inspect.signature(standings).parameters
    assert "lock" not in inspect.signature(achievement_rankings).parameters

    now = [100.0]
    monkeypatch.setattr("handandfoot_server.leaderboard.time.monotonic", lambda: now[0])

    tx_states = []
    call_count = [0]

    class InspectingAccounts(Accounts):
        def public_profiles(self, ids):
            call_count[0] += 1
            tx_states.append(db.session().in_transaction())
            return super().public_profiles(ids)

    provider = InspectingAccounts()
    app = make_app(
        tmp_path,
        "fix5.sqlite",
        ACCOUNTS_PROVIDER=provider,
        GAME_ACCOUNT_TOKENS={"handandfoot": "callback-key-" * 4},
        LEADERBOARD_CACHE_TTL=15.0,
        RATE_LIMIT_ENABLED=True,
        HTTP_READ_RATE_LIMIT=10,
    )
    provider.app = app

    with app.app_context():
        db.session.add(
            MatchResult(
                id=uuid.uuid4().hex,
                completed_at=time.time(),
                payload={
                    "code": "ABCDEF",
                    "mode": "individual",
                    "playMode": "practice",
                    "botDifficulty": "medium",
                    "players": [{"key": "account:1", "accountId": 1, "team": 0}],
                    "winners": [0],
                    "scores": [10000, 5000],
                    "history": [],
                },
            )
        )
        db.session.add(AchievementUnlock(user_id=1, achievement_id="geezer"))
        db.session.commit()

    http = app.test_client()
    assert http.get(ROOT + "/leaderboard?category=medium").status_code == 200
    assert http.get(ROOT + "/leaderboard?category=achievements").status_code == 200
    assert tx_states == [False, False]
    assert call_count[0] == 2

    # Within TTL, repeated calls hit cache without calling public_profiles again.
    assert http.get(ROOT + "/leaderboard?category=medium").status_code == 200
    assert http.get(ROOT + "/leaderboard?category=achievements").status_code == 200
    assert call_count[0] == 2

    # Account deletion invalidates the leaderboard cache immediately.
    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    assert http.post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers=auth,
        json={"user_id": 1, "request_id": uuid.uuid4().hex},
    ).status_code == 200
    refreshed = http.get(ROOT + "/leaderboard?category=medium").json
    assert refreshed["all_time"] == []

    # After TTL expires, cache refreshes.
    with app.app_context():
        db.session.add(
            MatchResult(
                id=uuid.uuid4().hex,
                completed_at=time.time(),
                payload={
                    "code": "ABCDEX",
                    "mode": "individual",
                    "playMode": "practice",
                    "botDifficulty": "medium",
                    "players": [{"key": "account:2", "accountId": 2, "team": 0}],
                    "winners": [0],
                    "scores": [10000, 5000],
                    "history": [],
                },
            )
        )
        db.session.commit()
    now[0] += 20.0
    after_ttl = http.get(ROOT + "/leaderboard?category=medium").json
    assert [row["username"] for row in after_ttl["all_time"]] == ["Player2"]
    assert tx_states and all(state is False for state in tx_states)

    # Read rate limit protects /leaderboard.
    for _ in range(4):
        http.get(ROOT + "/leaderboard?category=medium")
    limited = http.get(ROOT + "/leaderboard?category=medium")
    assert limited.status_code == 429 and limited.json["code"] == "RATE_LIMITED"


# ---------------------------------------------------------------------------
# #742-6 [MEDIUM]: tick() isolates room errors & preserves earlier announces
# ---------------------------------------------------------------------------

def test_tick_isolates_non_value_error_preserves_earlier_announcements_and_advances_later_rooms(tmp_path, monkeypatch):
    app = make_app(tmp_path, "fix6.sqlite")
    http, headers = client(app)
    r1 = create(http, headers, playMode="practice", capacity=2, scoringMode="individual")
    r2 = create(http, headers, playMode="practice", capacity=2, scoringMode="individual")
    r3 = create(http, headers, playMode="practice", capacity=2, scoringMode="individual")
    codes = [r1["code"], r2["code"], r3["code"]]

    # Force deterministic iteration order with r2 in the middle via a fresh set ordering check.
    sock1 = _connect_socket(app, http, headers)
    sock3 = _connect_socket(app, http, headers)
    assert sock1.emit("handandfoot:subscribe", {"code": r1["code"]}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert sock3.emit("handandfoot:subscribe", {"code": r3["code"]}, namespace=NAMESPACE, callback=True) == {"ok": True}
    sock1.get_received(NAMESPACE)
    sock3.get_received(NAMESPACE)

    orig_decide = bots.decide
    with app.app_context():
        r2_bot_id = db.session.get(Room, r2["code"]).payload["game"]["players"][1]["id"]

    def failing_decide(view, difficulty):
        if view["viewerId"] == r2_bot_id:
            raise RuntimeError("Simulated unexpected bot crash")
        return orig_decide(view, difficulty)

    monkeypatch.setattr(bots, "decide", failing_decide)
    app.extensions["tick"]()

    # R1 and R3 both advanced and received handandfoot:updated; poisoned R2 was discarded.
    assert r2["code"] not in app.extensions["handandfoot_work"]
    assert any(
        ev["name"] == "handandfoot:updated" and ev["args"][0]["code"] == r1["code"]
        for ev in sock1.get_received(NAMESPACE)
    )
    assert any(
        ev["name"] == "handandfoot:updated" and ev["args"][0]["code"] == r3["code"]
        for ev in sock3.get_received(NAMESPACE)
    )
    with app.app_context():
        assert db.session.get(Room, r1["code"]).payload["revision"] > r1["revision"]
        assert db.session.get(Room, r3["code"]).payload["revision"] > r3["revision"]
        assert db.session.get(Room, r2["code"]).payload["revision"] == r2["revision"]

    sock1.disconnect(namespace=NAMESPACE)
    sock3.disconnect(namespace=NAMESPACE)


# ---------------------------------------------------------------------------
# #742-7 [MEDIUM]: /scores lockless + per-IP creation limit + practice cleanup
# ---------------------------------------------------------------------------

def test_scores_does_not_acquire_room_lock_and_enforces_read_rate_limit(tmp_path):
    app = make_app(
        tmp_path,
        "fix7_scores.sqlite",
        RATE_LIMIT_ENABLED=True,
        HTTP_READ_RATE_LIMIT=2,
    )
    http, _ = client(app)
    with http.session_transaction() as state:
        guest_key = state["guest"]
    with app.app_context():
        db.session.add(
            MatchResult(
                id=uuid.uuid4().hex,
                completed_at=time.time(),
                payload={
                    "code": "ABCDEF",
                    "mode": "individual",
                    "playMode": "practice",
                    "players": [{"key": guest_key, "team": 0}],
                    "scores": [10000],
                    "winners": [0],
                },
            )
        )
        db.session.commit()

    # Hold room_lock on a background thread; GET /scores must complete immediately
    # while room_lock is still actively held.
    def run_requests():
        res1 = http.get(ROOT + "/scores")
        assert res1.status_code == 200
        assert len(res1.json) == 1
        res2 = http.get(ROOT + "/scores")
        assert res2.status_code == 200
        limited = http.get(ROOT + "/scores")
        assert limited.status_code == 429 and limited.json["code"] == "RATE_LIMITED"

    _run_while_room_lock_held(app, run_requests)


def test_per_ip_creation_rate_limit_blocks_guest_cookie_rotation(tmp_path):
    app = make_app(
        tmp_path,
        "fix7_ip_create.sqlite",
        GAME_CREATIONS_PER_MINUTE=5,
        GAME_CREATIONS_PER_MINUTE_PER_IP=4,
    )
    # Rotating fresh guest cookies from the same IP is capped at GAME_CREATIONS_PER_MINUTE_PER_IP.
    for _ in range(4):
        guest_http, guest_headers = client(app)
        assert create(guest_http, guest_headers, playMode="practice")["code"]

    fifth_http, fifth_headers = client(app)
    blocked = fifth_http.post(
        ROOT + "/rooms",
        headers=fifth_headers,
        json={"name": "Rotator", "capacity": 2, "scoringMode": "individual", "playMode": "practice"},
    )
    assert blocked.status_code == 429
    assert blocked.json["code"] == "CREATION_RATE_LIMIT"
    assert blocked.headers["Retry-After"] == "60"

    # A different IP still creates rooms freely.
    other_http = app.test_client()
    other_csrf = other_http.get(ROOT + "/session", environ_base={"REMOTE_ADDR": "203.0.113.55"}).json["csrf"]
    allowed = other_http.post(
        ROOT + "/rooms",
        headers={"X-Handandfoot-CSRF": other_csrf, "Origin": "http://127.0.0.1:3004"},
        json={"name": "OtherIP", "capacity": 2, "scoringMode": "individual", "playMode": "practice"},
        environ_base={"REMOTE_ADDR": "203.0.113.55"},
    )
    assert allowed.status_code == 200


def test_storage_cleanup_prunes_abandoned_practice_rooms_but_retains_recent_connected_and_online(tmp_path):
    app = make_app(tmp_path, "fix7_cleanup.sqlite", with_accounts=True)
    guest, guest_auth = client(app)
    acct, acct_auth = client(app)
    sign_in(acct, "1")

    guest_old = create(guest, guest_auth, playMode="practice", capacity=2, scoringMode="individual")["code"]
    guest_connected = create(guest, guest_auth, playMode="practice", capacity=2, scoringMode="individual")["code"]
    acct_mid = create(acct, acct_auth, playMode="practice", capacity=2, scoringMode="individual")["code"]
    acct_old = create(acct, acct_auth, playMode="practice", capacity=2, scoringMode="individual")["code"]
    online_old = move(
        acct,
        acct_auth,
        create(acct, acct_auth, playMode="online", capacity=2, scoringMode="individual"),
        "start",
    ).json["code"]

    now = time.time()

    def age_room(code, seconds_ago):
        row = db.session.get(Room, code)
        data = copy.deepcopy(row.payload)
        ts = now - seconds_ago
        row.updated_at = ts
        for p in data.get("players", []):
            p["lastSeen"] = ts
        if data.get("game"):
            for p in data["game"]["players"]:
                p["lastSeen"] = ts
        row.payload = data

    with app.app_context():
        age_room(guest_old, ABANDONED_PRACTICE_SECONDS + 60)
        age_room(guest_connected, ABANDONED_PRACTICE_SECONDS + 60)
        age_room(acct_mid, ABANDONED_PRACTICE_SECONDS + 60)
        age_room(acct_old, ABANDONED_ACCOUNT_PRACTICE_SECONDS + 60)
        age_room(online_old, 365 * 86400)
        db.session.add(
            Receipt(
                code=guest_old,
                action_id="practice-cmd-1234",
                principal="guest",
                fingerprint="b" * 64,
                revision=1,
            )
        )
        db.session.commit()

        result = cleanup_closed_games({"sid-live": (guest_connected, "p1")}, now)
        assert result == {"rooms_compacted": 2, "receipts_deleted": 1}
        assert db.session.get(Room, guest_old).payload.get("_storage_pruned") is True
        assert db.session.get(Room, acct_old).payload.get("_storage_pruned") is True
        assert not db.session.get(Room, guest_connected).payload.get("_storage_pruned")
        assert not db.session.get(Room, acct_mid).payload.get("_storage_pruned")
        assert not db.session.get(Room, online_old).payload.get("_storage_pruned")
        assert db.session.get(Room, online_old).payload["status"] == "playing"


# ---------------------------------------------------------------------------
# #742-8 [LOW]: remaining player can leave closed 2p online game cleanly
# ---------------------------------------------------------------------------

def test_remaining_player_can_leave_closed_two_player_online_game_cleanly(tmp_path):
    app = make_app(tmp_path, "fix8.sqlite", with_accounts=True)
    p1, p1_auth = client(app)
    p2, p2_auth = client(app)
    sign_in(p1, "1")
    sign_in(p2, "2")

    room = create(p1, p1_auth, capacity=2, scoringMode="individual", playMode="online")
    code = room["code"]
    assert p2.post(f"{ROOT}/rooms/{code}/join", headers=p2_auth, json={"name": "P2", "seat": 1}).status_code == 200
    started = move(p1, p1_auth, p1.get(f"{ROOT}/rooms/{code}").json, "start").json

    assert move(p1, p1_auth, started, "concede").json == {"left": True}
    closed_view = p2.get(f"{ROOT}/rooms/{code}").json
    assert closed_view["status"] == "closed"
    assert closed_view["closedReason"] == "one_player"
    assert closed_view["phase"] != "finished"

    leave_res = move(p2, p2_auth, closed_view, "leave")
    assert leave_res.status_code == 200
    assert leave_res.json == {"left": True}

    with app.app_context():
        payload = db.session.get(Room, code).payload
        assert payload["status"] == "closed"
        assert payload["closedReason"] == "empty"
        assert payload["removed"]["account:1"] == "conceded"
        assert payload["removed"]["account:2"] == "left"


# ---------------------------------------------------------------------------
# #742-9 [LOW]: empty_lobbies never leaks + SESSION_COOKIE_SECURE auto-enables
# ---------------------------------------------------------------------------

def test_empty_lobbies_does_not_leak_on_leave_kick_transfer_or_start(tmp_path):
    app = make_app(tmp_path, "fix9_empty.sqlite", with_accounts=True)
    empty_lobbies = app.extensions["empty_lobbies"]
    lobby_departures = app.extensions["lobby_departures"]

    # Case A: lone disconnected member leaves -> empty_lobbies cleared.
    h1, h1_auth = client(app)
    r1 = create(h1, h1_auth, playMode="online")
    s1 = _connect_socket(app, h1, h1_auth)
    assert s1.emit("handandfoot:subscribe", {"code": r1["code"]}, namespace=NAMESPACE, callback=True) == {"ok": True}
    s1.disconnect(namespace=NAMESPACE)
    assert r1["code"] in empty_lobbies
    assert move(h1, h1_auth, h1.get(f"{ROOT}/rooms/{r1['code']}").json, "leave").status_code == 200
    assert r1["code"] not in empty_lobbies
    assert not any(code == r1["code"] for code, _ in lobby_departures)

    # Case B: lone disconnected guest signs in (lobby transfer) -> empty_lobbies cleared.
    g2, g2_auth = client(app)
    r2 = create(g2, g2_auth, playMode="online")
    s2 = _connect_socket(app, g2, g2_auth)
    assert s2.emit("handandfoot:subscribe", {"code": r2["code"]}, namespace=NAMESPACE, callback=True) == {"ok": True}
    s2.disconnect(namespace=NAMESPACE)
    assert r2["code"] in empty_lobbies
    g2.set_cookie("cards_session", "1")
    assert g2.get(ROOT + "/session").status_code == 200
    assert r2["code"] not in empty_lobbies
    assert not any(code == r2["code"] for code, _ in lobby_departures)
    assert move(g2, g2_auth, g2.get(f"{ROOT}/rooms/{r2['code']}").json, "start").status_code == 200
    assert r2["code"] not in empty_lobbies
    assert not any(code == r2["code"] for code, _ in lobby_departures)

    # Case C: host kicks disconnected lone member -> empty_lobbies cleared.
    h3, h3_auth = client(app)
    g3, g3_auth = client(app)
    r3 = create(h3, h3_auth, playMode="online")
    joined3 = g3.post(f"{ROOT}/rooms/{r3['code']}/join", headers=g3_auth, json={"name": "Guest3"}).json
    s3 = _connect_socket(app, g3, g3_auth)
    assert s3.emit("handandfoot:subscribe", {"code": r3["code"]}, namespace=NAMESPACE, callback=True) == {"ok": True}
    s3.disconnect(namespace=NAMESPACE)
    assert r3["code"] in empty_lobbies
    assert move(h3, h3_auth, h3.get(f"{ROOT}/rooms/{r3['code']}").json, "remove_player", playerId=joined3["viewerId"]).status_code == 200
    assert r3["code"] not in empty_lobbies
    assert not any(code == r3["code"] for code, _ in lobby_departures)


def test_session_cookie_secure_auto_enabled_for_https_public_url_and_overridable(tmp_path, monkeypatch):
    monkeypatch.delenv("HANDANDFOOT_SECURE_COOKIE", raising=False)
    monkeypatch.delenv("CARDS_PUBLIC_URL", raising=False)

    https_app = make_app(tmp_path, "fix9_https.sqlite", CARDS_PUBLIC_URL="https://cards.shmem.dev")
    assert https_app.config["SESSION_COOKIE_SECURE"] is True
    assert https_app.config["CARDS_COOKIE_SECURE"] is True
    res = https_app.test_client().get(ROOT + "/session")
    set_cookie = res.headers.get("Set-Cookie", "")
    assert "handandfoot_session=" in set_cookie and "Secure" in set_cookie

    http_app = make_app(tmp_path, "fix9_http.sqlite", CARDS_PUBLIC_URL="http://localhost:3004")
    assert http_app.config["SESSION_COOKIE_SECURE"] is False
    assert http_app.config["CARDS_COOKIE_SECURE"] is False

    override_app = make_app(
        tmp_path,
        "fix9_override.sqlite",
        CARDS_PUBLIC_URL="https://cards.shmem.dev",
        SESSION_COOKIE_SECURE=False,
    )
    assert override_app.config["SESSION_COOKIE_SECURE"] is False
    assert override_app.config["CARDS_COOKIE_SECURE"] is True


# ---------------------------------------------------------------------------
# #758-1 [HIGH]: single-IP idle unauthenticated Engine.IO flood & timeout reap
# ---------------------------------------------------------------------------

def test_engineio_single_ip_idle_flood_hits_cap_and_reaps_in_prod_mode(tmp_path, monkeypatch):
    now = [3000.0]
    monkeypatch.setattr("handandfoot_server.application.time.monotonic", lambda: now[0])
    app = make_app(
        tmp_path,
        "fix758_1_flood.sqlite",
        TESTING=False,
        CARDS_PUBLIC_URL="http://localhost:3004",
        MAX_SOCKET_CONNECTIONS=10,
        MAX_SOCKET_CONNECTIONS_PER_IP=2,
        SOCKET_CONNECT_TIMEOUT=10.0,
    )
    socketio = app.extensions["socketio"]
    eio = socketio.server.eio
    try:
        flooder = app.test_client()
        hdrs = {"Origin": "http://localhost:3004"}

        # Brand-new visitor without a session cookie can open up to MAX_SOCKET_CONNECTIONS_PER_IP.
        r1, sid1 = _eio_open(flooder, headers=hdrs)
        r2, sid2 = _eio_open(flooder, headers=hdrs)
        assert r1.status_code == 200 and sid1 is not None
        assert r2.status_code == 200 and sid2 is not None

        # 3rd idle connection from the same IP is rejected with 429 SOCKET_IP_LIMIT.
        blocked, sid3 = _eio_open(flooder, headers=hdrs)
        assert blocked.status_code == 429 and sid3 is None
        assert blocked.get_json()["code"] == "SOCKET_IP_LIMIT"

        # After SOCKET_CONNECT_TIMEOUT, idle unauthenticated sockets are reaped automatically.
        now[0] += 11.0
        r4, sid4 = _eio_open(flooder, headers=hdrs)
        assert r4.status_code == 200 and sid4 is not None
        assert sid1 not in eio.sockets
        assert sid2 not in eio.sockets
        assert sid4 in eio.sockets

        assert _eio_send(flooder, sid4, "1", headers=hdrs).status_code == 200
        assert len(eio.sockets) == 0
    finally:
        socketio.server.shutdown()


# ---------------------------------------------------------------------------
# #758-2 [MEDIUM]: standalone dev:game keeps SESSION_COOKIE_SECURE=False
# ---------------------------------------------------------------------------

def test_session_cookie_secure_standalone_dev_and_env_overrides(tmp_path, monkeypatch):
    monkeypatch.delenv("HANDANDFOOT_SECURE_COOKIE", raising=False)
    monkeypatch.delenv("CARDS_PUBLIC_URL", raising=False)

    # Standalone dev:game (TESTING=False, neither env nor config sets CARDS_PUBLIC_URL/SECURE_COOKIE).
    standalone_app = make_app(tmp_path, "fix758_2_standalone.sqlite", TESTING=False)
    assert standalone_app.config["SESSION_COOKIE_SECURE"] is False

    # Verify plain-HTTP CookieJar round-trip succeeds without Secure dropping the cookie.
    server = make_server("127.0.0.1", 0, standalone_app, threaded=True)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        with opener.open(f"http://127.0.0.1:{port}{ROOT}/session") as resp:
            assert resp.status == 200
            set_cookie = resp.headers.get("Set-Cookie", "")
            assert "handandfoot_session=" in set_cookie
            assert "Secure" not in set_cookie
            csrf = json.loads(resp.read().decode("utf-8"))["csrf"]
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{ROOT}/rooms",
            data=json.dumps({
                "name": "DevPlayer",
                "capacity": 2,
                "scoringMode": "individual",
                "playMode": "practice",
            }).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": "http://127.0.0.1:3004",
                "X-Handandfoot-CSRF": csrf,
            },
            method="POST",
        )
        with opener.open(req) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8"))["code"]
    finally:
        standalone_app.extensions["socketio"].server.shutdown()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    # Explicit https:// CARDS_PUBLIC_URL in os.environ enables SESSION_COOKIE_SECURE when not testing.
    monkeypatch.setenv("CARDS_PUBLIC_URL", "https://cards.shmem.dev")
    env_prod = make_app(tmp_path, "fix758_2_env_prod.sqlite", TESTING=False)
    assert env_prod.config["SESSION_COOKIE_SECURE"] is True
    assert env_prod.config["CARDS_COOKIE_SECURE"] is True

    # Under app.testing=True, os.environ CARDS_PUBLIC_URL alone does not force SESSION_COOKIE_SECURE.
    env_testing = make_app(tmp_path, "fix758_2_env_testing.sqlite", TESTING=True)
    assert env_testing.config["SESSION_COOKIE_SECURE"] is False

    # HANDANDFOOT_SECURE_COOKIE=0 explicitly disables SESSION_COOKIE_SECURE even with https:// public URL.
    monkeypatch.setenv("HANDANDFOOT_SECURE_COOKIE", "0")
    disabled_app = make_app(
        tmp_path,
        "fix758_2_disabled.sqlite",
        TESTING=False,
        CARDS_PUBLIC_URL="https://cards.shmem.dev",
    )
    assert disabled_app.config["SESSION_COOKIE_SECURE"] is False
    assert disabled_app.config["CARDS_COOKIE_SECURE"] is False

    # HANDANDFOOT_SECURE_COOKIE=1 explicitly enables SESSION_COOKIE_SECURE even on http://.
    monkeypatch.setenv("HANDANDFOOT_SECURE_COOKIE", "1")
    forced_app = make_app(
        tmp_path,
        "fix758_2_forced.sqlite",
        TESTING=False,
        CARDS_PUBLIC_URL="http://localhost:3004",
    )
    assert forced_app.config["SESSION_COOKIE_SECURE"] is True
    assert forced_app.config["CARDS_COOKIE_SECURE"] is True


# ---------------------------------------------------------------------------
# #758-3 [MEDIUM]: delete_user scrubs "(bot)" base name & per-result legacy fallback
# ---------------------------------------------------------------------------

def test_delete_user_scrubs_conceded_bot_base_name_and_legacy_match_result_per_row(tmp_path):
    app = make_app(tmp_path, "fix758_3.sqlite", with_accounts=True)
    with app.app_context():
        conceded_room_payload = {
            "code": "PART01",
            "capacity": 4,
            "scoringMode": "partnership",
            "playMode": "online",
            "status": "playing",
            "hostId": "p2",
            "revision": 5,
            "token": "tok1",
            "targetScore": 10000,
            "removed": {"account:1": "conceded"},
            "players": [
                {"id": "p1", "key": None, "accountId": 1, "name": "Alice (bot)", "bot": True, "conceded": True, "team": 0, "away": False},
                {"id": "p2", "key": "account:2", "accountId": 2, "name": "Bob", "bot": False, "team": 0, "away": False},
                {"id": "p3", "key": "account:3", "accountId": 3, "name": "Carol", "bot": False, "team": 1, "away": False},
                {"id": "p4", "key": "account:4", "accountId": 4, "name": "Dave", "bot": False, "team": 1, "away": False},
            ],
            "game": {
                "phase": "play",
                "round": 2,
                "actor": 1,
                "message": "Alice went out first.",
                "sides": [
                    {"id": 0, "name": "Alice (bot) & Bob", "score": 1000},
                    {"id": 1, "name": "Carol & Dave", "score": 800},
                ],
                "players": [
                    {"id": "p1", "key": None, "accountId": 1, "name": "Alice (bot)", "bot": True, "conceded": True, "team": 0, "away": False},
                    {"id": "p2", "key": "account:2", "accountId": 2, "name": "Bob", "bot": False, "team": 0, "away": False},
                    {"id": "p3", "key": "account:3", "accountId": 3, "name": "Carol", "bot": False, "team": 1, "away": False},
                    {"id": "p4", "key": "account:4", "accountId": 4, "name": "Dave", "bot": False, "team": 1, "away": False},
                ],
                "history": [
                    {"round": 1, "reason": "Alice went out first."},
                    {"round": 2, "reason": "Alice (bot) went out first."},
                ],
                "playerAchievements": {"p1": ["sole_survivor"]},
            },
        }
        db.session.add(Room(code="PART01", payload=conceded_room_payload, updated_at=time.time()))

        # Legacy MatchResult with no stored name on account:1, even though names is non-empty
        # from PART01 ("Alice (bot)", "Alice") AND account:1 had an older username "OldAlice".
        db.session.add(
            MatchResult(
                id="legacy-bot-name",
                completed_at=time.time(),
                payload={
                    "players": [
                        {"key": "account:1", "accountId": 1, "team": 0},
                        {"key": "account:2", "accountId": 2, "name": "Bob (bot)", "team": 1},
                    ],
                    "history": [
                        {
                            "round": 1,
                            "reason": "Alice went out first.",
                            "scores": [{"team": 0, "goingOut": 100}, {"team": 1, "goingOut": 0}],
                        },
                    ],
                },
            )
        )
        db.session.add(
            MatchResult(
                id="legacy-renamed",
                completed_at=time.time(),
                payload={
                    "players": [
                        {"key": "account:1", "accountId": 1, "team": 0},
                        {"key": "account:2", "accountId": 2, "name": "Bob (bot)", "team": 1},
                    ],
                    "history": [
                        {
                            "round": 1,
                            "reason": "OldAlice went out first.",
                            "scores": [{"team": 0, "goingOut": 100}, {"team": 1, "goingOut": 0}],
                        },
                        {
                            "round": 2,
                            "reason": "Bob went out first.",
                            "scores": [{"team": 0, "goingOut": 0}, {"team": 1, "goingOut": 100}],
                        },
                    ],
                },
            )
        )
        db.session.commit()

    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    res = app.test_client().post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers=auth,
        json={"user_id": 1, "request_id": uuid.uuid4().hex},
    )
    assert res.status_code == 200 and res.json["deleted"] is True

    with app.app_context():
        room_payload = db.session.get(Room, "PART01").payload
        assert "Alice" not in str(room_payload)
        assert room_payload["game"]["message"] == "Deleted player went out first."
        assert room_payload["game"]["history"][0]["reason"] == "Deleted player went out first."
        assert room_payload["game"]["history"][1]["reason"] == "Deleted player went out first."
        assert room_payload["game"]["sides"][0]["name"] == "Deleted player & Bob"

        legacy_bot = db.session.get(MatchResult, "legacy-bot-name").payload
        assert "Alice" not in str(legacy_bot)
        assert legacy_bot["history"][0]["reason"] == "Deleted player went out first."

        legacy_renamed = db.session.get(MatchResult, "legacy-renamed").payload
        assert "OldAlice" not in str(legacy_renamed)
        assert legacy_renamed["history"][0]["reason"] == "Deleted player went out first."
        assert legacy_renamed["history"][1]["reason"] == "Bob went out first."


# ---------------------------------------------------------------------------
# #758-4 [MEDIUM]: leaderboard cache generation prevents stale overwrite
# ---------------------------------------------------------------------------

def test_leaderboard_in_flight_request_cannot_overwrite_concurrent_invalidation(tmp_path):
    entered_profiles = threading.Event()
    allow_profiles = threading.Event()
    pause_once = [True]

    class PausingAccounts(Accounts):
        def public_profiles(self, ids):
            if pause_once[0]:
                pause_once[0] = False
                entered_profiles.set()
                assert allow_profiles.wait(timeout=5)
            return super().public_profiles(ids)

    provider = PausingAccounts()
    app = make_app(
        tmp_path,
        "fix758_4.sqlite",
        ACCOUNTS_PROVIDER=provider,
        GAME_ACCOUNT_TOKENS={"handandfoot": "callback-key-" * 4},
        LEADERBOARD_CACHE_TTL=15.0,
    )
    provider.app = app

    def add_win(code, uid):
        db.session.add(
            MatchResult(
                id=uuid.uuid4().hex,
                completed_at=time.time(),
                payload={
                    "code": code,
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

    with app.app_context():
        add_win("WIN001", 1)
        db.session.commit()

    thread_a_result = {}

    def run_thread_a():
        with app.app_context():
            thread_a_result["data"] = standings("medium", provider)

    worker = threading.Thread(target=run_thread_a)
    worker.start()
    assert entered_profiles.wait(timeout=5)

    try:
        # While Thread A is paused inside public_profiles(), commit a new win and invalidate cache.
        with app.app_context():
            add_win("WIN002", 2)
            db.session.commit()
            invalidate_leaderboard_cache(app)
    finally:
        allow_profiles.set()
        worker.join(timeout=5)

    assert [row["username"] for row in thread_a_result["data"]["all_time"]] == ["Player1"]

    # Subsequent standings() must NOT serve Thread A's stale result from cache.
    with app.app_context():
        fresh = standings("medium", provider)
    assert [row["username"] for row in fresh["all_time"]] == ["Player1", "Player2"]


# ---------------------------------------------------------------------------
# #758-5 [LOW]: GET /achievements runs lockless and enforces read rate limit
# ---------------------------------------------------------------------------

def test_achievements_does_not_acquire_room_lock_and_enforces_read_rate_limit(tmp_path):
    app = make_app(
        tmp_path,
        "fix758_5.sqlite",
        with_accounts=True,
        RATE_LIMIT_ENABLED=True,
        HTTP_READ_RATE_LIMIT=2,
    )
    http, _ = client(app)
    sign_in(http, "1")
    with app.app_context():
        db.session.add(AchievementUnlock(user_id=1, achievement_id="geezer"))
        db.session.commit()

    def run_requests():
        res1 = http.get(ROOT + "/achievements")
        assert res1.status_code == 200
        assert "geezer" in res1.json["unlocks"]
        res2 = http.get(ROOT + "/achievements")
        assert res2.status_code == 200
        limited = http.get(ROOT + "/achievements")
        assert limited.status_code == 429 and limited.json["code"] == "RATE_LIMITED"

    _run_while_room_lock_held(app, run_requests)


# ---------------------------------------------------------------------------
# #767-1 [MEDIUM] & #767-3 [LOW]: resolve_identity() and read-only endpoints
# complete immediately while room_lock is held; /active enforces read rate limit
# ---------------------------------------------------------------------------

def test_read_endpoints_and_session_complete_while_room_lock_held_and_active_rate_limits(tmp_path):
    app = make_app(
        tmp_path,
        "fix767_lockless.sqlite",
        with_accounts=True,
        LEADERBOARD_CACHE_TTL=15.0,
        RATE_LIMIT_ENABLED=True,
        HTTP_READ_RATE_LIMIT=10,
    )
    signed, signed_auth = client(app)
    sign_in(signed, "1")
    room = create(signed, signed_auth, playMode="practice", capacity=2, scoringMode="individual")
    guest, _ = client(app)
    fresh_signed = app.test_client()
    fresh_signed.set_cookie("cards_session", "1")

    with app.app_context():
        db.session.add(
            MatchResult(
                id=uuid.uuid4().hex,
                completed_at=time.time(),
                payload={
                    "code": "WIN123",
                    "mode": "individual",
                    "playMode": "practice",
                    "botDifficulty": "medium",
                    "players": [{"key": "account:1", "accountId": 1, "name": "Player1", "team": 0}],
                    "scores": [10000, 5000],
                    "winners": [0],
                    "history": [],
                },
            )
        )
        db.session.add(AchievementUnlock(user_id=1, achievement_id="geezer"))
        db.session.commit()

    def run_all_reads():
        # GET /session (guest, already signed-in, and fresh signed-in with no guest cookie)
        s_guest = guest.get(ROOT + "/session")
        assert s_guest.status_code == 200 and s_guest.json["user"] is None
        s_signed = signed.get(ROOT + "/session")
        assert s_signed.status_code == 200 and s_signed.json["user"]["id"] == "1"
        s_fresh = fresh_signed.get(ROOT + "/session")
        assert s_fresh.status_code == 200 and s_fresh.json["user"]["id"] == "1"

        # GET /scores
        r_scores = signed.get(ROOT + "/scores")
        assert r_scores.status_code == 200 and len(r_scores.json) == 1

        # GET /achievements
        r_ach = signed.get(ROOT + "/achievements")
        assert r_ach.status_code == 200 and "geezer" in r_ach.json["unlocks"]

        # GET /leaderboard (cold + cache hit)
        r_lb1 = signed.get(ROOT + "/leaderboard?category=medium")
        assert r_lb1.status_code == 200
        assert [row["username"] for row in r_lb1.json["all_time"]] == ["Player1"]
        r_lb2 = signed.get(ROOT + "/leaderboard?category=medium")
        assert r_lb2.status_code == 200

        # GET /active
        r_act = signed.get(ROOT + "/active")
        assert r_act.status_code == 200
        assert [entry["code"] for entry in r_act.json["rooms"]] == [room["code"]]

    _run_while_room_lock_held(app, run_all_reads)

    # Verify /active and /leaderboard enforce read rate limit while room_lock is held.
    rl_app = make_app(
        tmp_path,
        "fix767_active_rl.sqlite",
        with_accounts=True,
        RATE_LIMIT_ENABLED=True,
        HTTP_READ_RATE_LIMIT=2,
    )
    rl_client, rl_auth = client(rl_app)
    sign_in(rl_client, "1")
    rl_room = create(rl_client, rl_auth, playMode="practice", capacity=2, scoringMode="individual")

    def run_active_rate_limit():
        r1 = rl_client.get(ROOT + "/active")
        assert r1.status_code == 200
        assert [entry["code"] for entry in r1.json["rooms"]] == [rl_room["code"]]
        r2 = rl_client.get(ROOT + "/leaderboard?category=medium")
        assert r2.status_code == 200
        limited_active = rl_client.get(ROOT + "/active")
        assert limited_active.status_code == 429 and limited_active.json["code"] == "RATE_LIMITED"
        limited_lb = rl_client.get(ROOT + "/leaderboard?category=medium")
        assert limited_lb.status_code == 429 and limited_lb.json["code"] == "RATE_LIMITED"

    _run_while_room_lock_held(rl_app, run_active_rate_limit)


# ---------------------------------------------------------------------------
# #767-2 [MEDIUM]: delete_user scrubs MatchResult history after 3p individual
# or 6p team concession (both new MatchResult with departed metadata & legacy)
# ---------------------------------------------------------------------------

def test_delete_user_scrubs_match_result_after_3p_individual_concede_and_rematch(tmp_path):
    app = make_app(tmp_path, "fix767_2_3p.sqlite", with_accounts=True)
    p1, p1_auth = client(app)
    p2, p2_auth = client(app)
    p3, p3_auth = client(app)
    sign_in(p1, "1")
    sign_in(p2, "2")
    sign_in(p3, "3")

    room = create(p1, p1_auth, capacity=3, scoringMode="individual", playMode="online")
    code = room["code"]
    assert p2.post(f"{ROOT}/rooms/{code}/join", headers=p2_auth, json={"name": "P2", "seat": 1}).status_code == 200
    assert p3.post(f"{ROOT}/rooms/{code}/join", headers=p3_auth, json={"name": "P3", "seat": 2}).status_code == 200
    assert move(p1, p1_auth, p1.get(f"{ROOT}/rooms/{code}").json, "start").status_code == 200

    # Record Round 1 history mentioning Player1, then have Player1 concede in Round 2.
    with app.app_context():
        row = db.session.get(Room, code)
        data = copy.deepcopy(row.payload)
        data["game"]["round"] = 2
        data["game"]["history"] = [
            {
                "round": 1,
                "reason": "Player1 went out first.",
                "scores": [
                    {"team": 0, "goingOut": 100, "total": 1000},
                    {"team": 1, "goingOut": 0, "total": 500},
                    {"team": 2, "goingOut": 0, "total": 400},
                ],
                "achievementData": [
                    {"team": 0, "cleanBooks": 1, "dirtyBooks": 1, "runs": 0, "redThrees": 0},
                    {"team": 1, "cleanBooks": 0, "dirtyBooks": 1, "runs": 0, "redThrees": 0},
                    {"team": 2, "cleanBooks": 0, "dirtyBooks": 0, "runs": 0, "redThrees": 0},
                ],
            }
        ]
        row.payload = data
        db.session.commit()

    assert move(p1, p1_auth, p1.get(f"{ROOT}/rooms/{code}").json, "concede").json == {"left": True}

    # Remaining players Player2 & Player3 finish the match.
    prepare_last_round(app, code)
    confirm(p2, p2_auth, code)
    confirm(p3, p3_auth, code)

    # Verify MatchResult keeps only remaining players in players[], records Player1 in departed[],
    # and does NOT pollute Player1's scores, achievements, or leaderboard standings.
    with app.app_context():
        result = MatchResult.query.one()
        assert sorted(p["accountId"] for p in result.payload["players"]) == [2, 3]
        assert any(d.get("accountId") == 1 and d.get("name") == "Player1" for d in result.payload.get("departed", []))
        assert result.payload["history"][0]["reason"] == "Player1 went out first."

    assert p1.get(ROOT + "/scores").json == []
    assert p1.get(ROOT + "/achievements").json["counters"]["games"] == 0
    assert len(p2.get(ROOT + "/scores").json) == 1
    lb = p2.get(ROOT + "/leaderboard?category=multiplayer").json
    assert all(row["username"] != "Player1" for row in lb["all_time"])

    # Rematch so Room no longer contains Player1 at all before deletion.
    assert move(p2, p2_auth, p2.get(f"{ROOT}/rooms/{code}").json, "rematch").status_code == 200
    with app.app_context():
        assert "Player1" not in str(db.session.get(Room, code).payload)

    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    res = p1.post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers=auth,
        json={"user_id": 1, "request_id": uuid.uuid4().hex},
    )
    assert res.status_code == 200 and res.json["deleted"] is True

    with app.app_context():
        payload = MatchResult.query.one().payload
        assert "Player1" not in str(payload)
        assert "account:1" not in str(payload)
        assert payload["history"][0]["reason"] == "Deleted player went out first."
        assert all(d.get("accountId") != 1 and d.get("key") is None and "name" not in d for d in payload.get("departed", []))


def test_delete_user_scrubs_match_result_after_6p_partnership_team_concession(tmp_path):
    app = make_app(tmp_path, "fix767_2_6p.sqlite", with_accounts=True)
    clients = [client(app) for _ in range(6)]
    for idx, (http, _auth) in enumerate(clients, 1):
        sign_in(http, str(idx))

    host, host_auth = clients[0]
    room = create(host, host_auth, capacity=6, scoringMode="partnership", playMode="online")
    code = room["code"]
    for seat in range(1, 6):
        http, hdrs = clients[seat]
        assert http.post(f"{ROOT}/rooms/{code}/join", headers=hdrs, json={"name": f"P{seat + 1}", "seat": seat}).status_code == 200
    assert move(host, host_auth, host.get(f"{ROOT}/rooms/{code}").json, "start").status_code == 200

    # Seat 0 (Player1) and seat 3 (Player4) are partners on team 0 in 6p partnership mode.
    p1_http, p1_auth = clients[0]
    p4_http, p4_auth = clients[3]
    with app.app_context():
        row = db.session.get(Room, code)
        data = copy.deepcopy(row.payload)
        assert data["game"]["players"][0]["team"] == data["game"]["players"][3]["team"] == 0
        data["game"]["round"] = 3
        data["game"]["history"] = [
            {
                "round": 1,
                "reason": "Player1 went out first.",
                "scores": [{"team": 0, "goingOut": 100, "total": 1000}, {"team": 1, "goingOut": 0, "total": 500}, {"team": 2, "goingOut": 0, "total": 400}],
            },
            {
                "round": 2,
                "reason": "Player1 (bot) went out first.",
                "scores": [{"team": 0, "goingOut": 100, "total": 900}, {"team": 1, "goingOut": 0, "total": 600}, {"team": 2, "goingOut": 0, "total": 500}],
            },
            {
                "round": 3,
                "reason": "Player4 went out first.",
                "scores": [{"team": 0, "goingOut": 100, "total": 800}, {"team": 1, "goingOut": 0, "total": 700}, {"team": 2, "goingOut": 0, "total": 600}],
            },
        ]
        row.payload = data
        db.session.commit()

    # Player1 concedes (becomes "Player1 (bot)"), then partner Player4 concedes (team 0 removed).
    assert move(p1_http, p1_auth, p1_http.get(f"{ROOT}/rooms/{code}").json, "concede").json == {"left": True}
    assert move(p4_http, p4_auth, p4_http.get(f"{ROOT}/rooms/{code}").json, "concede").json == {"left": True}

    prepare_last_round(app, code)
    # One player per remaining partnership side confirms the final score.
    for seat in (1, 2):
        confirm(*clients[seat], code)

    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    assert p1_http.post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers=auth,
        json={"user_id": 1, "request_id": uuid.uuid4().hex},
    ).status_code == 200

    with app.app_context():
        payload = MatchResult.query.one().payload
        assert "Player1" not in str(payload)
        assert "account:1" not in str(payload)
        assert payload["history"][0]["reason"] == "Deleted player went out first."
        assert payload["history"][1]["reason"] == "Deleted player went out first."
        assert payload["history"][2]["reason"] == "Player4 went out first."

    assert p4_http.post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers=auth,
        json={"user_id": 4, "request_id": uuid.uuid4().hex},
    ).status_code == 200

    with app.app_context():
        payload = MatchResult.query.one().payload
        assert "Player4" not in str(payload)
        assert "account:4" not in str(payload)
        assert payload["history"][2]["reason"] == "Deleted player went out first."


def test_delete_user_scrubs_legacy_conceded_match_result_without_corrupting_unrelated_bot(tmp_path):
    app = make_app(tmp_path, "fix767_2_legacy.sqlite", with_accounts=True)
    with app.app_context():
        # Account 1 has username "Emily" in an existing MatchResult.
        db.session.add(
            MatchResult(
                id="owned-match",
                completed_at=time.time(),
                payload={
                    "playMode": "online",
                    "players": [{"key": "account:1", "accountId": 1, "name": "Emily", "team": 0}],
                    "history": [{"round": 1, "reason": "Emily went out first."}],
                },
            )
        )
        # Legacy MatchResult (no departed field) where account 1 ("Emily") conceded before completion.
        db.session.add(
            MatchResult(
                id="legacy-conceded",
                completed_at=time.time(),
                payload={
                    "playMode": "online",
                    "players": [
                        {"key": "account:2", "accountId": 2, "name": "Player2", "team": 0},
                        {"key": "account:3", "accountId": 3, "name": "Player3", "team": 1},
                    ],
                    "history": [
                        {"round": 1, "reason": "Emily went out first."},
                        {"round": 2, "reason": "Player2 went out first."},
                    ],
                },
            )
        )
        # Unrelated practice MatchResult where an AI bot named "Emily" finished the match.
        db.session.add(
            MatchResult(
                id="unrelated-bot-match",
                completed_at=time.time(),
                payload={
                    "playMode": "practice",
                    "players": [
                        {"key": "account:2", "accountId": 2, "name": "Player2", "team": 0},
                        {"key": None, "accountId": None, "name": "Emily", "team": 1},
                    ],
                    "history": [{"round": 1, "reason": "Emily went out first."}],
                },
            )
        )
        db.session.commit()

    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    res = app.test_client().post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers=auth,
        json={"user_id": 1, "request_id": uuid.uuid4().hex},
    )
    assert res.status_code == 200 and res.json["deleted"] is True

    with app.app_context():
        legacy = db.session.get(MatchResult, "legacy-conceded").payload
        assert "Emily" not in str(legacy)
        assert legacy["history"][0]["reason"] == "Deleted player went out first."
        assert legacy["history"][1]["reason"] == "Player2 went out first."

        unrelated = db.session.get(MatchResult, "unrelated-bot-match").payload
        assert unrelated["players"][1]["name"] == "Emily"
        assert unrelated["history"][0]["reason"] == "Emily went out first."


# ---------------------------------------------------------------------------
# #775-1 [MEDIUM]: exact speaker scrubbing in MatchResult & Room + scoped legacy scan
# ---------------------------------------------------------------------------

def test_delete_user_exact_speaker_scrub_preserves_unrelated_words_substrings_and_non_legacy_matches(tmp_path):
    app = make_app(tmp_path, "fix775_1.sqlite", with_accounts=True)
    with app.app_context():
        # Account 1 is named "first" and account 2 is named "Bob".
        db.session.add(
            MatchResult(
                id="user1-owned",
                completed_at=time.time(),
                payload={
                    "playMode": "online",
                    "players": [
                        {"key": "account:1", "accountId": 1, "name": "first", "team": 0},
                        {"key": "account:3", "accountId": 3, "name": "Carol", "team": 1},
                    ],
                    "history": [
                        {"round": 1, "reason": "first went out first."},
                        {"round": 2, "reason": "Carol went out first."},
                        {"round": 3, "reason": "The stack ran out."},
                    ],
                },
            )
        )
        db.session.add(
            MatchResult(
                id="user2-owned",
                completed_at=time.time(),
                payload={
                    "playMode": "online",
                    "players": [
                        {"key": "account:2", "accountId": 2, "name": "Bob", "team": 0},
                        {"key": "guest:bs", "accountId": None, "name": "Bob Smith", "team": 1},
                    ],
                    "history": [
                        {"round": 1, "reason": "Bob went out first."},
                        {"round": 2, "reason": "Bob Smith went out first."},
                    ],
                },
            )
        )
        # Unrelated legacy online match (no departed key) with Carol, Bob Smith, and a genuine Bob round.
        db.session.add(
            MatchResult(
                id="unrelated-legacy-online",
                completed_at=time.time(),
                payload={
                    "playMode": "online",
                    "players": [
                        {"key": "account:3", "accountId": 3, "name": "Carol", "team": 0},
                        {"key": "guest:bs", "accountId": None, "name": "Bob Smith", "team": 1},
                    ],
                    "history": [
                        {"round": 1, "reason": "Carol went out first."},
                        {"round": 2, "reason": "Bob Smith went out first."},
                        {"round": 3, "reason": "Bob went out first."},
                        {"round": 4, "reason": "The stack ran out."},
                    ],
                },
            )
        )
        # Unrelated practice match mentioning Bob (must NOT be scanned by legacy elif branch).
        db.session.add(
            MatchResult(
                id="unrelated-practice",
                completed_at=time.time(),
                payload={
                    "playMode": "practice",
                    "players": [
                        {"key": "account:3", "accountId": 3, "name": "Carol", "team": 0},
                        {"key": None, "accountId": None, "name": "Tim", "team": 1},
                    ],
                    "history": [
                        {"round": 1, "reason": "Bob went out first."},
                    ],
                },
            )
        )
        # Unrelated new online match WITH departed metadata (must NOT be scanned by legacy elif branch).
        db.session.add(
            MatchResult(
                id="unrelated-online-with-departed",
                completed_at=time.time(),
                payload={
                    "playMode": "online",
                    "players": [
                        {"key": "account:3", "accountId": 3, "name": "Carol", "team": 0},
                        {"key": "account:4", "accountId": 4, "name": "Dave", "team": 1},
                    ],
                    "departed": [
                        {"key": "account:9", "accountId": 9, "name": "Nine"},
                    ],
                    "history": [
                        {"round": 1, "reason": "Bob went out first."},
                    ],
                },
            )
        )
        # Room where "first" and "Bob" played alongside "Carol" and "Bob Smith".
        db.session.add(
            Room(
                code="SAFE01",
                updated_at=time.time(),
                payload={
                    "code": "SAFE01",
                    "capacity": 4,
                    "scoringMode": "individual",
                    "playMode": "online",
                    "status": "closed",
                    "hostId": "p3",
                    "revision": 3,
                    "token": "tok-safe",
                    "targetScore": 10000,
                    "removed": {},
                    "players": [
                        {"id": "p1", "key": "account:1", "accountId": 1, "name": "first", "bot": False, "team": 0, "away": False},
                        {"id": "p2", "key": "account:2", "accountId": 2, "name": "Bob", "bot": False, "team": 1, "away": False},
                        {"id": "p3", "key": "account:3", "accountId": 3, "name": "Carol", "bot": False, "team": 2, "away": False},
                        {"id": "p4", "key": "guest:bs", "accountId": None, "name": "Bob Smith", "bot": False, "team": 3, "away": False},
                    ],
                    "game": {
                        "phase": "scoring",
                        "round": 2,
                        "actor": 2,
                        "message": "Bob Smith drew 2 cards.",
                        "scoring": {
                            "reason": "Carol went out first.",
                            "sides": [],
                            "debtBreakdown": [{"name": "Bob"}, {"name": "Bob Smith"}, {"name": "first"}],
                        },
                        "sides": [
                            {"id": 0, "name": "first", "score": 0},
                            {"id": 1, "name": "Bob", "score": 0},
                            {"id": 2, "name": "Carol", "score": 0},
                            {"id": 3, "name": "Bob Smith", "score": 0},
                        ],
                        "players": [
                            {"id": "p1", "key": "account:1", "accountId": 1, "name": "first", "bot": False, "team": 0, "away": False},
                            {"id": "p2", "key": "account:2", "accountId": 2, "name": "Bob", "bot": False, "team": 1, "away": False},
                            {"id": "p3", "key": "account:3", "accountId": 3, "name": "Carol", "bot": False, "team": 2, "away": False},
                            {"id": "p4", "key": "guest:bs", "accountId": None, "name": "Bob Smith", "bot": False, "team": 3, "away": False},
                        ],
                        "history": [
                            {"round": 1, "reason": "Bob went out first."},
                            {"round": 2, "reason": "Bob Smith went out first."},
                            {"round": 3, "reason": "first went out first."},
                            {"round": 4, "reason": "Carol went out first."},
                        ],
                        "playerAchievements": {},
                    },
                },
            )
        )
        # Room where "Bob" is the message actor so prefix matching scrubs it cleanly.
        db.session.add(
            Room(
                code="SAFE02",
                updated_at=time.time(),
                payload={
                    "code": "SAFE02",
                    "capacity": 2,
                    "scoringMode": "individual",
                    "playMode": "online",
                    "status": "playing",
                    "hostId": "p2",
                    "revision": 2,
                    "token": "tok-safe2",
                    "targetScore": 10000,
                    "removed": {},
                    "players": [
                        {"id": "p1", "key": "account:2", "accountId": 2, "name": "Bob", "bot": False, "team": 0, "away": False},
                        {"id": "p2", "key": "account:3", "accountId": 3, "name": "Carol", "bot": False, "team": 1, "away": False},
                    ],
                    "game": {
                        "phase": "play",
                        "round": 1,
                        "actor": 0,
                        "message": "Bob drew 2 cards.",
                        "sides": [
                            {"id": 0, "name": "Bob", "score": 0},
                            {"id": 1, "name": "Carol", "score": 0},
                        ],
                        "players": [
                            {"id": "p1", "key": "account:2", "accountId": 2, "name": "Bob", "bot": False, "team": 0, "away": False},
                            {"id": "p2", "key": "account:3", "accountId": 3, "name": "Carol", "bot": False, "team": 1, "away": False},
                        ],
                        "history": [],
                        "playerAchievements": {},
                    },
                },
            )
        )
        db.session.commit()

    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    for uid in (1, 2):
        res = app.test_client().post(
            "/_internal/games/v1/handandfoot/delete-user",
            headers=auth,
            json={"user_id": uid, "request_id": uuid.uuid4().hex},
        )
        assert res.status_code == 200 and res.json["deleted"] is True

    with app.app_context():
        u1 = db.session.get(MatchResult, "user1-owned").payload
        assert [h["reason"] for h in u1["history"]] == [
            "Deleted player went out first.",
            "Carol went out first.",
            "The stack ran out.",
        ]

        u2 = db.session.get(MatchResult, "user2-owned").payload
        assert [h["reason"] for h in u2["history"]] == [
            "Deleted player went out first.",
            "Bob Smith went out first.",
        ]

        legacy = db.session.get(MatchResult, "unrelated-legacy-online").payload
        assert [h["reason"] for h in legacy["history"]] == [
            "Carol went out first.",
            "Bob Smith went out first.",
            "Deleted player went out first.",
            "The stack ran out.",
        ]

        practice = db.session.get(MatchResult, "unrelated-practice").payload
        assert practice["history"][0]["reason"] == "Bob went out first."

        with_departed = db.session.get(MatchResult, "unrelated-online-with-departed").payload
        assert with_departed["history"][0]["reason"] == "Bob went out first."

        room1 = db.session.get(Room, "SAFE01").payload
        assert room1["game"]["message"] == "Bob Smith drew 2 cards."
        assert room1["game"]["scoring"]["reason"] == "Carol went out first."
        assert [d["name"] for d in room1["game"]["scoring"]["debtBreakdown"]] == [
            "Deleted player",
            "Bob Smith",
            "Deleted player",
        ]
        assert [h["reason"] for h in room1["game"]["history"]] == [
            "Deleted player went out first.",
            "Bob Smith went out first.",
            "Deleted player went out first.",
            "Carol went out first.",
        ]

        room2 = db.session.get(Room, "SAFE02").payload
        assert room2["game"]["message"] == "Deleted player drew 2 cards."


# ---------------------------------------------------------------------------
# #775-2 [MEDIUM]: concurrent resolve_identity blocked on room_lock during
# delete-user must NOT resurrect a deleted account into a guest lobby
# ---------------------------------------------------------------------------

def test_resolve_identity_concurrent_delete_user_never_resurrects_deleted_account_into_lobby(tmp_path, monkeypatch):
    cookie_checked = threading.Event()
    delete_holding_lock = threading.Event()
    allow_delete_commit = threading.Event()

    class SignalingAccounts(Accounts):
        def cookie_user(self):
            identity = super().cookie_user()
            if identity is not None and identity.id == 1:
                cookie_checked.set()
            return identity

    provider = SignalingAccounts()
    app = make_app(
        tmp_path,
        "fix775_2.sqlite",
        ACCOUNTS_PROVIDER=provider,
        GAME_ACCOUNT_TOKENS={"handandfoot": "callback-key-" * 4},
    )
    provider.app = app

    # Guest creates a waiting online lobby.
    guest, guest_auth = client(app)
    with guest.session_transaction() as state:
        guest_key = state["guest"]
    lobby = create(guest, guest_auth, capacity=2, scoringMode="individual", playMode="online")
    code = lobby["code"]

    # Capture the guest session cookie so a concurrent client thread can send it
    # alongside cards_session=1 while delete-user holds room_lock.
    session_cookie_val = None
    for cookie in guest._cookies.values():
        if cookie.key == app.config["SESSION_COOKIE_NAME"]:
            session_cookie_val = cookie.value
            break
    assert session_cookie_val

    orig_add = db.session.add

    def pausing_add(instance, *args, **kwargs):
        result = orig_add(instance, *args, **kwargs)
        if isinstance(instance, DeletedAccount) and instance.user_id == 1:
            delete_holding_lock.set()
            assert allow_delete_commit.wait(timeout=5.0)
        return result

    monkeypatch.setattr(db.session, "add", pausing_add)

    delete_result = {}
    transfer_result = {}
    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}

    def run_delete():
        res = app.test_client().post(
            "/_internal/games/v1/handandfoot/delete-user",
            headers=auth,
            json={"user_id": 1, "request_id": uuid.uuid4().hex},
        )
        delete_result["status"] = res.status_code
        delete_result["json"] = res.get_json()

    def run_concurrent_request():
        concurrent = app.test_client()
        concurrent.set_cookie(app.config["SESSION_COOKIE_NAME"], session_cookie_val)
        concurrent.set_cookie("cards_session", "1")
        res = concurrent.get(ROOT + "/leaderboard?category=medium")
        transfer_result["status"] = res.status_code
        transfer_result["json"] = res.get_json()

    t_delete = threading.Thread(target=run_delete)
    t_delete.start()
    assert delete_holding_lock.wait(timeout=5.0)

    t_req = threading.Thread(target=run_concurrent_request)
    t_req.start()
    try:
        # Wait until the concurrent request has validated the cookie outside room_lock
        # and give it time to block on room_lock before delete-user commits.
        assert cookie_checked.wait(timeout=5.0)
        time.sleep(0.05)
    finally:
        allow_delete_commit.set()
        t_delete.join(timeout=5.0)
        t_req.join(timeout=5.0)

    assert not t_delete.is_alive()
    assert not t_req.is_alive()
    assert delete_result["status"] == 200 and delete_result["json"]["deleted"] is True
    assert transfer_result["status"] == 403

    with app.app_context():
        assert db.session.get(DeletedAccount, 1) is not None
        room_payload = db.session.get(Room, code).payload
        assert "account:1" not in str(room_payload)
        assert "Player1" not in str(room_payload)
        assert len(room_payload["players"]) == 1
        assert room_payload["players"][0]["key"] == guest_key
        assert room_payload["players"][0]["accountId"] is None

    # Retrying delete-user succeeds idempotently and the lobby still has no trace of account:1.
    retry = app.test_client().post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers=auth,
        json={"user_id": 1, "request_id": uuid.uuid4().hex},
    )
    assert retry.status_code == 200 and retry.json["deleted"] is True
    with app.app_context():
        room_payload = db.session.get(Room, code).payload
        assert "account:1" not in str(room_payload)
        assert "Player1" not in str(room_payload)
