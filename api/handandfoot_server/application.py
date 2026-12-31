"""Single-worker room host with atomic state/receipt persistence and private views."""
from collections import defaultdict, deque
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit
from flask import Flask, g, jsonify, request, session
from flask_socketio import ConnectionRefusedError as SocketConnectionRefusedError, SocketIO, join_room, leave_room
from sqlalchemy import text
from sqlalchemy.engine import make_url
from werkzeug.middleware.proxy_fix import ProxyFix
from wsproto.utilities import ProtocolError as WebSocketProtocolError
from . import bots, engine, scoring, lobby
from .lifecycle import depart, players
from .models import AchievementUnlock, DeletedAccount, MatchResult, Receipt, Room, db
from .account_remote import RemoteAccounts
from .account_contracts import AccountsUnavailable
from .rules import FAMILY, MAX_PLAYERS, validate_setup, validate_target_score
from .achievement_events import GAMEPLAY_ACHIEVEMENTS
from .schema import REVISION, schema_ready, upgrade_schema
from .work_queue import bot_seat as pending_bot_seat, needs_work, round_ready
from .storage_cleanup import CLEANUP_INTERVAL_SECONDS, cleanup_closed_games, mark_terminal
from .game_limits import GameLimit, check_creation, ensure_capacity, open_games
from .leaderboard import invalidate_leaderboard_cache

ROOT = "/api/hand-and-foot"
NAMESPACE = "/hand-and-foot"
LOBBY_RECONNECT_SECONDS = 120
LAST_SEEN_WRITE_INTERVAL = 30.0
SOCKET_RATE_LIMIT = 100
SOCKET_RATE_WINDOW = 10.0
MAX_SOCKET_CONNECTIONS = int(os.environ.get("HANDANDFOOT_MAX_SOCKET_CONNECTIONS", "96"))
MAX_SOCKET_CONNECTIONS_PER_IP = int(os.environ.get("HANDANDFOOT_MAX_SOCKET_CONNECTIONS_PER_IP", "16"))
SOCKET_CONNECT_TIMEOUT = float(os.environ.get("HANDANDFOOT_SOCKET_CONNECT_TIMEOUT", "15"))
HTTP_MUTATION_WINDOW = 60.0
HTTP_READ_WINDOW = 60.0
BOT_NAMES = ("Emily", "Nelson", "Maddie", "Tim", "Mary", "John", "Ariel", "Brad", "Kelly", "Sam")


class SeatRemoved(PermissionError):
    pass


