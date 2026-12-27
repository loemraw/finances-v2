"""What goes wrong at a bank or at Plaid, and that the rest works on."""

from __future__ import annotations

from .banks import CHECKING, OTHER_CHECKING, PLATYPUS, TARTAN, Banks, new

AGAIN = f"{PLATYPUS} wants you to log in again."
ELSEWHERE = (
    f"{PLATYPUS} wants you to sort something out on its own site first. "
    "Then log in again here."
)
AWAY = f"{PLATYPUS} isn't answering Plaid right now. Sync again later."
LOST = (
    "Plaid can't reach this bank for you any more. Disconnect it, and connect it again."
)
UNKNOWN = "Plaid doesn't know this connection with the app's keys. Check them, or disconnect it."

# What Plaid says about a bank, with its kind of error: the message, and whether to log in.
AT_THE_BANK = {
    ("ITEM_LOGIN_REQUIRED", "ITEM_ERROR"): (AGAIN, True),
    ("ACCESS_NOT_GRANTED", "ITEM_ERROR"): (AGAIN, True),
    ("INVALID_CREDENTIALS", "ITEM_ERROR"): (AGAIN, True),
    ("INVALID_UPDATED_USERNAME", "ITEM_ERROR"): (AGAIN, True),
    ("MANUAL_VERIFICATION_REQUIRED", "ITEM_ERROR"): (AGAIN, True),
    ("INSUFFICIENT_CREDENTIALS", "ITEM_ERROR"): (AGAIN, True),
    ("ITEM_LOCKED", "ITEM_ERROR"): (ELSEWHERE, True),
    ("PASSWORD_RESET_REQUIRED", "ITEM_ERROR"): (ELSEWHERE, True),
    ("USER_SETUP_REQUIRED", "ITEM_ERROR"): (ELSEWHERE, True),
    ("INSTITUTION_DOWN", "INSTITUTION_ERROR"): (AWAY, False),
    ("INSTITUTION_NOT_RESPONDING", "INSTITUTION_ERROR"): (AWAY, False),
    ("ITEM_NOT_FOUND", "ITEM_ERROR"): (LOST, False),
    ("NO_ACCOUNTS", "ITEM_ERROR"): (LOST, False),
    ("ITEM_NOT_SUPPORTED", "ITEM_ERROR"): (LOST, False),
    ("USER_PERMISSION_REVOKED", "ITEM_ERROR"): (LOST, False),
    ("INSTITUTION_NO_LONGER_SUPPORTED", "INSTITUTION_ERROR"): (LOST, False),
}


def test_a_problem_at_one_bank(banks: Banks) -> None:
    """It's at that connection, which keeps what it has, and the other one syncs."""
    banks.bring_in(PLATYPUS, new("Checking"))
    banks.bring_in(TARTAN, new("Travel"))
    listed, files = banks.listed(), banks.books.files()

    wrong, seen = {}, set()
    for (code, kind), (message, needs_login) in AT_THE_BANK.items():
        banks.plaid.fails(code, type=kind, bank=0)
        answer = banks.sync_at(PLATYPUS)
        assert (answer["added"], answer["moves"], answer["balances"]) == (0, 0, 0), code
        problem = banks.at(PLATYPUS)["problem"]
        assert answer["connection"]["problem"] == problem
        expected = {
            "message": message,
            "url": None,
            "needs_login": needs_login,
            "needs_token": False,
        }
        if problem != expected:
            wrong[code] = problem
        if message not in seen:
            assert banks.sync_at(TARTAN)["connection"]["problem"] is None
        seen.add(message)
    assert wrong == {}

    # One that isn't known here says what Plaid does, without what nobody should see.
    said = "Broken for access-sandbox-0123abcd-01ab-23cd-45ef-0123456789ab today"
    banks.plaid.fails("SOMETHING_NEW", message=said, bank=0)
    message = banks.sync_at(PLATYPUS)["connection"]["problem"]["message"]
    assert message.startswith("Broken for")
    assert "0123" not in message
    assert not any("0123abcd" in answer for answer in banks.heard)
    assert "0123abcd" not in banks.stack.log_path.read_text(encoding="utf-8")

    assert (banks.listed(), banks.books.files()) == (listed, files)
    banks.plaid.works()
    assert banks.sync_at(PLATYPUS)["connection"]["problem"] is None


