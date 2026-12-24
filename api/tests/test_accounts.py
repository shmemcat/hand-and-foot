import copy
import time
import uuid
import pytest
from flask import request
from handandfoot_server.account_contracts import AccountIdentity, AccountsUnavailable
from handandfoot_server.application import ROOT, NAMESPACE, create_app
from handandfoot_server.models import DeletedAccount, MatchResult, Room, db
from test_service import client, create, move


class Accounts:
    def __init__(self):
        self.revoked = set()
        self.unverified = set()
        self.unavailable = False
        self.app = None
        self.card_backs = {}

    def refresh(self):
        pass

    def cookie_user(self):
        assert not self.app.extensions["room_lock"]._is_owned()
        value = request.cookies.get("cards_session")
        if not value:
            return None
        if self.unavailable:
            raise AccountsUnavailable()
        if value in self.revoked:
            return None
        return AccountIdentity(int(value), "Player" + value, "cat", value not in self.unverified, self.card_backs.get(value, "single-leaves"))

    def public_profiles(self, ids):
        assert not self.app.extensions["room_lock"]._is_owned()
        if self.unavailable:
            raise AccountsUnavailable()
        return {uid: AccountIdentity(uid, "Player" + str(uid), "cat", str(uid) not in self.unverified) for uid in ids if str(uid) not in self.revoked}


@pytest.fixture
def app(tmp_path):
    provider = Accounts()
    app = create_app({"TESTING": True, "START_WORKER": False,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'accounts-game.sqlite'}",
        "SECRET_KEY": "test-secret-" * 4, "ACCOUNTS_PROVIDER": provider,
        "GAME_ACCOUNT_TOKENS": {"handandfoot": "callback-key-" * 4}})
    provider.app = app
    return app


def sign_in(http, uid="1"):
    http.set_cookie("cards_session", uid)
    return http.get(ROOT + "/session")


def test_authoritative_identity_cross_device_and_account_isolation(app):
    one, headers = client(app)
    assert sign_in(one).json["user"] == {"id": "1", "name": "Player1", "profile_icon": "cat"}
    room = create(one, headers, name="Spoofed")
    assert room["players"][0]["name"] == "Player1"
    second_device, _ = client(app)
    sign_in(second_device)
    assert second_device.get(f'{ROOT}/rooms/{room["code"]}').json["viewerId"] == room["viewerId"]
    sign_in(second_device, "2")
    assert second_device.get(f'{ROOT}/rooms/{room["code"]}').status_code == 403
    one.delete_cookie("cards_session")
    assert one.get(f'{ROOT}/rooms/{room["code"]}').status_code == 403


def test_card_back_is_public_without_exposing_display_and_refreshes_in_saved_games(app):
    http, headers = client(app)
    accounts = app.extensions["accounts"]
    accounts.card_backs["1"] = "trump-crest"
    sign_in(http)
    room = create(http, headers, playMode="practice")
    owner = next(p for p in room["players"] if p["id"] == room["viewerId"])
    assert owner["cardBack"] == "trump-crest"
    assert all(p["cardBack"] == "single-leaves" for p in room["players"] if p["bot"])
    assert "card_back_display" not in str(room)
    accounts.card_backs["1"] = "celestial-seal"
    changed = http.get(f'{ROOT}/rooms/{room["code"]}').json
    assert changed["revision"] == room["revision"] + 1
    assert next(p for p in changed["players"] if p["id"] == room["viewerId"])["cardBack"] == "celestial-seal"
    with app.app_context():
        data = db.session.get(Room, room["code"]).payload
        assert data["players"][0]["cardBack"] == "celestial-seal"
        assert data["game"]["players"][0]["cardBack"] == "celestial-seal"
    second, _ = client(app)
    sign_in(second)
    assert second.get(f'{ROOT}/rooms/{room["code"]}').json["players"][0]["cardBack"] == "celestial-seal"


def test_guest_lobby_transfers_host_but_played_games_do_not(app):
    http, headers = client(app)
    lobby = create(http, headers)
    guest, guest_headers = client(app)
    game = create(guest, guest_headers, playMode="practice")
    sign_in(http)
    claimed = http.get(f'{ROOT}/rooms/{lobby["code"]}').json
    assert claimed["viewerId"] == lobby["viewerId"] == claimed["hostId"]
    assert claimed["players"][0]["name"] == "Player1"
    sign_in(guest)
    assert guest.get(f'{ROOT}/rooms/{game["code"]}').status_code == 403
    assert move(http, headers, claimed, "start").status_code == 200
    http.delete_cookie("cards_session")
    public = http.get(f'{ROOT}/rooms/{lobby["code"]}').json
    assert public["spectating"] and public["viewerId"] == ""
    assert public["hand"] == [] and public["footPreview"] is None
    guest.delete_cookie("cards_session")
    assert guest.get(f'{ROOT}/rooms/{game["code"]}').status_code == 200