def create_app(config=None):
    local = Path(__file__).resolve().parents[1] / ".local"
    local.mkdir(parents=True, exist_ok=True)
    secret_file = local / "session-secret"
    secret = os.environ.get("HANDANDFOOT_SECRET_KEY")
    if not secret:
        if not secret_file.exists():
            try:
                with secret_file.open("x") as handle:
                    handle.write(secrets.token_hex(32))
            except FileExistsError:
                pass
        secret = secret_file.read_text().strip()
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=secret,
        SQLALCHEMY_DATABASE_URI=os.environ.get("HANDANDFOOT_DATABASE_URL", f"sqlite:///{local / 'handandfoot.sqlite'}"),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SESSION_COOKIE_NAME="handandfoot_session", SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=os.environ.get("HANDANDFOOT_SECURE_COOKIE") == "1",
        MAX_CONTENT_LENGTH=32768, START_WORKER=True, BOT_INTERVAL=1.5,
        TRUSTED_PROXY_HOPS=int(os.environ.get("TRUSTED_PROXY_HOPS", "0")),
        MAX_SOCKET_CONNECTIONS=int(os.environ.get("HANDANDFOOT_MAX_SOCKET_CONNECTIONS", str(MAX_SOCKET_CONNECTIONS))),
        MAX_SOCKET_CONNECTIONS_PER_IP=int(os.environ.get("HANDANDFOOT_MAX_SOCKET_CONNECTIONS_PER_IP", str(MAX_SOCKET_CONNECTIONS_PER_IP))),
        SOCKET_CONNECT_TIMEOUT=float(os.environ.get("HANDANDFOOT_SOCKET_CONNECT_TIMEOUT", str(SOCKET_CONNECT_TIMEOUT))),
        HTTP_MUTATION_RATE_LIMIT=240,
        HTTP_READ_RATE_LIMIT=120,
        ALLOWED_ORIGINS=[value.strip() for value in os.environ.get("CORS_ORIGINS", "http://127.0.0.1:3004,http://localhost:3004,http://127.0.0.1:3000,http://localhost:3000,https://cards.shmem.dev").split(",") if value.strip()],
        CARDS_ACCOUNTS_URL=os.environ.get("CARDS_ACCOUNTS_URL", ""),
        CARDS_SERVICE_ID=os.environ.get("CARDS_SERVICE_ID", "handandfoot-game"),
        CARDS_SERVICE_TOKEN=os.environ.get("CARDS_SERVICE_TOKEN", ""),
        CARDS_COOKIE_SECURE=os.environ.get("HANDANDFOOT_SECURE_COOKIE") == "1",
        CARDS_PUBLIC_URL=os.environ.get("CARDS_PUBLIC_URL", "https://cards.shmem.dev"),
        GAME_ACCOUNT_TOKENS=json.loads(os.environ.get("CARDS_GAME_ACCOUNT_TOKENS", "{}")),
        AUTO_CREATE_SCHEMA=os.environ.get("HANDANDFOOT_AUTO_CREATE_SCHEMA", "1") == "1",
        REQUIRE_ACCOUNTS=os.environ.get("HANDANDFOOT_REQUIRE_ACCOUNTS") == "1",
        COMPONENT_VERSION=os.environ.get("HANDANDFOOT_SERVER_VERSION", "development"),
        SOURCE_REVISION=os.environ.get("HANDANDFOOT_SOURCE_REVISION", "unknown"),
    )
    app.config.update(config or {})
    secure_env = os.environ.get("HANDANDFOOT_SECURE_COOKIE")
    public_https = app.config["CARDS_PUBLIC_URL"].startswith("https://")
    public_url_in_config = bool(config and "CARDS_PUBLIC_URL" in config)
    public_url_in_env = "CARDS_PUBLIC_URL" in os.environ
    if not (config and "CARDS_COOKIE_SECURE" in config):
        if secure_env == "0":
            app.config["CARDS_COOKIE_SECURE"] = False
        elif secure_env == "1":
            app.config["CARDS_COOKIE_SECURE"] = True
        else:
            app.config["CARDS_COOKIE_SECURE"] = public_https and (
                not app.testing or public_url_in_config or public_url_in_env
            )
    if not (config and "SESSION_COOKIE_SECURE" in config):
        if secure_env == "0":
            app.config["SESSION_COOKIE_SECURE"] = False
        elif secure_env == "1":
            app.config["SESSION_COOKIE_SECURE"] = True
        else:
            app.config["SESSION_COOKIE_SECURE"] = public_https and (
                public_url_in_config or (public_url_in_env and not app.testing)
            )
    if not (config and "ALLOWED_ORIGINS" in config) and "CORS_ORIGINS" not in os.environ:
        parsed_public = urlsplit(app.config["CARDS_PUBLIC_URL"])
        if parsed_public.scheme in ("http", "https") and parsed_public.netloc:
            public_origin = f"{parsed_public.scheme}://{parsed_public.netloc}"
            if public_origin not in app.config["ALLOWED_ORIGINS"]:
                app.config["ALLOWED_ORIGINS"] = [*app.config["ALLOWED_ORIGINS"], public_origin]
    hops = app.config["TRUSTED_PROXY_HOPS"]
    if type(hops) is not int or not 0 <= hops <= 3:
        raise ValueError("TRUSTED_PROXY_HOPS must be between 0 and 3.")
    max_sockets = app.config["MAX_SOCKET_CONNECTIONS"]
    if type(max_sockets) is not int or max_sockets < 1:
        raise ValueError("MAX_SOCKET_CONNECTIONS must be a positive integer.")
    max_sockets_per_ip = app.config["MAX_SOCKET_CONNECTIONS_PER_IP"]
    if type(max_sockets_per_ip) is not int or max_sockets_per_ip < 1:
        raise ValueError("MAX_SOCKET_CONNECTIONS_PER_IP must be a positive integer.")
    connect_timeout = app.config["SOCKET_CONNECT_TIMEOUT"]
    if isinstance(connect_timeout, bool) or not isinstance(connect_timeout, (int, float)) or connect_timeout <= 0:
        raise ValueError("SOCKET_CONNECT_TIMEOUT must be a positive number.")
    database_url = make_url(app.config["SQLALCHEMY_DATABASE_URI"])
    if database_url.drivername == "postgresql":
        database_url = database_url.set(drivername="postgresql+psycopg2")
    app.config["SQLALCHEMY_DATABASE_URI"] = database_url
    if len(app.config["SECRET_KEY"]) < 32:
        raise ValueError("Use a secret key of at least 32 characters.")
    db.init_app(app)
    socketio = SocketIO(app, path="/hand-and-foot/socket.io", async_mode="threading",
                        cors_allowed_origins=app.config["ALLOWED_ORIGINS"], manage_session=False,
                        max_http_buffer_size=32768, namespaces=[NAMESPACE])
    if hops:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops)
    app.extensions["socketio"] = socketio
    pending_work = app.extensions["handandfoot_work"] = set()
    lock = threading.RLock()
    app.extensions["room_lock"] = lock
    accounts = app.config.get("ACCOUNTS_PROVIDER")
    if accounts is None and app.config["CARDS_ACCOUNTS_URL"]:
        accounts = RemoteAccounts(app.config["CARDS_ACCOUNTS_URL"], app.config["CARDS_SERVICE_ID"], app.config["CARDS_SERVICE_TOKEN"])
    callback = app.config["GAME_ACCOUNT_TOKENS"].get("handandfoot", "")
    if accounts is not None and (not isinstance(callback, str) or len(callback) < 32):
        raise ValueError("Shared accounts require a separate strong Hand & Foot deletion callback token.")
    app.extensions["accounts"] = accounts
    active_sockets = set()
    app.extensions["active_sockets"] = active_sockets
    socket_actors = {}
    socket_limits = defaultdict(deque)
    http_limits = defaultdict(deque)
    read_limit_lock = threading.Lock()
    http_read_limits = defaultdict(deque)
    subscriptions = {}
    spectator_rooms = {}
    spectator_profiles = {}
    empty_lobbies = {}
    lobby_departures = {}
    app.extensions["empty_lobbies"] = empty_lobbies
    app.extensions["lobby_departures"] = lobby_departures
    next_storage_cleanup = [time.monotonic() + CLEANUP_INTERVAL_SECONDS]

    eio = socketio.server.eio
    eio_pending = [0]
    eio_ip_by_sid = {}
    eio_pending_by_ip = defaultdict(int)
    test_socket_ips = {}
    eio_unauthed_deadlines = {}
    eio_connect_state = threading.local()
    orig_eio_handle_request = eio.handle_request
    orig_eio_handle_connect = eio._handle_connect
    orig_eio_connect = eio.handlers["connect"]
    orig_eio_disconnect = eio.handlers["disconnect"]
    orig_sio_handle_connect = socketio.server._handle_connect

    def _prune_closed_eio_sockets():
        for eio_sid, eio_sock in list(eio.sockets.items()):
            if getattr(eio_sock, "closed", False):
                eio.sockets.pop(eio_sid, None)
                eio_ip_by_sid.pop(eio_sid, None)
                eio_unauthed_deadlines.pop(eio_sid, None)
        for eio_sid in list(eio_ip_by_sid):
            if eio_sid not in eio.sockets:
                eio_ip_by_sid.pop(eio_sid, None)
        for eio_sid in list(eio_unauthed_deadlines):
            if eio_sid not in eio.sockets:
                eio_unauthed_deadlines.pop(eio_sid, None)

    def _close_eio_session(eio_sid):
        with lock:
            eio_sock = eio.sockets.get(eio_sid)
            eio_ip_by_sid.pop(eio_sid, None)
            eio_unauthed_deadlines.pop(eio_sid, None)
        if eio_sock is not None:
            try:
                eio_sock.close(wait=False, abort=True, reason=eio.reason.SERVER_DISCONNECT)
            except Exception:
                app.logger.debug("Engine.IO close skipped for %s", eio_sid, exc_info=True)
            with lock:
                if eio.sockets.get(eio_sid) is eio_sock:
                    eio.sockets.pop(eio_sid, None)
        socketio.server.environ.pop(eio_sid, None)

    def prune_unauthed_sockets(now=None):
        now = time.monotonic() if now is None else now
        expired = []
        with lock:
            _prune_closed_eio_sockets()
            for eio_sid, deadline in list(eio_unauthed_deadlines.items()):
                if socketio.server.manager.sid_from_eio_sid(eio_sid, NAMESPACE) is not None:
                    eio_unauthed_deadlines.pop(eio_sid, None)
                    continue
                if deadline <= now:
                    eio_unauthed_deadlines.pop(eio_sid, None)
                    expired.append(eio_sid)
        for eio_sid in expired:
            _close_eio_session(eio_sid)
        return len(expired)

    app.extensions["prune_unauthed_sockets"] = prune_unauthed_sockets

    def _forbidden_socket_request(message="This request did not come from the game site."):
        return {
            "status": "403 Forbidden",
            "headers": [
                ("Content-Type", "application/json"),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
            ],
            "response": json.dumps({
                "error": message,
                "code": "REJECTED",
            }).encode("utf-8"),
        }

    def _bad_websocket_request(message="Invalid websocket upgrade"):
        bad = eio._bad_request(message)
        bad["headers"] = [
            *bad["headers"],
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
        ]
        return bad

    def _send_bad_websocket_request(environ, start_response, message="Invalid websocket upgrade"):
        bad = _bad_websocket_request(message)
        cors_headers = []
        if eio.cors_allowed_origins != []:
            origin = environ.get("HTTP_ORIGIN")
            allowed_origins = eio._cors_allowed_origins(environ) if origin else None
            if not origin or allowed_origins is None or origin in allowed_origins:
                cors_headers = eio._cors_headers(environ)
        start_response(bad["status"], bad["headers"] + cors_headers)
        return [bad["response"]]

    def _has_websocket_upgrade_headers(environ):
        upgrade = (environ.get("HTTP_UPGRADE") or "").strip().lower()
        connections = [
            part.strip().lower()
            for part in (environ.get("HTTP_CONNECTION") or "").split(",")
        ]
        return upgrade == "websocket" and "upgrade" in connections

    def _has_websocket_handshake_headers(environ):
        version = (environ.get("HTTP_SEC_WEBSOCKET_VERSION") or "").strip()
        key = (environ.get("HTTP_SEC_WEBSOCKET_KEY") or "").strip()
        return _has_websocket_upgrade_headers(environ) and version == "13" and bool(key)

    def _guarded_eio_handle_request(environ, start_response):
        sid = None
        if environ.get("REQUEST_METHOD") == "GET":
            query = parse_qs(environ.get("QUERY_STRING", ""))
            sid = query["sid"][0] if "sid" in query else None
            transport = query.get("transport", ["polling"])[0]
            if sid is not None:
                if transport == "websocket" and not _has_websocket_handshake_headers(environ):
                    return _send_bad_websocket_request(environ, start_response)
                upgrade_header = (environ.get("HTTP_UPGRADE") or "").strip().lower()
                if _has_websocket_upgrade_headers(environ) or upgrade_header == "websocket":
                    if _has_websocket_upgrade_headers(environ) and not _has_websocket_handshake_headers(environ):
                        return _send_bad_websocket_request(environ, start_response)
                    with lock:
                        sock = eio.sockets.get(sid)
                    if sock is not None and (
                        getattr(sock, "upgraded", False)
                        or getattr(sock, "upgrading", False)
                    ):
                        return _send_bad_websocket_request(environ, start_response)
        response_started = False

        def tracking_start_response(*args, **kwargs):
            nonlocal response_started
            response_started = True
            return start_response(*args, **kwargs)

        try:
            return orig_eio_handle_request(environ, tracking_start_response)
        except WebSocketProtocolError:
            if sid is not None:
                with lock:
                    sock = eio.sockets.get(sid)
                if sock is not None and not getattr(sock, "upgraded", False):
                    sock.upgrading = False
            if response_started:
                raise
            return _send_bad_websocket_request(environ, start_response)

    def _guarded_eio_handle_connect(environ, start_response, transport, jsonp_index=None):
        if transport == "websocket" and not _has_websocket_upgrade_headers(environ):
            return _bad_websocket_request()
        origin = environ.get("HTTP_ORIGIN")
        if origin is not None:
            if origin not in app.config["ALLOWED_ORIGINS"]:
                return _forbidden_socket_request()
        elif transport == "websocket" and not app.testing:
            return _forbidden_socket_request()
        prune_unauthed_sockets()
        client_ip = environ.get("REMOTE_ADDR") or "unknown"
        with lock:
            _prune_closed_eio_sockets()
            test_only_active = sum(
                1 for sid in active_sockets
                if socketio.server.manager.eio_sid_from_sid(sid, NAMESPACE) not in eio.sockets
            )
            if len(eio.sockets) + eio_pending[0] + test_only_active >= app.config["MAX_SOCKET_CONNECTIONS"]:
                return {
                    "status": "503 Service Unavailable",
                    "headers": [
                        ("Content-Type", "application/json"),
                        ("Cache-Control", "no-store"),
                        ("X-Content-Type-Options", "nosniff"),
                    ],
                    "response": json.dumps({
                        "error": "The table server is busy. Please try again.",
                        "code": "SOCKET_CAPACITY",
                    }).encode("utf-8"),
                }
            ip_active = (
                sum(1 for ip in eio_ip_by_sid.values() if ip == client_ip)
                + eio_pending_by_ip[client_ip]
                + sum(1 for sid, ip in test_socket_ips.items() if sid in active_sockets and ip == client_ip)
            )
            if ip_active >= app.config["MAX_SOCKET_CONNECTIONS_PER_IP"]:
                return {
                    "status": "429 Too Many Requests",
                    "headers": [
                        ("Content-Type", "application/json"),
                        ("Retry-After", "10"),
                        ("Cache-Control", "no-store"),
                        ("X-Content-Type-Options", "nosniff"),
                    ],
                    "response": json.dumps({
                        "error": "Too many live connections from this network. Close unused tabs and try again.",
                        "code": "SOCKET_IP_LIMIT",
                    }).encode("utf-8"),
                }
            if transport == "websocket" and not _has_websocket_handshake_headers(environ):
                return _bad_websocket_request()
            eio_pending[0] += 1
            eio_pending_by_ip[client_ip] += 1
            eio_connect_state.reserved = True
            eio_connect_state.client_ip = client_ip
            eio_connect_state.eio_sid = None
        failed = False
        try:
            return orig_eio_handle_connect(environ, start_response, transport, jsonp_index=jsonp_index)
        except WebSocketProtocolError:
            failed = True
            if transport == "websocket":
                return _bad_websocket_request()
            raise
        except BaseException:
            failed = True
            raise
        finally:
            eio_sid = getattr(eio_connect_state, "eio_sid", None)
            eio_connect_state.eio_sid = None
            reserved_ip = getattr(eio_connect_state, "client_ip", None)
            eio_connect_state.client_ip = None
            if getattr(eio_connect_state, "reserved", False):
                eio_connect_state.reserved = False
                with lock:
                    eio_pending[0] = max(0, eio_pending[0] - 1)
                    if reserved_ip is not None:
                        remaining = eio_pending_by_ip.get(reserved_ip, 0) - 1
                        if remaining > 0:
                            eio_pending_by_ip[reserved_ip] = remaining
                        else:
                            eio_pending_by_ip.pop(reserved_ip, None)
            if eio_sid is not None and (transport == "websocket" or failed):
                with lock:
                    still_tracked = eio_sid in eio.sockets or eio_sid in socketio.server.environ
                if still_tracked:
                    _close_eio_session(eio_sid)

    def _guarded_eio_connect(eio_sid, environ):
        client_ip = getattr(eio_connect_state, "client_ip", None) or environ.get("REMOTE_ADDR") or "unknown"
        if getattr(eio_connect_state, "reserved", False):
            eio_connect_state.reserved = False
            eio_connect_state.eio_sid = eio_sid
            with lock:
                eio_pending[0] = max(0, eio_pending[0] - 1)
                remaining = eio_pending_by_ip.get(client_ip, 0) - 1
                if remaining > 0:
                    eio_pending_by_ip[client_ip] = remaining
                else:
                    eio_pending_by_ip.pop(client_ip, None)
                eio_ip_by_sid[eio_sid] = client_ip
                eio_unauthed_deadlines[eio_sid] = time.monotonic() + app.config["SOCKET_CONNECT_TIMEOUT"]
        else:
            with lock:
                if eio_sid in eio.sockets:
                    eio_ip_by_sid[eio_sid] = client_ip
                    eio_unauthed_deadlines[eio_sid] = time.monotonic() + app.config["SOCKET_CONNECT_TIMEOUT"]
        return orig_eio_connect(eio_sid, environ)

    def _guarded_eio_disconnect(eio_sid, reason=None):
        try:
            return orig_eio_disconnect(eio_sid, reason)
        finally:
            with lock:
                eio.sockets.pop(eio_sid, None)
                eio_ip_by_sid.pop(eio_sid, None)
                eio_unauthed_deadlines.pop(eio_sid, None)

    def _guarded_sio_handle_connect(eio_sid, namespace, data):
        if eio_sid not in socketio.server.environ:
            return
        orig_sio_handle_connect(eio_sid, namespace, data)
        ns = namespace or "/"
        manager = socketio.server.manager
        if manager.sid_from_eio_sid(eio_sid, NAMESPACE) is not None:
            with lock:
                eio_unauthed_deadlines.pop(eio_sid, None)
        if manager.sid_from_eio_sid(eio_sid, ns) is None:
            has_other_namespace = any(
                manager.sid_from_eio_sid(eio_sid, other_ns) is not None
                for other_ns in list(manager.get_namespaces())
            )
            if not has_other_namespace:
                _close_eio_session(eio_sid)

    eio.handle_request = _guarded_eio_handle_request
    eio._handle_connect = _guarded_eio_handle_connect
    eio.on("connect", _guarded_eio_connect)
    eio.on("disconnect", _guarded_eio_disconnect)
    socketio.server._handle_connect = _guarded_sio_handle_connect

    def cleanup_storage(now=None):
        with lock:
            result = cleanup_closed_games(subscriptions, now)
            next_storage_cleanup[0] = time.monotonic() + CLEANUP_INTERVAL_SECONDS
            return result

    app.extensions["cleanup_storage"] = cleanup_storage
    with app.app_context():
        if app.config["AUTO_CREATE_SCHEMA"]:
            upgrade_schema()
        if schema_ready():
            # Preserve tables created by the early v1 preview as the preset settles.
            for row in Room.query.all():
                data = copy.deepcopy(row.payload)
                if data.get("_storage_pruned"):
                    continue
                lobby.normalize(data)
                game = data.get("game")
                data.pop("inactivity", None)
                if data["playMode"] == "online":
                    if not game or game["phase"] == "finished":
                        data.update(status="closed", closedReason="empty")
                        mark_terminal(data)
                    for player in players(data):
                        if player.get("key") and not player["bot"]:
                            player["away"] = True
                if game and ("matchId" not in game or "shuffleSeed" not in game):
                    game.setdefault("matchId", engine.uid())
                    game.setdefault("shuffleSeed", secrets.randbits(128))
                    game.setdefault("targetScore", data.get("targetScore", 10000))
                if data != row.payload:
                    row.payload = data
                if needs_work(data):
                    pending_work.add(row.code)
            db.session.commit()

    def actor():
        user = getattr(g, "handandfoot_user", None)
        if user:
            if db.session.get(DeletedAccount, user.id):
                raise PermissionError("This account is no longer available.")
            return f"account:{user.id}"
        if "guest" not in session:
            session["guest"] = secrets.token_hex(24)
        return session["guest"]

    def resolve_identity(*, transfer=True):
        # Complete private network validation before taking the room write lock.
        if accounts:
            accounts.refresh()
            user = accounts.cookie_user()
        else:
            if (
                request.cookies.get("cards_session")
                or request.cookies.get("__Host-cards_session")
                or request.cookies.get("__Secure-cards_session")
            ):
                raise AccountsUnavailable("Shared accounts are not configured for this game.")
            user = None
        g.handandfoot_user = user
        if not transfer:
            return actor()
        previous = session.get("account_owner")
        current = f"account:{user.id}" if user else None
        if current and previous != current and session.get("guest"):
            rooms_to_announce = []
            rooms_to_leave = []
            deliveries = []
            sids_to_disconnect = []
            with lock:
                db.session.rollback()
                db.session.expire_all()
                key = actor()
                if getattr(g, "handandfoot_user", None) is None or not key.startswith("account:"):
                    raise PermissionError("This account is no longer available.")
                # Only signed browser-owned waiting seats transfer. Played guest
                # games and their results never become account results.
                guest_key = session["guest"]
                affected_watched = set()
                disconnected_subs = []
                for row in Room.query.filter(Room.payload["status"].as_string() == "lobby").all():
                    if not any(p.get("key") == guest_key for p in row.payload.get("players", [])):
                        continue
                    data = copy.deepcopy(row.payload)
                    guest = next((p for p in data["players"] if p.get("key") == guest_key), None)
                    if not guest:
                        continue
                    existing = next((p for p in data["players"] if p.get("key") == key), None)
                    if existing:
                        if existing.get("lobbySeat") is None or data["hostId"] == guest["id"]:
                            existing["lobbySeat"] = guest.get("lobbySeat")
                        data["players"].remove(guest)
                        if data["hostId"] == guest["id"]:
                            data["hostId"] = existing["id"]
                        existing["name"] = user.username
                        existing["accountId"] = user.id
                        existing["profileIcon"] = user.profile_icon
                        existing["cardBack"] = user.handandfoot_card_back
                    else:
                        guest.update(key=key, name=user.username, accountId=user.id, profileIcon=user.profile_icon, cardBack=user.handandfoot_card_back)
                    data["token"] = engine.uid()
                    save(row, data)
                    clear_lobby_departure((row.code, guest["id"]))
                    rooms_to_announce.append((row.code, data["revision"]))
                    for sid, principal in list(socket_actors.items()):
                        if principal == guest_key:
                            active_sockets.discard(sid)
                            test_socket_ips.pop(sid, None)
                            socket_actors.pop(sid, None)
                            socket_limits.pop(sid, None)
                            watched = spectator_rooms.pop(sid, None)
                            spectator_profiles.pop(sid, None)
                            if watched:
                                affected_watched.add(watched)
                                rooms_to_leave.append((watched, sid))
                            prev_sub = subscriptions.pop(sid, None)
                            if prev_sub:
                                clear_lobby_departure(prev_sub)
                                disconnected_subs.append(prev_sub)
                                rooms_to_leave.append((prev_sub[0], sid))
                            sids_to_disconnect.append(sid)
                for prev_sub in dict.fromkeys(disconnected_subs):
                    if prev_sub in subscriptions.values():
                        continue
                    prev_row = db.session.get(Room, prev_sub[0])
                    if prev_row is not None and prev_row.payload.get("status") == "playing":
                        update = presence(*prev_sub, away=True)
                        if update is not None:
                            rooms_to_announce.append(update)
                for watched in affected_watched:
                    deliveries.extend(spectator_deliveries(watched))
            for room_code, sid in rooms_to_leave:
                try:
                    leave_room(room_code, sid=sid, namespace=NAMESPACE)
                except Exception:
                    app.logger.debug("Room leave skipped for %s", sid, exc_info=True)
            for room_code, revision in rooms_to_announce:
                announce(room_code, revision)
            emit_spectator_deliveries(deliveries)
            for sid in sids_to_disconnect:
                try:
                    socketio.server.disconnect(sid, namespace=NAMESPACE)
                except Exception:
                    app.logger.debug("Socket disconnect skipped for %s", sid, exc_info=True)
        else:
            key = actor()
        if previous != current:
            session["account_owner"] = current
        return key

    @app.before_request
    def shared_identity():
        if request.path.startswith(ROOT + "/") and request.path != ROOT + "/health":
            resolve_identity()

    def player_name(value):
        user = getattr(g, "handandfoot_user", None)
        return user.username if user else clean_name(value)

    def check_http_rate_limit():
        if not app.config.get("RATE_LIMIT_ENABLED", not app.testing):
            return
        limit = app.config.get("HTTP_MUTATION_RATE_LIMIT", 240)
        now = time.monotonic()
        client_ip = request.remote_addr or "unknown"
        with lock:
            if len(http_limits) > 2048:
                cutoff = now - HTTP_MUTATION_WINDOW
                for addr in list(http_limits):
                    q = http_limits[addr]
                    while q and q[0] < cutoff:
                        q.popleft()
                    if not q:
                        del http_limits[addr]
            queue = http_limits[client_ip]
            cutoff = now - HTTP_MUTATION_WINDOW
            while queue and queue[0] < cutoff:
                queue.popleft()
            if len(queue) >= limit:
                raise GameLimit("Please slow down and try again.", "RATE_LIMITED", 429)
            queue.append(now)

    def check_http_read_rate_limit():
        if not app.config.get("RATE_LIMIT_ENABLED", not app.testing):
            return
        limit = app.config.get("HTTP_READ_RATE_LIMIT", 120)
        now = time.monotonic()
        client_ip = request.remote_addr or "unknown"
        with read_limit_lock:
            if len(http_read_limits) > 2048:
                cutoff = now - HTTP_READ_WINDOW
                for addr in list(http_read_limits):
                    q = http_read_limits[addr]
                    while q and q[0] < cutoff:
                        q.popleft()
                    if not q:
                        del http_read_limits[addr]
            queue = http_read_limits[client_ip]
            cutoff = now - HTTP_READ_WINDOW
            while queue and queue[0] < cutoff:
                queue.popleft()
            if len(queue) >= limit:
                raise GameLimit("Please slow down and try again.", "RATE_LIMITED", 429)
            queue.append(now)

    def socket_guard(sid):
        now = time.monotonic()
        cutoff = now - SOCKET_RATE_WINDOW
        with lock:
            if sid not in active_sockets:
                return False
            queue = socket_limits[sid]
            while queue and queue[0] < cutoff:
                queue.popleft()
            if len(queue) >= SOCKET_RATE_LIMIT:
                return False
            queue.append(now)
            return True

    def guard(token=None, *, socket=False):
        if not socket:
            check_http_rate_limit()
        origin = request.headers.get("Origin")
        if origin is not None:
            if origin not in app.config["ALLOWED_ORIGINS"]:
                raise PermissionError("This request did not come from the game site.")
        elif not socket and not app.testing:
            raise PermissionError("This request did not come from the game site.")
        supplied = token if socket else request.headers.get("X-Handandfoot-CSRF")
        expected = session.get("csrf")
        if not _tokens_match(expected, supplied):
            raise PermissionError("Refresh the page to reconnect securely.")

    def body():
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            raise ValueError("Submit a JSON object.")
        return value

    def room_for(code):
        if not re.fullmatch(r"[A-Z0-9]{6}", code):
            raise LookupError("Table codes have six letters or numbers.")
        row = db.session.get(Room, code)
        if not row:
            raise LookupError("That table was not found. Check the code and try again.")
        return row

    def active_table(data, key):
        return (data["status"] != "closed" and bool(data.get("game")) and data["game"]["phase"] != "finished" and not data.get("developmentFixture")
                and any(p.get("key") == key for p in players(data)))

    def member(data, key):
        player = next((p for p in players(data) if p.get("key") == key), None)
        if not player:
            if data.get("removed", {}).get(key) == "conceded":
                raise SeatRemoved("You conceded this game. You can start or join a new lobby.")
            if data.get("removed", {}).get(key) == "idle":
                raise SeatRemoved("Your seat was removed by an earlier version of the game.")
            if data.get("removed", {}).get(key) == "removed":
                raise SeatRemoved("The host removed you from this lobby.")
            if data.get("removed", {}).get(key) == "disconnected":
                raise SeatRemoved("You were disconnected from the lobby for two minutes. Join again to take a new seat.")
            raise PermissionError("Join this table before viewing it.")
        return player

    def can_spectate(data, key):
        return (data["playMode"] == "online" and bool(data.get("game"))
                and not data.get("_storage_pruned")
                and key not in data.get("removed", {})
                and not any(p.get("key") == key for p in players(data)))

    def spectators_view(code, viewer_key, data):
        if (not data or data.get("playMode") != "online"
                or not data.get("game") or data.get("_storage_pruned")):
            return {"users": [], "guestCount": 0}
        seated = {p.get("key") for p in players(data) if p.get("key")}
        seen_users = {}
        guest_principals = set()
        for sid, watched_code in list(spectator_rooms.items()):
            if watched_code != code:
                continue
            prof = spectator_profiles.get(sid)
            if not prof:
                continue
            principal = prof.get("principal")
            if not principal or principal in seated:
                continue
            if prof.get("name") is not None:
                if principal not in seen_users:
                    seen_users[principal] = {
                        "name": prof["name"],
                        "icon": prof.get("icon") or "user",
                        "you": principal == viewer_key,
                    }
            else:
                guest_principals.add(principal)
        users = sorted(
            seen_users.values(),
            key=lambda u: (not u["you"], u["name"].casefold(), u["name"]),
        )
        return {"users": users, "guestCount": len(guest_principals)}

    def projection(data, key):
        player = None if can_spectate(data, key) else member(data, key)
        base = {field: data[field] for field in ("code", "capacity", "scoringMode", "playMode", "revision", "hostId", "status", "targetScore")}
        base["viewerId"] = player["id"] if player else ""
        base["spectating"] = player is None
        base["spectators"] = spectators_view(data["code"], key, data)
        base["botDifficulty"] = data.get("botDifficulty", bots.DEFAULT_DIFFICULTY)
        base["developmentFixture"] = bool(data.get("developmentFixture"))
        if data.get("closedReason"):
            base["closedReason"] = data["closedReason"]
        if data.get("game"):
            base.update(engine.project(data["game"], player["id"] if player else None))
        else:
            lobby.normalize(data)
            side_count = data["capacity"] // 2 if data["scoringMode"] == "partnership" else data["capacity"]
            roster = [{"id": p["id"], "name": p["name"], "profileIcon": p.get("profileIcon", "user"), "cardBack": p.get("cardBack", "single-leaves"), "bot": p["bot"], "team": p["lobbySeat"] % side_count if p["lobbySeat"] is not None else -1, "handCount": 0, "footCount": 0, "inFoot": False, "chosen": False, "redThrees": [], "ready": False, "away": p.get("away", False)} for p in data["players"]]
            by_id = {p["id"]: p for p in roster}
            base.update(players=roster,
                        lobbyFillBots=data.get("lobbyFillBots", True),
                        lobbySeats=[next((by_id[p["id"]] for p in data["players"] if p["lobbySeat"] == seat), None) for seat in range(data["capacity"])],
                        waitingPlayers=[by_id[p["id"]] for p in data["players"] if p["lobbySeat"] is None],
                        sides=[], phase="lobby", token=data["token"], decks=data["capacity"] + 1, drawCount=2,
                        round=0, actorId=None, dealerId=None, hand=[], footPreview=None, footTop=None, discard=None, discardCount=0,
                        stockCount=0, history=[], winners=[], scoring=None, message="Invite your friends to the table.", ruleset=FAMILY.id)
        return base

    def save(row, data, *, changed=True):
        data.pop("inactivity", None)
        mark_terminal(data)
        if changed:
            data["revision"] += 1
        row.payload = data
        row.updated_at = time.time()
        game = data.get("game")
        leaderboard_dirty = False
        if game and game.get("playerAchievements") and not data.get("developmentFixture"):
            earned = set()
            for player in game["players"]:
                key = player.get("key")
                if not isinstance(key, str) or not re.fullmatch(r"account:([1-9][0-9]{0,18})", key):
                    continue
                user_id = int(key.split(":")[1])
                if db.session.get(DeletedAccount, user_id):
                    continue
                for achievement_id in game.get("playerAchievements", {}).get(player["id"], []):
                    if achievement_id in GAMEPLAY_ACHIEVEMENTS:
                        earned.add((user_id, achievement_id))
            if earned:
                existing = {(row.user_id, row.achievement_id) for row in AchievementUnlock.query.filter(
                    AchievementUnlock.user_id.in_({uid for uid, _ in earned}),
                    AchievementUnlock.achievement_id.in_(GAMEPLAY_ACHIEVEMENTS),
                )}
                for user_id, achievement_id in earned - existing:
                    db.session.add(AchievementUnlock(user_id=user_id, achievement_id=achievement_id))
                    leaderboard_dirty = True
        if game and game["phase"] == "finished" and not game.get("endedByConcession") and not data.get("developmentFixture") and not db.session.get(MatchResult, game["matchId"]):
            active_ids = {p["id"] for p in game["players"]}
            departed = []
            seen_departed = {}
            for source in (data.get("players", []), game.get("departed", [])):
                for p in source:
                    if p.get("id") in active_ids:
                        continue
                    key = p.get("key")
                    account_id = p.get("accountId")
                    name = p.get("name")
                    if key is None and account_id is None and (not name or name == "Deleted player"):
                        continue
                    sig = (account_id, name)
                    if sig in seen_departed:
                        if seen_departed[sig]["key"] is None and key is not None:
                            seen_departed[sig]["key"] = key
                        continue
                    entry = {"key": key, "accountId": account_id, "name": name}
                    seen_departed[sig] = entry
                    departed.append(entry)
            payload = {
                "code": data["code"], "mode": data["scoringMode"], "playMode": data["playMode"], "targetScore": game["targetScore"],
                "botDifficulty": data.get("botDifficulty", bots.DEFAULT_DIFFICULTY),
                "players": [{"key": p.get("key"), "accountId": p.get("accountId"), "name": p.get("name"), "team": p["team"], "utcOffsetMinutes": p.get("utcOffsetMinutes"), "achievements": game.get("playerAchievements", {}).get(p["id"], [])} for p in game["players"]],
                "startedAt": game.get("startedAt"),
                "scores": [side["score"] for side in game["sides"]], "winners": game["winners"],
                "history": game["history"], "ruleset": game["ruleset"],
            }
            if departed:
                payload["departed"] = departed
            db.session.add(MatchResult(id=game["matchId"], completed_at=time.time(), payload=payload))
            leaderboard_dirty = True
        db.session.commit()
        if leaderboard_dirty:
            invalidate_leaderboard_cache(app)

    def announce(code, revision):
        try:
            sids = [sid for sid, _ in socketio.server.manager.get_participants(NAMESPACE, code)]
        except Exception:
            app.logger.debug("Room participant snapshot skipped for %s", code, exc_info=True)
            return
        payload = {"code": code, "revision": revision}
        for sid in sids:
            try:
                socketio.emit("handandfoot:updated", payload, to=sid, namespace=NAMESPACE)
            except Exception:
                app.logger.debug("Room update skipped for %s", sid, exc_info=True)

    def spectator_deliveries(code, data=None):
        if data is None:
            row = db.session.get(Room, code)
            if not row:
                return []
            data = row.payload
        recipient_sids = {
            sid for sid, sub in list(subscriptions.items()) if sub[0] == code
        } | {
            sid for sid, watched in list(spectator_rooms.items()) if watched == code
        }
        return [
            (sid, {"code": code, "spectators": spectators_view(code, socket_actors.get(sid), data)})
            for sid in recipient_sids
        ]

    def emit_spectator_deliveries(deliveries):
        for sid, payload in deliveries:
            try:
                socketio.emit(
                    "handandfoot:spectators",
                    payload,
                    to=sid,
                    namespace=NAMESPACE,
                )
            except Exception:
                app.logger.debug("Spectator update skipped for %s", sid, exc_info=True)

    def announce_spectators(code, data=None):
        with lock:
            deliveries = spectator_deliveries(code, data)
        emit_spectator_deliveries(deliveries)

    def disconnect_principal(principal):
        rooms_to_leave = []
        with lock:
            sids = [sid for sid, actor_key in list(socket_actors.items()) if actor_key == principal]
            affected_watched = set()
            for sid in sids:
                active_sockets.discard(sid)
                test_socket_ips.pop(sid, None)
                socket_actors.pop(sid, None)
                socket_limits.pop(sid, None)
                watched = spectator_rooms.pop(sid, None)
                spectator_profiles.pop(sid, None)
                if watched:
                    affected_watched.add(watched)
                    rooms_to_leave.append((watched, sid))
                previous = subscriptions.pop(sid, None)
                if previous:
                    clear_lobby_departure(previous)
                    rooms_to_leave.append((previous[0], sid))
            deliveries = []
            for watched in affected_watched:
                deliveries.extend(spectator_deliveries(watched))
        for room_code, sid in rooms_to_leave:
            try:
                leave_room(room_code, sid=sid, namespace=NAMESPACE)
            except Exception:
                app.logger.debug("Room leave skipped for %s", sid, exc_info=True)
        emit_spectator_deliveries(deliveries)
        for sid in sids:
            try:
                socketio.server.disconnect(sid, namespace=NAMESPACE)
            except Exception:
                app.logger.debug("Socket disconnect skipped for %s", sid, exc_info=True)

    from .account_cleanup import register_cleanup
    register_cleanup(app, lock, announce, disconnect_principal)

    def utc_offset():
        value = request.headers.get("X-Handandfoot-UTC-Offset")
        if value is None:
            return None
        if not re.fullmatch(r"-?[0-9]{1,4}", value) or not -840 <= int(value) <= 720:
            raise ValueError("Your time zone could not be read. Refresh the page and try again.")
        return int(value)

    def new_player(name, key=None, *, bot=False):
        owner = int(key.split(":")[1]) if isinstance(key, str) and key.startswith("account:") else None
        user = getattr(g, "handandfoot_user", None)
        return {"id": engine.uid(), "key": key, "accountId": owner, "profileIcon": user.profile_icon if user and owner == user.id else "user", "cardBack": user.handandfoot_card_back if user and owner == user.id else "single-leaves", "name": name, "bot": bot, "lastSeen": time.time(), "away": False, "utcOffsetMinutes": None if bot else utc_offset()}

    def start(data, *, fill_bots=True, rematch=False):
        for person in players(data):
            if person.get("key"):
                ensure_capacity(open_games(person["key"]), player=person["name"])
        if rematch or (data.get("game") and data["game"]["phase"] == "finished"):
            check_creation(next(p["key"] for p in players(data) if p["id"] == data["hostId"]))
        validate_setup(data["scoringMode"], data["capacity"], data["playMode"])
        validate_target_score(data["targetScore"])
        bots.validate_difficulty(data.get("botDifficulty", bots.DEFAULT_DIFFICULTY))
        lobby.prepare_start(data, fill_bots)
        roster = [next((p for p in data["players"] if p["lobbySeat"] == seat), None) for seat in range(data["capacity"])]
        used_names = {player["name"].casefold() for player in data["players"]}
        names = [name for name in BOT_NAMES if name.casefold() not in used_names]
        for seat, player in enumerate(roster):
            if player is not None:
                continue
            name = secrets.choice(names)
            names.remove(name)
            roster[seat] = new_player(name, bot=True) | {"lobbySeat": seat}
        data["players"] = roster
        data["game"] = engine.new_game(data["players"], data["scoringMode"], target_score=data["targetScore"])
        data["game"]["startedAt"] = time.time()
        data["status"] = "playing"

    @app.errorhandler(SeatRemoved)
    def seat_removed(error):
        db.session.rollback()
        return jsonify(error=str(error), code="SEAT_REMOVED"), 403

    @app.errorhandler(ValueError)
    @app.errorhandler(LookupError)
    @app.errorhandler(PermissionError)
    def rejected(error):
        db.session.rollback()
        status = 403 if isinstance(error, PermissionError) else 404 if isinstance(error, LookupError) else 400
        return jsonify(error=str(error), code="CSRF_INVALID" if "reconnect securely" in str(error) else "REJECTED"), status

    @app.errorhandler(AccountsUnavailable)
    def unavailable(error):
        db.session.rollback()
        return jsonify(error="Shared accounts are temporarily unavailable. Please try again.", code="ACCOUNTS_UNAVAILABLE"), 503

    @app.after_request
    def private_response(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/health")
    @app.get(ROOT + "/health")
    def health():
        return jsonify(status="ok", service="handandfoot-game", component="handandfoot-game", schema=1,
                       schemaRevision=REVISION, accountsContract=1, version=app.config["COMPONENT_VERSION"], revision=app.config["SOURCE_REVISION"])

    @app.get("/ready")
    def ready():
        good = schema_ready() and (not app.config["REQUIRE_ACCOUNTS"] or accounts is not None)
        return jsonify(status="ready" if good else "unavailable", component="handandfoot-game", schema=1,
                       schemaRevision=REVISION), 200 if good else 503

    @app.get(ROOT + "/session")
    def get_session():
        actor()
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(32)
        user = getattr(g, "handandfoot_user", None)
        return jsonify(csrf=session["csrf"], accountsConfigured=accounts is not None,
                       user={"id": str(user.id), "name": user.username, "profile_icon": user.profile_icon} if user else None)

    @app.post(ROOT + "/rooms")
    def create_room():
        guard()
        values = body()
        scoring, count, mode = values.get("scoringMode"), values.get("capacity"), values.get("playMode")
        validate_setup(scoring, count, mode)
        name = player_name(values.get("name"))
        target = values.get("targetScore", FAMILY.target_score)
        validate_target_score(target)
        difficulty = bots.validate_difficulty(values.get("botDifficulty", bots.DEFAULT_DIFFICULTY))
        with lock:
            check_creation(actor(), open_games(actor()))
            code = ''.join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
            while db.session.get(Room, code):
                code = ''.join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
            player = new_player(name, actor())
            data = {"code": code, "capacity": count, "scoringMode": scoring, "playMode": mode,
                    "players": [player], "hostId": player["id"], "revision": 0, "token": engine.uid(),
                    "status": "lobby", "game": None, "targetScore": target, "botDifficulty": difficulty}
            if mode == "practice":
                start(data)
            row = Room(code=code, payload=data, updated_at=time.time())
            db.session.add(row)
            db.session.commit()
            return jsonify(projection(data, actor()))

    @app.post(ROOT + "/rooms/<code>/join")
    def join(code):
        guard()
        values = body()
        name = player_name(values.get("name"))
        with lock:
            row = room_for(code)
            data = copy.deepcopy(row.payload)
            if any(p.get("key") == actor() for p in players(data)):
                return jsonify(projection(data, actor()))
            if can_spectate(data, actor()):
                return jsonify(projection(data, actor()))
            if data["status"] != "lobby" or len(data["players"]) >= data["capacity"]:
                raise ValueError("This table has already started or is full.")
            if data["playMode"] != "online":
                raise PermissionError("This is a practice table.")
            ensure_capacity(open_games(actor()))
            joined = new_player(name, actor())
            lobby.normalize(data)
            joined["lobbySeat"] = None
            seat = values.get("seat") if "seat" in values else next((i for i in range(data["capacity"]) if all(p["lobbySeat"] != i for p in data["players"])), None)
            if seat is not None:
                lobby.choose(data, joined, seat)
            data["players"].append(joined)
            data.get("removed", {}).pop(actor(), None)
            if not data["hostId"]:
                data["hostId"] = joined["id"]
            data["token"] = engine.uid()
            save(row, data)
            result = projection(data, actor())
        announce(code, data["revision"])
        return jsonify(result)

    @app.get(ROOT + "/active")
    def active_rooms():
        check_http_read_rate_limit()
        key = actor()
        recent = []
        for row in Room.query.filter(Room.payload["status"].as_string() == "playing").order_by(Room.updated_at.desc(), Room.code).yield_per(200):
            data = row.payload
            game = data.get("game")
            if not active_table(data, key):
                continue
            # Listing saved tables does not reclaim an absent seat or expose cards.
            recent.append({"code": row.code, "playMode": data["playMode"],
                "scoringMode": data["scoringMode"], "capacity": data["capacity"],
                "phase": game["phase"] if game else "lobby", "round": game["round"] if game else 0,
                "botDifficulty": data.get("botDifficulty", bots.DEFAULT_DIFFICULTY),
                "names": [p["name"] for p in players(data)],
                "yourTurn": bool(game and game["phase"] in ("draw", "play") and game["players"][game["actor"]].get("key") == key)})
        return jsonify(rooms=recent)

    def has_pending_records(payload):
        game = payload.get("game")
        if not game or payload.get("developmentFixture"):
            return False
        if (game["phase"] == "finished" and not game.get("endedByConcession")
                and db.session.get(MatchResult, game["matchId"]) is None):
            return True
        achievements = game.get("playerAchievements")
        if not achievements:
            return False
        for p in game["players"]:
            key = p.get("key")
            if not isinstance(key, str) or not re.fullmatch(r"account:([1-9][0-9]{0,18})", key):
                continue
            uid = int(key.split(":")[1])
            if db.session.get(DeletedAccount, uid):
                continue
            for ach_id in achievements.get(p["id"], []):
                if ach_id in GAMEPLAY_ACHIEVEMENTS and db.session.get(AchievementUnlock, (uid, ach_id)) is None:
                    return True
        return False

    @app.get(ROOT + "/rooms/<code>")
    def get_room(code):
        updated_revision = None
        with lock:
            row = room_for(code)
            payload = row.payload
            key = actor()
            if can_spectate(payload, key):
                return jsonify(projection(payload, key))
            player = member(payload, key)
            if payload.get("_storage_pruned"):
                return jsonify(projection(payload, key))
            user = getattr(g, "handandfoot_user", None)
            card_back = user.handandfoot_card_back if user else "single-leaves"
            appearance_changed = player.get("cardBack", "single-leaves") != card_back
            offset = utc_offset() if not payload.get("game") else None
            offset_changed = offset is not None and player.get("utcOffsetMinutes") != offset
            practice_resumed = payload["playMode"] == "practice" and bool(player.get("away"))
            now = time.time()
            stale_seen = now - (player.get("lastSeen") or 0) >= LAST_SEEN_WRITE_INTERVAL
            if appearance_changed or offset_changed or practice_resumed or stale_seen or has_pending_records(payload):
                data = copy.deepcopy(payload)
                current_player = member(data, key)
                for person in [*data["players"], *players(data)]:
                    if person["id"] == current_player["id"]:
                        person["cardBack"] = card_back
                current_player["lastSeen"] = now
                if offset_changed:
                    current_player["utcOffsetMinutes"] = offset
                if practice_resumed:
                    current_player.update(away=False, bot=False)
                save(row, data, changed=appearance_changed)
                if appearance_changed:
                    updated_revision = data["revision"]
                result = projection(data, key)
            else:
                result = projection(payload, key)
        if updated_revision is not None:
            announce(code, updated_revision)
        return jsonify(result)

    @app.post(ROOT + "/rooms/<code>/commands")
    def command(code):
        guard()
        values = body()
        action_id = values.get("actionId")
        if not isinstance(action_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{12,64}", action_id):
            raise ValueError("This move needs a unique action ID.")
        fingerprint = hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        with lock:
            row = room_for(code)
            data = copy.deepcopy(row.payload)
            if data.get("_storage_pruned"):
                member(data, actor())
                if values.get("type") in ("leave", "concede"):
                    return jsonify(left=True)
                raise ValueError("This lobby has closed. Start or join a new lobby.")
            receipt = db.session.get(Receipt, (code, action_id))
            if receipt:
                if receipt.principal != actor() or receipt.fingerprint != fingerprint:
                    raise ValueError("That action ID has already been used for a different move.")
                if values.get("type") in ("leave", "concede"):
                    return jsonify(left=True)
                return jsonify(projection(data, actor()))
            player = member(data, actor())
            expected = engine.expected_token(data["game"], player["id"]) if data.get("game") else data["token"]
            if values.get("token") != expected or type(values.get("revision")) is not int or values["revision"] > data["revision"]:
                return jsonify(error="The table has moved on. Your cards are safe; refresh the view and try again.", code="STALE_STATE"), 409
            action = values.get("type")
            departed_player = None
            if data["status"] == "closed" and action not in ("leave", "concede"):
                raise ValueError("This lobby has closed. Start or join a new lobby.")
            if action in ("start", "rematch") and utc_offset() is not None:
                player["utcOffsetMinutes"] = utc_offset()
            if action == "start":
                if data["hostId"] != player["id"] or data["status"] != "lobby":
                    raise PermissionError("Only the host can start the table.")
                fill_bots = values.get("fillBots", data.get("lobbyFillBots", True))
                if type(fill_bots) is not bool:
                    raise ValueError("Choose whether to fill empty seats with bots.")
                start(data, fill_bots=fill_bots)
            elif action == "lobby_options":
                if data["hostId"] != player["id"] or data["status"] != "lobby":
                    raise PermissionError("Only the host can choose how to start the lobby.")
                if "fillBots" not in values and "botDifficulty" not in values:
                    raise ValueError("Choose a lobby option to change.")
                if "fillBots" in values and type(values["fillBots"]) is not bool:
                    raise ValueError("Choose whether to fill empty seats with bots.")
                if "botDifficulty" in values:
                    data["botDifficulty"] = bots.validate_difficulty(values["botDifficulty"])
                if "fillBots" in values:
                    data["lobbyFillBots"] = values["fillBots"]
                data["token"] = engine.uid()
            elif action == "close":
                if data["hostId"] != player["id"] or data["status"] != "lobby":
                    raise PermissionError("Only the host can close a waiting lobby.")
                raise ValueError("Leave the lobby to give up your seat. Other players keep their saved lobby.")
            elif action == "seat":
                lobby.choose(data, player, values.get("seat"))
                data["token"] = engine.uid()
            elif action == "unseat":
                lobby.unseat(data, player)
                data["token"] = engine.uid()
            elif action == "remove_player":
                if data["hostId"] != player["id"] or data["status"] != "lobby":
                    raise PermissionError("Only the host can remove players before the game starts.")
                target = next((p for p in data["players"] if p["id"] == values.get("playerId")), None)
                if target is None or target["id"] == player["id"]:
                    raise ValueError("Choose another player to remove from the lobby.")
                depart(data, target, "removed")
                departed_player = target
            elif action == "swap_seats":
                if data["hostId"] != player["id"] or data["status"] != "lobby":
                    raise PermissionError("Only the host can arrange seats before the deal.")
                first = next((i for i,p in enumerate(data["players"]) if p["id"] == values.get("firstId")), None)
                second = next((i for i,p in enumerate(data["players"]) if p["id"] == values.get("secondId")), None)
                if first is None or second is None or first == second:
                    raise ValueError("Choose two occupied seats to swap.")
                lobby.normalize(data)
                data["players"][first]["lobbySeat"], data["players"][second]["lobbySeat"] = data["players"][second]["lobbySeat"], data["players"][first]["lobbySeat"]
                data["players"][first], data["players"][second] = data["players"][second], data["players"][first]
                data["token"] = engine.uid()
            elif action == "rematch":
                if not data.get("game") or data["game"]["phase"] != "finished":
                    raise ValueError("Finish this match before playing again.")
                if data["hostId"] != player["id"]:
                    raise PermissionError("Only the host can start a new game.")
                game = data["game"]
                data["capacity"] = max(4 if data["scoringMode"] == "partnership" else 2, data["capacity"])
                side_count = data["capacity"] // 2
                team_seats = {}
                data["players"] = []
                for i, p in enumerate(game["players"]):
                    if not p.get("key") and (not p["bot"] or p.get("conceded") or p["name"].endswith(" (bot)")):
                        continue
                    seat = i
                    if data["scoringMode"] == "partnership":
                        seat = p["team"] + team_seats.get(p["team"], 0) * side_count
                        team_seats[p["team"]] = team_seats.get(p["team"], 0) + 1
                    data["players"].append({k: p[k] for k in ("id", "key", "name", "bot", "lastSeen", "away")} | {
                        "accountId": None if p["bot"] else p.get("accountId"),
                        "lobbySeat": seat,
                        "profileIcon": "user" if p["bot"] else p.get("profileIcon", "user"),
                        "cardBack": "single-leaves" if p["bot"] else p.get("cardBack", "single-leaves"),
                        "utcOffsetMinutes": None if p["bot"] else p.get("utcOffsetMinutes"),
                        "botDifficulty": data.get("botDifficulty", bots.DEFAULT_DIFFICULTY),
                    })
                data["game"] = None
                start(data, rematch=True)
            elif action == "leave":
                depart(data, player)
                departed_player = player
            elif action == "concede":
                if not data.get("game") or data["game"]["phase"] == "finished":
                    raise ValueError("Concede during a game, or leave the lobby between games.")
                depart(data, player, "conceded")
                departed_player = player
            else:
                if not data.get("game"):
                    raise ValueError("Start the table first.")
                seat = next(i for i, p in enumerate(players(data)) if p["id"] == player["id"])
                data["game"] = engine.apply(data["game"], seat, values)
                # Scores need no bot pacing: each client owns its counting animation.
                if action == "score_confirm" and data["game"]["phase"] == "scoring":
                    for bot_seat, bot in enumerate(data["game"]["players"]):
                        team = bot["team"]
                        if (bot["bot"] and not data["game"]["scoring"]["sides"][team]["confirmed"]
                                and all(p["bot"] for p in data["game"]["players"] if p["team"] == team)):
                            data["game"] = engine.apply(data["game"], bot_seat, {"type": "score_auto"})
                            data["game"] = engine.apply(data["game"], bot_seat, {"type": "score_confirm"})
            db.session.add(Receipt(code=code, action_id=action_id, principal=actor(), fingerprint=fingerprint, revision=data["revision"] + 1))
            save(row, data)
            departed_sids = []
            if departed_player is not None:
                membership = (code, departed_player["id"])
                departed_sids = [sid for sid, sub in list(subscriptions.items()) if sub == membership]
                for sid in departed_sids:
                    subscriptions.pop(sid, None)
                clear_lobby_departure(membership)
            if data["status"] == "closed" or action == "start":
                empty_lobbies.pop(code, None)
                for pending_membership in [m for m in lobby_departures if m[0] == code]:
                    lobby_departures.pop(pending_membership, None)
            result = {"left": True} if action in ("leave", "concede") else projection(data, actor())
        for sid in departed_sids:
            try:
                leave_room(code, sid=sid, namespace=NAMESPACE)
            except Exception:
                app.logger.debug("Room leave skipped for %s", sid, exc_info=True)
        announce(code, data["revision"])
        if action in ("remove_player", "concede"):
            for sid in departed_sids:
                try:
                    socketio.emit("handandfoot:updated", {"code": code, "revision": data["revision"]}, to=sid, namespace=NAMESPACE)
                except Exception:
                    app.logger.debug("Departure update skipped for %s", sid, exc_info=True)
        return jsonify(result)

    @app.get(ROOT + "/scores")
    def scores():
        check_http_read_rate_limit()
        key = actor()
        recent = []
        for row in MatchResult.query.order_by(MatchResult.completed_at.desc(), MatchResult.id).yield_per(200):
            data = row.payload
            player = next((p for p in data["players"] if p.get("key") == key), None)
            if player:
                recent.append({"id": row.id, "code": data["code"], "mode": data["mode"], "playMode": data.get("playMode"), "score": data["scores"][player["team"]], "won": player["team"] in data["winners"], "date": row.completed_at})
                if len(recent) == 30:
                    break
        return jsonify(recent)

    @app.get(ROOT + "/achievements")
    def achievements():
        from .achievements import account_summary
        check_http_read_rate_limit()
        if getattr(g, "handandfoot_user", None) is None:
            return jsonify(error="Sign in to see your statistics and achievements."), 401
        return jsonify(account_summary(actor()))

    @app.post(ROOT + "/achievements")
    def unlock_achievement():
        guard()
        user = getattr(g, "handandfoot_user", None)
        if user is None:
            return jsonify(error="Sign in to save achievements."), 401
        values = body()
        if values.get("id") != "geezer":
            raise ValueError("This achievement must be earned by playing.")
        if values.get("userId") != str(user.id):
            return jsonify(error="Your account changed. Please try again."), 409
        with lock:
            actor()
            if not db.session.get(AchievementUnlock, (user.id, "geezer")):
                db.session.add(AchievementUnlock(user_id=user.id, achievement_id="geezer"))
                db.session.commit()
                invalidate_leaderboard_cache(app)
        return jsonify(unlocks=["geezer"])

    @app.get(ROOT + "/leaderboard")
    def leaderboard():
        from .leaderboard import standings
        check_http_read_rate_limit()
        category = request.args.get("category")
        if category is None:
            # Preserve links from older clients and completed matches.
            mode = request.args.get("mode", "practice")
            if mode not in ("practice", "online", "achievements"):
                raise ValueError("Choose Against Bots, Multiplayer, or Achievements.")
            category = {"practice": "medium", "online": "multiplayer", "achievements": "achievements"}[mode]
        return jsonify(standings(category, accounts))

    @socketio.on("connect", namespace="/")
    def reject_default_namespace(auth=None):
        return False

    @socketio.on("connect", namespace=NAMESPACE)
    def socket_connect(auth):
        sid = request.sid
        eio_sid = socketio.server.manager.eio_sid_from_sid(sid, NAMESPACE)
        client_ip = request.remote_addr or "unknown"
        with lock:
            if sid not in active_sockets and len(active_sockets) >= app.config["MAX_SOCKET_CONNECTIONS"]:
                raise SocketConnectionRefusedError("The table server is busy. Please try again.")
            if eio_sid not in eio_ip_by_sid:
                ip_active = (
                    sum(1 for ip in eio_ip_by_sid.values() if ip == client_ip)
                    + eio_pending_by_ip[client_ip]
                    + sum(1 for other_sid, ip in test_socket_ips.items() if other_sid in active_sockets and other_sid != sid and ip == client_ip)
                )
                if ip_active >= app.config["MAX_SOCKET_CONNECTIONS_PER_IP"]:
                    raise SocketConnectionRefusedError("Too many live connections from this network.")
                test_socket_ips[sid] = client_ip
            active_sockets.add(sid)
        try:
            guard(auth.get("csrf") if isinstance(auth, dict) else None, socket=True)
            had_guest = bool(session.get("guest"))
            principal = resolve_identity()
            if getattr(g, "handandfoot_user", None) is None and not had_guest:
                raise PermissionError("Refresh the page to reconnect securely.")
        except (PermissionError, AccountsUnavailable):
            with lock:
                active_sockets.discard(sid)
                test_socket_ips.pop(sid, None)
            return False
        except BaseException:
            with lock:
                active_sockets.discard(sid)
                test_socket_ips.pop(sid, None)
            raise
        with lock:
            if sid not in active_sockets or not socketio.server.manager.is_connected(sid, NAMESPACE):
                active_sockets.discard(sid)
                test_socket_ips.pop(sid, None)
                return False
            eio_unauthed_deadlines.pop(eio_sid, None)
            socket_actors[sid] = principal
        return True

    @socketio.on("disconnect", namespace=NAMESPACE)
    def socket_disconnect(reason=None):
        with lock:
            active_sockets.discard(request.sid)
            test_socket_ips.pop(request.sid, None)
            socket_actors.pop(request.sid, None)
            socket_limits.pop(request.sid, None)
            watched, update = unsubscribe(request.sid)
            deliveries = spectator_deliveries(watched) if watched else []
        if update is not None:
            announce(*update)
        emit_spectator_deliveries(deliveries)

    def clear_lobby_departure(membership):
        entry = lobby_departures.pop(membership, None)
        if entry is not None and empty_lobbies.get(membership[0]) is entry[1]:
            empty_lobbies.pop(membership[0], None)

    def presence(code, pid, away):
        row = db.session.get(Room, code)
        if not row or row.payload["status"] == "closed":
            return None
        data = copy.deepcopy(row.payload)
        player = next((p for p in players(data) if p["id"] == pid and p.get("key") and not p["bot"]), None)
        if player and player.get("away", False) != away:
            player["away"] = away
            save(row, data)
            return (code, data["revision"])
        return None

    def unsubscribe(sid):
        watched = spectator_rooms.pop(sid, None)
        spectator_profiles.pop(sid, None)
        if watched:
            leave_room(watched, sid=sid, namespace=NAMESPACE)
        previous = subscriptions.pop(sid, None)
        update = None
        if previous:
            leave_room(previous[0], sid=sid, namespace=NAMESPACE)
            if previous not in subscriptions.values():
                update = presence(*previous, away=True)
                schedule_lobby_disconnect(*previous)
        return watched, update

    def schedule_lobby_disconnect(code, pid):
        row = db.session.get(Room, code)
        if not row or row.payload["playMode"] != "online" or row.payload["status"] == "closed":
            return
        game = row.payload.get("game")
        membership = (code, pid)
        if game and game["phase"] != "finished" or membership in subscriptions.values():
            return
        clear_lobby_departure(membership)
        marker = object()
        deadline = time.monotonic() + LOBBY_RECONNECT_SECONDS
        lobby_departures[membership] = (deadline, marker)
        if not any(value[0] == code for value in subscriptions.values()):
            empty_lobbies[code] = marker

    def process_lobby_departures(now=None):
        now = time.monotonic() if now is None else now
        updates = []
        with app.app_context():
            with lock:
                expired = [
                    (membership, deadline, marker)
                    for membership, (deadline, marker) in list(lobby_departures.items())
                    if deadline <= now
                ]
                expired.sort(key=lambda item: item[1])
                for membership, _deadline, marker in expired:
                    entry = lobby_departures.get(membership)
                    if entry is None or entry[1] is not marker:
                        continue
                    lobby_departures.pop(membership, None)
                    code, pid = membership
                    last_departure = empty_lobbies.get(code) is marker
                    if last_departure:
                        empty_lobbies.pop(code, None)
                    if membership in subscriptions.values():
                        continue
                    try:
                        current = db.session.get(Room, code)
                        if not current or current.payload["status"] == "closed":
                            continue
                        data = copy.deepcopy(current.payload)
                        if data.get("game") and data["game"]["phase"] != "finished":
                            continue
                        if last_departure and not any(value[0] == code for value in subscriptions.values()):
                            data.update(status="closed", closedReason="empty")
                            save(current, data)
                            updates.append((code, data["revision"]))
                        else:
                            player = next((p for p in players(data) if p["id"] == pid and p.get("key") and not p["bot"]), None)
                            if player:
                                depart(data, player, "disconnected")
                                save(current, data)
                                updates.append((code, data["revision"]))
                    except Exception:
                        db.session.rollback()
                        app.logger.exception("Lobby disconnect cleanup failed for table %s", code)
        for room_code, revision in updates:
            announce(room_code, revision)
        return len(updates)

    app.extensions["process_lobby_departures"] = process_lobby_departures

    @socketio.on("handandfoot:subscribe", namespace=NAMESPACE)
    def subscribe(values):
        try:
            if not socket_guard(request.sid):
                return {"error": "Please slow down and try again.", "code": "RATE_LIMITED"}
            key = resolve_identity()
            if socket_actors.get(request.sid) != key:
                raise PermissionError("Reconnect after your account changes.")
            if not isinstance(values, dict) or not isinstance(values.get("code"), str):
                return {"error": "Choose a table."}
            user = getattr(g, "handandfoot_user", None)
            deliveries = []
            updates = []
            with lock:
                if (
                    request.sid not in active_sockets
                    or socket_actors.get(request.sid) != key
                    or not socketio.server.manager.is_connected(request.sid, NAMESPACE)
                ):
                    raise PermissionError("Reconnect after your account changes.")
                row = room_for(values["code"])
                if can_spectate(row.payload, actor()):
                    try:
                        join_room(row.code)
                    except ValueError:
                        raise PermissionError("Reconnect after your account changes.")
                    previous_watched = spectator_rooms.pop(request.sid, None)
                    spectator_profiles.pop(request.sid, None)
                    if previous_watched and previous_watched != row.code:
                        leave_room(previous_watched, sid=request.sid, namespace=NAMESPACE)
                    previous_sub = subscriptions.pop(request.sid, None)
                    if previous_sub:
                        if previous_sub[0] != row.code:
                            leave_room(previous_sub[0], sid=request.sid, namespace=NAMESPACE)
                        if previous_sub not in subscriptions.values():
                            update = presence(*previous_sub, away=True)
                            if update is not None:
                                updates.append(update)
                            schedule_lobby_disconnect(*previous_sub)
                    spectator_rooms[request.sid] = row.code
                    if user is not None:
                        spectator_profiles[request.sid] = {
                            "principal": key,
                            "name": user.username,
                            "icon": user.profile_icon or "user",
                        }
                    else:
                        spectator_profiles[request.sid] = {
                            "principal": key,
                            "name": None,
                            "icon": None,
                        }
                    if previous_watched and previous_watched != row.code:
                        deliveries.extend(spectator_deliveries(previous_watched))
                    deliveries.extend(spectator_deliveries(row.code, row.payload))
                else:
                    player = member(row.payload, actor())
                    subscription = (row.code, player["id"])
                    try:
                        join_room(row.code)
                    except ValueError:
                        raise PermissionError("Reconnect after your account changes.")
                    watched = spectator_rooms.pop(request.sid, None)
                    spectator_profiles.pop(request.sid, None)
                    if watched and watched != row.code:
                        leave_room(watched, sid=request.sid, namespace=NAMESPACE)
                    previous = subscriptions.get(request.sid)
                    if previous and previous != subscription:
                        subscriptions.pop(request.sid, None)
                        if previous[0] != row.code:
                            leave_room(previous[0], sid=request.sid, namespace=NAMESPACE)
                        if previous not in subscriptions.values():
                            update = presence(*previous, away=True)
                            if update is not None:
                                updates.append(update)
                            schedule_lobby_disconnect(*previous)
                    subscriptions[request.sid] = subscription
                    empty_lobbies.pop(row.code, None)
                    clear_lobby_departure(subscription)
                    update = presence(*subscription, away=False)
                    if update is not None:
                        updates.append(update)
                    if watched:
                        deliveries.extend(spectator_deliveries(watched, row.payload if watched == row.code else None))
            for room_code, revision in updates:
                announce(room_code, revision)
            emit_spectator_deliveries(deliveries)
            return {"ok": True}
        except (PermissionError, LookupError, AccountsUnavailable):
            return {"error": "Join this table first."}

    def tick():
        try:
            prune_unauthed_sockets()
        except Exception:
            app.logger.exception("Idle Engine.IO cleanup failed")
        try:
            process_lobby_departures()
        except Exception:
            app.logger.exception("Lobby departure cleanup failed")
        with app.app_context():
            now = time.time()
            updates = []
            with lock:
                db.session.expire_all()
                if time.monotonic() >= next_storage_cleanup[0]:
                    try:
                        cleanup_storage()
                    except Exception:
                        db.session.rollback()
                        app.logger.exception("Hand & Foot storage cleanup failed")
                for code in tuple(pending_work):
                    try:
                        row = db.session.get(Room, code)
                        if row is None or not needs_work(row.payload, now):
                            pending_work.discard(code)
                            continue
                        data = copy.deepcopy(row.payload)
                        game = data["game"]
                        data.pop("inactivity", None)
                        changed = data != row.payload
                        bot_seat = pending_bot_seat(game)
                        if bot_seat is not None:
                            player = game["players"][bot_seat]
                            view = engine.project(game, player["id"]) | {"viewerId": player["id"]}
                            try:
                                if game["phase"] == "scoring":
                                    pile = scoring.auto_choice(game, player["team"])
                                    move = {"type": "score_pay", "pileId": pile} if pile else {"type": "score_confirm"}
                                else:
                                    move = bots.decide(view, player.get("botDifficulty", data.get("botDifficulty", bots.DEFAULT_DIFFICULTY)))
                                data["game"] = engine.apply(game, bot_seat, move)
                                changed = True
                            except ValueError:
                                app.logger.exception("Bot move rejected in table %s", row.code)
                                fallback = _bot_fallback_move(game, bot_seat)
                                try:
                                    if fallback is None:
                                        raise ValueError("No legal fallback move available.")
                                    data["game"] = engine.apply(game, bot_seat, fallback)
                                    changed = True
                                except ValueError:
                                    app.logger.exception("Bot fallback rejected in table %s; pausing bot worker for room", row.code)
                                    pending_work.discard(code)
                                    continue
                        elif round_ready(game):
                            game["dealer"] = (game["dealer"] + 1) % len(game["players"])
                            engine.deal_round(game)
                            changed = True
                        if changed:
                            save(row, data)
                            updates.append((row.code, data["revision"]))
                    except Exception:
                        db.session.rollback()
                        pending_work.discard(code)
                        app.logger.exception("Bot worker failed in table %s; pausing bot worker for room", code)
            for room_code, revision in updates:
                announce(room_code, revision)
    app.extensions["tick"] = tick

    def worker():
        with app.app_context():
            try:
                cleanup_storage()
            except Exception:
                db.session.rollback()
                app.logger.exception("Hand & Foot storage cleanup failed")
        while True:
            socketio.sleep(app.config["BOT_INTERVAL"])
            try:
                tick()
            except Exception:
                app.logger.exception("Hand & Foot worker error")

    if app.config["START_WORKER"]:
        socketio.start_background_task(worker)
    from .game_limits import register_limits
    register_limits(app)
    return app


def _bot_fallback_move(game, seat):
    phase = game["phase"]
    player = game["players"][seat]
    if phase == "choose":
        return {"type": "choose", "pile": 0}
    if phase == "draw":
        return {"type": "draw"}
    if phase == "scoring":
        return {"type": "score_auto"} if scoring.options(game, player["team"]) else {"type": "score_confirm"}
    if phase == "play":
        red = next((card_id for card_id in player["hand"] if game["cards"][card_id]["redThree"]), None)
        if red is not None:
            return {"type": "red_three", "cardId": red, "expose": False}
        discard = next((card_id for card_id in player["hand"] if not game["cards"][card_id]["redThree"]), None)
        if discard is not None:
            return {"type": "discard", "cardId": discard}
    return None


def _tokens_match(expected, supplied):
    if not isinstance(expected, str) or not expected or not isinstance(supplied, str):
        return False
    try:
        return secrets.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8"))
    except UnicodeEncodeError:
        return False


def clean_name(value):
    if not isinstance(value, str):
        raise ValueError("Enter a name for your seat.")
    name = ' '.join(value.split())
    if not 1 <= len(name) <= 24 or any(ord(char) < 32 for char in name):
        raise ValueError("Use a name between 1 and 24 characters.")
    return name