def test_a_problem_at_plaid(banks: Banks) -> None:
    """The sync is refused and the connection says why. A login that was needed before
    still is, and every page goes on saying so."""
    banks.bring_in(PLATYPUS, new("Checking"))
    failures = [
        ({"code": "network"}, 502),
        ({"code": "network", "after": 1}, 502),
        ({"code": "INTERNAL_SERVER_ERROR", "type": "API_ERROR", "status": 500}, 502),
        ({"code": "RATE_LIMIT", "type": "RATE_LIMIT_EXCEEDED", "status": 429}, 429),
        ({"code": "INVALID_API_KEYS", "type": "INVALID_INPUT"}, 503),
        ({"code": "INVALID_ACCESS_TOKEN", "type": "INVALID_INPUT"}, 503),
    ]
    for before in (None, AGAIN):
        if before:
            banks.plaid.fails("ITEM_LOGIN_REQUIRED")
            banks.sync_at(PLATYPUS)
        assert (banks.at(PLATYPUS)["problem"] or {}).get("message") == before
        alerts = banks.app.get("/api/alerts")["alerts"]
        assert [alert["kind"] for alert in alerts] == (["login"] if before else [])
        for failure, status in failures:
            banks.plaid.tell("fail", **failure)
            says = banks.sync_refused(PLATYPUS, status)
            assert (says == UNKNOWN) == (failure["code"] == "INVALID_ACCESS_TOKEN")
            assert banks.app.get("/api/alerts")["alerts"] == alerts
        banks.plaid.works()
    assert banks.sync_at(PLATYPUS)["connection"]["problem"] is None


def test_logging_in_again(banks: Banks) -> None:
    """The same connection goes on, with what came in between."""
    ids = banks.plaid.ids(banks.day(-30), banks.day(0), 0)
    banks.plaid.tell("transactions", leave_out=[ids["Late Kiosk"]])
    banks.bring_in(PLATYPUS, new("Checking"))
    banks.bring_in(TARTAN, new("Travel"))
    before = banks.listed()
    banks.plaid.works()
    banks.plaid.fails("ITEM_LOGIN_REQUIRED", bank=0)
    connection = banks.sync_at(PLATYPUS)["connection"]
    assert connection["problem"]["needs_login"]

    banks.open_page(connection["id"])
    assert banks.waiting()
    banks.plaid.person("give_up")
    nothing = {"connections": [], "gave_up": False, "waiting": False}
    gave_up = {"gave_up": True, "gave_up_on": connection["id"]}
    assert banks.finish() == nothing | gave_up
    assert banks.finish() == nothing | {"gave_up_on": None}
    assert banks.at(PLATYPUS) == connection

    banks.open_page(connection["id"])
    banks.plaid.person("finish", until="at_bank")
    answer = banks.finish()
    assert (answer["connections"], answer["waiting"]) == ([], True)
    # Plaid's page says that it worked, and asks for a phone number. Many close it there.
    banks.plaid.person("finish", until="connected")
    answer = banks.finish()

    assert [c["id"] for c in answer["connections"]] == [connection["id"]]
    assert (answer["gave_up"], answer["waiting"], banks.waiting()) == (
        False,
        False,
        False,
    )
    assert len(banks.connections()) == 2
    answer = banks.sync_at(PLATYPUS)
    assert (answer["added"], answer["connection"]["problem"]) == (1, None)
    listed = banks.listed()
    assert [entry for entry in listed if entry.text != "Late Kiosk"] == before
    assert len(listed) == len(before) + 1
    assert [a["account"] for a in answer["connection"]["accounts"] if a["account"]] == [
        CHECKING
    ]
    assert banks.sync_at(PLATYPUS)["added"] == 0
    assert OTHER_CHECKING in banks.books.balances()