def test_duplicate_account_lobby_seats_merge_without_losing_host(app):
    guest, headers = client(app)
    room = create(guest, headers)
    signed, signed_headers = client(app)
    sign_in(signed)
    joined = signed.post(f'{ROOT}/rooms/{room["code"]}/join', headers=signed_headers, json={"name": "Ignored"}).json
    sign_in(guest)
    merged = guest.get(f'{ROOT}/rooms/{room["code"]}').json
    assert len(merged["players"]) == 1
    assert merged["viewerId"] == joined["viewerId"] == merged["hostId"]


def test_account_scores_survive_new_browser_without_claiming_guest_results(app):
    http, _ = client(app)
    with http.session_transaction() as state:
        guest = state["guest"]
    with app.app_context():
        for key, score in [(guest, 100), ("account:1", 500), ("account:2", 900)]:
            db.session.add(MatchResult(id=uuid.uuid4().hex, completed_at=time.time(), payload={"code": "ABCDEF", "mode": "individual", "players": [{"key": key, "team": 0}], "scores": [score], "winners": [0]}))
        db.session.commit()
    assert [r["score"] for r in http.get(ROOT + "/scores").json] == [100]
    sign_in(http)
    assert [r["score"] for r in http.get(ROOT + "/scores").json] == [500]
    other, _ = client(app)
    sign_in(other)
    assert [r["score"] for r in other.get(ROOT + "/scores").json] == [500]


def test_outage_fails_closed_and_guests_remain_playable(app):
    http, headers = client(app)
    app.extensions["accounts"].unavailable = True
    assert create(http, headers)
    http.set_cookie("cards_session", "1")
    result = http.get(ROOT + "/session")
    assert result.status_code == 503 and result.json["code"] == "ACCOUNTS_UNAVAILABLE"
    assert http.post(ROOT + "/rooms", headers=headers, json={}).status_code == 503


def test_socket_revalidates_revoked_shared_session(app):
    http, headers = client(app)
    sign_in(http)
    room = create(http, headers)
    socket = app.extensions["socketio"].test_client(app, namespace=NAMESPACE,
        flask_test_client=http, auth={"csrf": headers["X-Handandfoot-CSRF"]}, headers={"Origin": "http://127.0.0.1:3004"})
    assert socket.is_connected(NAMESPACE)
    assert socket.emit("handandfoot:subscribe", {"code": room["code"]}, namespace=NAMESPACE, callback=True)["ok"]
    app.extensions["accounts"].revoked.add("1")
    assert "error" in socket.emit("handandfoot:subscribe", {"code": room["code"]}, namespace=NAMESPACE, callback=True)
    assert http.get(f'{ROOT}/rooms/{room["code"]}').status_code == 403
    socket.disconnect(namespace=NAMESPACE)


def test_private_deletion_scrubs_and_fences_stale_requests(app):
    http, headers = client(app)
    sign_in(http)
    room = create(http, headers, playMode="practice")
    with app.app_context():
        row = db.session.get(Room, room["code"])
        data = copy.deepcopy(row.payload)
        data["game"]["message"] = "Player1 drew two cards."
        data["game"]["scoring"] = {"reason": "Player1 went out first.", "debtBreakdown": [{"name": "Player1"}]}
        row.payload = data
        db.session.add(MatchResult(id=uuid.uuid4().hex, completed_at=time.time(), payload={"players": [{"key": None, "accountId": 1, "team": 0}], "history": [{"reason": "Player1 went out first."}]}))
        db.session.commit()
    endpoint = "/_internal/games/v1/handandfoot/delete-user"
    payload = {"user_id": 1, "request_id": uuid.uuid4().hex}
    assert http.post(endpoint, json=payload).status_code == 401
    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    for _ in range(2):
        result = http.post(endpoint, headers=auth, json=payload)
        assert result.json == {"version": 1, "deleted": True, "request_id": payload["request_id"]}
    assert http.get(f'{ROOT}/rooms/{room["code"]}').status_code == 403
    assert http.post(ROOT + "/rooms", headers=headers, json={}).status_code == 403
    with app.app_context():
        assert DeletedAccount.query.count() == 1
        data = db.session.get(Room, room["code"]).payload
        assert "account:1" not in str(data) and "Player1" not in str(data)
        assert "account:1" not in str(MatchResult.query.one().payload)
        assert "Player1" not in str(MatchResult.query.one().payload)
        assert MatchResult.query.one().payload["players"][0]["accountId"] is None


