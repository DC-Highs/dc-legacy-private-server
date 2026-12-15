"""The protocol of the Android client (Dragon City 2.0, 2013): login by device, ``/packet/execution``.

The game logic is the one of ``packet.php``; this module only translates the wire format. Differences
the Android client has (recovered from its ``libdc.so``, see the client repository's ``docs/protocol.md``):

* responses are plain JSON signed in the ``x-sp-sign`` header (HMAC-SHA256 of the body);
* accounts are created from the device, there is no cookie: the login answers with ``sp`` (the player id)
  and ``session_id``, and later requests carry them as ``USERID`` and ``user_key``;
* the save the client reads keeps the private state at the top level and lists the dragons of the map
  under ``map.ownedDragons`` by uid, and the eggs by uid under ``map.eggs``;
* the commands are the same, but a few take their arguments in another order (see ``src/mobile_commands.py``).
"""
import hashlib
import hmac
import json
import logging
import secrets
import time
from typing import Any, Dict, Optional, Tuple

from flask import Blueprint, Response, request
from sqlalchemy import select

from src import storage
from src.auth import service
from src.commands.dispatcher import dispatch_commands
from src.db.models import User
from src.db.postgres import session_scope
from src.errors import ApiError
from src.extensions import limiter, player_key
from src.mobile_commands import translate_commands
from src.state import notify
from src.enums import SseEvent

logger = logging.getLogger(__name__)

bp = Blueprint("mobile", __name__)

# `ServiceLocator::loadAppServices` @0x597b48 of libdc.so: the key the client validates responses with.
MOBILE_SIGN_KEY = "RGhXbiy4xEeDnSNX1oBG"
MAX_DATA_BYTES = 256 * 1024
DEVICE_EMAIL_DOMAIN = "mobile.example.com"

# Keys of ``privateState`` the client reads from the top level of ``user`` (PrivateState::parsePrivateState).
PRIVATE_STATE_AT_ROOT = True


def _signed(payload: Any, status: int = 200) -> Response:
    body = json.dumps(payload, separators=(",", ":"))
    signature = hmac.new(MOBILE_SIGN_KEY.encode(), body.encode(), hashlib.sha256).hexdigest()
    return Response(body, status=status, mimetype="application/json", headers={"x-sp-sign": signature})


def _failure(status: int, message: str) -> Response:
    # The client treats any non-200 as "SERVER ERROR"; the text only helps whoever reads the logs.
    logger.warning("Mobile request %s refused (%s): %s", request.path, status, message)
    return Response(message, status=status, mimetype="text/plain")


# --- the save as the Android client wants it ---------------------------------------


def to_mobile_user(save: Dict[str, Any]) -> Dict[str, Any]:
    """The ``user`` node of the login / ``/player/info``: the stored (Flash-shaped) save, reshaped."""
    user = json.loads(json.dumps(save))  # a deep copy that is certainly plain JSON
    game_map = user.setdefault("map", {})

    # The dragon book (type -> [..]) is not what the Android client calls `ownedDragons`: it wants the dragons
    # that live on the island, by uid.
    game_map["dragonBook"] = game_map.get("ownedDragons", {})
    owned: Dict[str, Any] = {}
    for dragon in game_map.get("dragons", []):
        owned[str(dragon.get("id"))] = dragon
    game_map["ownedDragons"] = owned

    eggs: Dict[str, Any] = {}
    for egg in game_map.get("eggs", []):
        eggs[str(egg.get("id"))] = egg
    game_map["eggs"] = eggs
    game_map.setdefault("islandNumber", 1)

    private_state = user.pop("privateState", {}) or {}
    if PRIVATE_STATE_AT_ROOT:
        for key, value in private_state.items():
            user.setdefault(key, value)
    user.setdefault("neighbors", [])
    return user


def _mobile_config(player_id: int) -> Dict[str, Any]:
    config = dict(storage.config_for_player(player_id))
    config.setdefault("STATIC_URL", "/dragoncity/web")
    return config


# --- accounts by device --------------------------------------------------------------


def _device_email(device_uid: str) -> str:
    digest = hashlib.sha256(device_uid.encode("utf-8")).hexdigest()[:24]
    return f"device-{digest}@{DEVICE_EMAIL_DOMAIN}"


def _find_or_create_device_user(device_uid: str, name: str) -> Tuple[int, bool]:
    email = _device_email(device_uid)
    with session_scope() as session:
        user = session.scalar(select(User).where(User.email == email))
        created = user is None
        if user is None:
            user = service.create_user(session, email, secrets.token_urlsafe(24))
            session.flush()
        user_id = user.id
    if created and name:
        with storage.player_lock(user_id):
            save = storage.load_player(user_id)
            if save is not None:
                save["playerInfo"]["name"] = name[: storage.MAX_PLAYER_NAME_LENGTH]
                storage.save_player(save, user_id)
    return user_id, created


def _authorize() -> int:
    token = request.form.get("user_key", "")
    claimed = request.form.get("USERID", "")
    if not token:
        raise ApiError(403, "forbidden", "no user_key")
    with session_scope() as session:
        user = service.resolve_session(session, token)
        user_id: Optional[int] = user.id if user is not None else None
    if user_id is None or (claimed and claimed != str(user_id)):
        raise ApiError(403, "forbidden", "invalid session")
    return user_id


# --- endpoints -------------------------------------------------------------------------


@bp.errorhandler(ApiError)
def _api_error(exc: ApiError):
    return _failure(exc.status, exc.message)


@bp.route("/game/config/prelogin_config", methods=["POST", "GET"])
def prelogin_config():
    config = storage.load_base_config()
    entries = config.get("prelogin_config", [])
    return _signed({"result": True, "maintenance": False, "prelogin_config": entries})


