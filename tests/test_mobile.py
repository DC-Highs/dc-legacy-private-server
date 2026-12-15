"""The Android client's protocol: login by device, signed responses, translated commands."""
import hashlib
import hmac
import json

from conftest import PASSWORD

MOBILE_KEY = b"RGhXbiy4xEeDnSNX1oBG"


def post(client, path, **form):
    response = client.post(path, data=form)
    return response


def check_signature(response):
    expected = hmac.new(MOBILE_KEY, response.data, hashlib.sha256).hexdigest()
    assert response.headers["x-sp-sign"] == expected


def login(client, device="device-1"):
    response = post(client, "/mobile/aio/login", logintype="not-fb", deviceUid=device, mobileuser="Ana", language="en")
    assert response.status_code == 200, response.get_data(as_text=True)
    check_signature(response)
    return response.get_json()


def execute(client, session, *commands):
    batch = {"first_number": 1, "ts": 1, "commands": [
        {"cmd": c[0], "number": str(i), "time": "1", "args": list(c[1]) if len(c) > 1 else []}
        for i, c in enumerate(commands, 1)
    ]}
    response = post(client, "/packet/execution", USERID=session["sp"], user_key=session["session_id"],
                    platform="android", data=json.dumps(batch))
    assert response.status_code == 200, response.get_data(as_text=True)
    check_signature(response)
    return response.get_json()


def test_login_creates_the_account_once_and_signs_the_answer(client):
    first = login(client)
    again = login(client)
    other = login(client, "device-2")
    assert first["sp"] == again["sp"] != other["sp"]
    assert first["session_id"] != again["session_id"]
    assert first["config"]["items"] and first["config"]["levels"]


def test_the_user_node_has_the_shape_the_android_parsers_read(client):
    user = login(client)["user"]
    assert {"playerInfo", "map", "timestamp"} <= user.keys()
    assert "privateState" not in user and "goals" in user
    assert isinstance(user["map"]["ownedDragons"], dict) and isinstance(user["map"]["eggs"], dict)
    assert user["playerInfo"]["pid"] == login(client)["sp"]


def test_requests_without_a_valid_session_are_refused(client):
    session = login(client)
    response = post(client, "/packet/execution", USERID=session["sp"], user_key="nope", data="{}")
    assert response.status_code == 403
    response = post(client, "/player/info", USERID="999", user_key=session["session_id"])
    assert response.status_code == 403


def test_buy_picks_the_unique_id_and_move_and_sell_work(client):
    session = login(client)
    before = post(client, "/player/info", USERID=session["sp"], user_key=session["session_id"]).get_json()
    gold = before["playerInfo"]["gold"]

    answer = execute(client, session, ("buy", [16, 40, 40, 0]))
    assert answer["response"][0]["cmd"] == "buy" and answer["response"][0]["number"] == "1"

    after = post(client, "/player/info", USERID=session["sp"], user_key=session["session_id"]).get_json()
    new_ids = set(after["map"]["items"]) - set(before["map"]["items"])
    assert len(new_ids) == 1
    new_id = new_ids.pop()
    assert after["map"]["items"][new_id][:3] == [16, 40, 40]
    assert after["playerInfo"]["gold"] == gold - 100

    execute(client, session, ("move", [new_id, 44, 41, 0]))
    execute(client, session, ("sell", [new_id]))
    final = post(client, "/player/info", USERID=session["sp"], user_key=session["session_id"]).get_json()
    assert new_id not in final["map"]["items"]
    assert final["playerInfo"]["gold"] == gold - 100 + 50


def test_daily_bonus_pays_once_a_day(client):
    session = login(client)
    info = lambda: post(client, "/player/info", USERID=session["sp"], user_key=session["session_id"]).get_json()["playerInfo"]
    food = info()["food"]
    execute(client, session, ("win_daily_bonus", [1]))
    assert info()["food"] == food + 250
    execute(client, session, ("win_daily_bonus", [1]))
    assert info()["food"] == food + 250


def test_upgrade_is_paid_with_the_cost_of_the_next_item(client):
    session = login(client)
    info = lambda: post(client, "/player/info", USERID=session["sp"], user_key=session["session_id"]).get_json()
    execute(client, session, ("buy", [16, 40, 40, 0]))
    before = info()
    farm = [k for k, v in before["map"]["items"].items() if v[0] == 16 and v[1:3] == [40, 40]][0]

    execute(client, session, ("upgrade", [farm]))  # a Big Food Farm costs 25000 gold: refused, the player is poor
    assert info()["map"]["items"][farm][0] == 16

    save = info()
    assert save["playerInfo"]["gold"] < 25000


def test_answers_have_no_error_key_unless_there_is_an_error(client):
    session = login(client)
    answer = execute(client, session, ("ping",), ("buy", [16, 40, 40, 0]))
    assert all("error" not in item for item in answer["response"])
    assert login(client)["user"]["playerInfo"]["name"] == "Ana"


# --- accounts with email and password (the web client) ----------------------------------


def account_login(client, kind, **form):
    response = post(client, "/mobile/aio/login", logintype=kind, deviceUid="device-1", **form)
    assert response.status_code == 200, response.get_data(as_text=True)
    check_signature(response)
    return response.get_json()


def test_an_email_login_opens_the_account_and_not_the_device_one(client):
    guest = login(client)
    created = account_login(client, "register", email="ana@example.com", password=PASSWORD, confirmPassword=PASSWORD)
    again = account_login(client, "email", email="Ana@example.com", password=PASSWORD)
    assert created["sp"] == again["sp"] != guest["sp"]
    assert guest["account"] == {"guest": True, "email": None}
    assert again["account"] == {"guest": False, "email": "ana@example.com"}


def test_the_site_account_works_in_the_mobile_login(client, player):
    assert account_login(client, "email", email="player@example.com", password=PASSWORD)["sp"] == str(player["id"])


def test_refused_account_logins_say_why_and_open_nothing(client, player):
    wrong = account_login(client, "email", email="player@example.com", password="not the password")
    assert wrong["error"]["code"] == "invalid_credentials" and "session_id" not in wrong
    taken = account_login(client, "register", email="player@example.com", password=PASSWORD, confirmPassword=PASSWORD)
    assert taken["error"]["fields"].keys() == {"email"}
    mismatch = account_login(client, "register", email="b@example.com", password=PASSWORD, confirmPassword="other")
    assert mismatch["error"]["fields"].keys() == {"confirmPassword"}


def test_a_session_is_resumed_until_logout(client):
    first = login(client)
    resumed = account_login(client, "session", user_key=first["session_id"])
    assert (resumed["sp"], resumed["session_id"]) == (first["sp"], first["session_id"])
    check_signature(post(client, "/mobile/logout", user_key=first["session_id"]))
    assert account_login(client, "session", user_key=first["session_id"])["error"]["code"] == "session_expired"
    assert account_login(client, "session")["error"]["code"] == "session_expired"


def test_password_guessing_is_limited_but_device_logins_are_not(client, player):
    form = {"logintype": "email", "email": "player@example.com", "password": "nope"}
    assert [post(client, "/mobile/aio/login", **form).status_code for _ in range(6)] == [200] * 5 + [429]
    login(client)