def test_deletion_retry_short_circuits_without_rescanning_rooms_or_results(app):
    from sqlalchemy import event
    http, headers = client(app)
    sign_in(http)
    create(http, headers, playMode="practice")
    with app.app_context():
        db.session.add(MatchResult(id=uuid.uuid4().hex, completed_at=time.time(), payload={"players": [{"key": "account:1", "accountId": 1, "team": 0}]}))
        db.session.commit()
    endpoint = "/_internal/games/v1/handandfoot/delete-user"
    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    first = {"user_id": 1, "request_id": uuid.uuid4().hex}
    assert http.post(endpoint, headers=auth, json=first).status_code == 200
    statements = []
    listener = lambda conn, cursor, statement, params, ctx, many: statements.append(statement)
    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", listener)
    try:
        retry = {"user_id": 1, "request_id": uuid.uuid4().hex}
        result = http.post(endpoint, headers=auth, json=retry)
        assert result.status_code == 200
        assert result.json == {"version": 1, "deleted": True, "request_id": retry["request_id"]}
    finally:
        with app.app_context():
            event.remove(db.engine, "before_cursor_execute", listener)
    assert statements and all("rooms" not in s.lower() and "match_results" not in s.lower() for s in statements)


def test_deletion_rolls_back_and_returns_503_on_database_error(app, monkeypatch):
    from sqlalchemy.exc import OperationalError
    http, headers = client(app)
    sign_in(http)
    room = create(http, headers, playMode="practice")
    endpoint = "/_internal/games/v1/handandfoot/delete-user"
    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    payload = {"user_id": 1, "request_id": uuid.uuid4().hex}
    real_commit = db.session.commit

    def fail_once():
        raise OperationalError("COMMIT", {}, Exception("database locked"))

    monkeypatch.setattr(db.session, "commit", fail_once)
    failed = http.post(endpoint, headers=auth, json=payload)
    assert failed.status_code == 503
    monkeypatch.setattr(db.session, "commit", real_commit)
    with app.app_context():
        assert DeletedAccount.query.count() == 0
        assert "account:1" in str(db.session.get(Room, room["code"]).payload)
    retried = http.post(endpoint, headers=auth, json=payload)
    assert retried.status_code == 200 and retried.json["deleted"] is True
    with app.app_context():
        assert DeletedAccount.query.count() == 1
        assert "account:1" not in str(db.session.get(Room, room["code"]).payload)


def test_deletion_disconnects_deleted_user_sockets_without_holding_room_lock(app, monkeypatch):
    one, one_headers = client(app)
    two, two_headers = client(app)
    sign_in(one, "1")
    sign_in(two, "2")
    room = create(one, one_headers, capacity=2, scoringMode="individual")
    assert two.post(f'{ROOT}/rooms/{room["code"]}/join', headers=two_headers, json={"name": "Two", "seat": 1}).status_code == 200
    sock1 = app.extensions["socketio"].test_client(app, namespace=NAMESPACE, flask_test_client=one,
        auth={"csrf": one_headers["X-Handandfoot-CSRF"]}, headers={"Origin": "http://127.0.0.1:3004"})
    sock2 = app.extensions["socketio"].test_client(app, namespace=NAMESPACE, flask_test_client=two,
        auth={"csrf": two_headers["X-Handandfoot-CSRF"]}, headers={"Origin": "http://127.0.0.1:3004"})
    assert sock1.emit("handandfoot:subscribe", {"code": room["code"]}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert sock2.emit("handandfoot:subscribe", {"code": room["code"]}, namespace=NAMESPACE, callback=True) == {"ok": True}
    sock2.get_received(NAMESPACE)

    lock_states = []
    server = app.extensions["socketio"].server
    real_disconnect = server.disconnect

    def checked_disconnect(sid, namespace=None):
        lock_states.append(app.extensions["room_lock"]._is_owned())
        return real_disconnect(sid, namespace=namespace)

    monkeypatch.setattr(server, "disconnect", checked_disconnect)
    auth = {"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4}
    response = one.post("/_internal/games/v1/handandfoot/delete-user", headers=auth,
                        json={"user_id": 1, "request_id": uuid.uuid4().hex})
    assert response.status_code == 200 and response.json["deleted"] is True
    assert lock_states == [False]
    assert not sock1.is_connected(NAMESPACE)
    assert sock2.is_connected(NAMESPACE)
    events = sock2.get_received(NAMESPACE)
    assert any(event["name"] == "handandfoot:updated" for event in events)
    sock2.disconnect(namespace=NAMESPACE)