def _account_error(exc: ApiError) -> Response:
    """A refused login, signed and with HTTP 200: the client must be able to tell it from a server failure."""
    logger.info("Mobile account login refused: %s", exc.code)
    return _signed(exc.to_dict())


def _sign_in(form: Any) -> Tuple[int, Optional[str], bool]:
    """Resolve who is logging in: ``(account id, token to reuse or None, created now)``.

    ``email``, ``register`` and ``session`` are additions of this server for the web client (the APK only sends
    ``not-fb`` and ``fb``, which are logins by device).
    """
    kind = form.get("logintype", "")
    if kind == "session":
        token = form.get("user_key", "")
        with session_scope() as session:
            user = service.resolve_session(session, token) if token else None
            if user is None:
                raise ApiError(401, "session_expired", "The session has expired")
            service.ensure_player(user)
            return user.id, token, False
    if kind in ("email", "register"):
        email, password = form.get("email", "")[:254], form.get("password", "")[:256]
        with session_scope() as session:
            if kind == "register":
                user = service.register_user(session, email, password, form.get("confirmPassword", "")[:256])
                session.flush()
            else:
                user = service.authenticate(session, email, password)
                service.ensure_player(user)
            return user.id, None, kind == "register"

    device_uid = (form.get("deviceUid") or form.get("mobileuser") or "").strip()
    if not device_uid or len(device_uid) > 200:
        raise ApiError(400, "missing_device", "missing deviceUid")
    user_id, created = _find_or_create_device_user(device_uid, (form.get("mobileuser") or "").strip() or "Dragonmaster")
    return user_id, None, created


@bp.route("/mobile/aio/login", methods=["POST"])
@limiter.limit("60 per minute")
# The same budgets as /api/auth, so this route is not a way around them to guess passwords or mass-register.
@limiter.limit("20 per hour;5 per minute", exempt_when=lambda: request.form.get("logintype") != "email")
@limiter.limit("10 per hour;3 per minute", exempt_when=lambda: request.form.get("logintype") != "register")
def login():
    kind = request.form.get("logintype", "")
    try:
        user_id, session_id, created = _sign_in(request.form)
    except ApiError as exc:
        if kind in ("email", "register", "session"):
            return _account_error(exc)
        raise

    with session_scope() as session:
        user = session.get(User, user_id)
        user.last_login_at = service.utcnow()
        is_guest = user.email.endswith(f"@{DEVICE_EMAIL_DOMAIN}")
        account = {"guest": is_guest, "email": None if is_guest else user.email}
        if session_id is None:
            session_id = service.start_session(session, user, request.remote_addr, request.headers.get("User-Agent"))

    with storage.player_lock(user_id):
        save = storage.load_player(user_id)
        if save is None:
            return _failure(404, "save not found")
        storage.save_player(save, user_id)
    logger.info("Mobile login of player %s (%s)", user_id, "new account" if created else "existing")

    return _signed({
        "sp": str(user_id),
        "session_id": session_id,
        "mobile_user_tp": f"mobile-{user_id}",
        "account": account,
        "user": to_mobile_user(save),
        "config": _mobile_config(user_id),
    })


@bp.route("/mobile/logout", methods=["POST"])
def logout():
    token = request.form.get("user_key", "")
    if token:
        with session_scope() as session:
            service.end_session(session, token)
    return _signed({"result": True})


@bp.route("/player/info", methods=["POST"])
def player_info():
    user_id = _authorize()
    target = request.form.get("user") or str(user_id)
    if target != str(user_id):
        # Visiting someone else follows the same rules as the Flash client: friends only.
        from src import friends

        with session_scope() as session:
            allowed = target.isdigit() and friends.are_friends(session, user_id, int(target))
        if not allowed:
            return _failure(404, "not a neighbour")
        save = storage.peek_player(int(target))
    else:
        with storage.player_lock(user_id):
            save = storage.load_player(user_id)
            if save is not None:
                storage.save_player(save, user_id)
    if save is None:
        return _failure(404, "save not found")
    return _signed(to_mobile_user(save))


@bp.route("/packet/execution", methods=["POST"])
@limiter.limit("600 per minute", key_func=player_key)
def packet_execution():
    user_id = _authorize()
    data = request.form.get("data", "")
    if len(data) > MAX_DATA_BYTES:
        return _failure(413, "packet too large")
    try:
        batch = json.loads(data)
        commands = batch["commands"]
    except (ValueError, KeyError, TypeError):
        return _failure(400, "VALIDATION ERROR")

    with storage.player_lock(user_id):
        save = storage.load_player(user_id)
        if save is None:
            return _failure(404, "save not found")
        config = storage.config_for_player(user_id)
        translated = translate_commands(commands, save, config)
        outcome = dispatch_commands(user_id, save, config, translated)
        storage.save_player(save, user_id)

    notify(user_id, SseEvent.GAME_SAVED)
    responses = []
    for sent, answer in zip(commands, outcome.responses):
        answer = {key: value for key, value in answer.items() if key != "error" or value is not None}
        # The client matches each answer to its command by `cmd` and `number` (both are strings on the wire).
        answer["cmd"] = sent.get("cmd") if isinstance(sent, dict) else None
        answer["number"] = sent.get("number") if isinstance(sent, dict) else None
        responses.append(answer)
    return _signed({"result": True, "response": responses, "ts": int(time.time())})


@bp.route("/mobile/crash", methods=["POST"])
@bp.route("/mobile/notifications", methods=["POST"])
@bp.route("/mobile/tutorial", methods=["POST"])
def ignored():
    return _signed({"result": True})
