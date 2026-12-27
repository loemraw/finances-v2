"""Another site open in the same browser can't change the books."""

from __future__ import annotations

from typing import Any

from .conftest import TRUSTED_ORIGIN, LiveStack
from .driver import ASSETS, App, Folder

SAVINGS = "Assets:Ally Bank:Savings"

Write = tuple[str, str, dict[str, Any], dict[str, str]]


def one_write_of_each_kind(app: App, books: Folder) -> list[Write]:
    """Writes that all work when they come from the app's own pages, in this order."""
    books.fill(
        accounts=ASSETS.replace("  ; main:", "")
        + f"account {SAVINGS}  ; bank:Ally Bank\naccount Equity:Start\n",
        entries=f"{books.day(-9)} Start  ; id:start\n"
        f"    {SAVINGS}  100 USD\n    Equity:Start",
    )
    app.send("POST", "/api/accounts", {"name": "Temporary", "kind": "other"})
    created = app.changes()[0]["id"]
    text = app.get("/api/entries/start")["text"]
    update = {"asset": "USD", "quantity": "5", "date": books.day()}
    return [
        ("PUT", "/api/book/main", {"symbol": "USD"}, {}),
        ("POST", "/api/accounts", {"name": "New", "kind": "other"}, {}),
        ("PATCH", "/api/account", {"last4": "1234"}, {"id": SAVINGS}),
        ("POST", "/api/account/updates", update, {"id": SAVINGS}),
        ("DELETE", "/api/entries/start", {"expected": text}, {}),
        ("POST", f"/api/history/{created}/undo", {}, {}),
    ]


def test_writes_from_another_site_are_refused(
    app: App, books: Folder, live_stack: LiveStack
) -> None:
    writes = one_write_of_each_kind(app, books)
    host = live_stack.app_url.removeprefix("http://")
    others = [
        "null",  # what a sandboxed frame or a local file sends
        live_stack.simplefin_url,  # the same machine, on another port
        f"http://{host}.evil.example",
        f"https://evil.example/{host}",
        f"{TRUSTED_ORIGIN}.evil.example",
    ]

    for method, path, body, params in writes:
        headers = {"Origin": "https://evil.example"}
        app.refused(method, path, body, status=403, headers=headers, **params)
    method, path, body, params = writes[1]
    for origin in others:
        headers = {"Origin": origin}
        app.refused(method, path, body, status=403, headers=headers, **params)

    # The very same writes work from the app's own pages.
    for method, path, body, params in writes:
        response = app.client.request(
            method,
            path,
            json=body,
            params=params,
            headers={"Origin": live_stack.app_url},
        )
        assert response.is_success, f"{method} {path}: {response.text}"


def test_an_address_in_the_settings_may_write(app: App, books: Folder) -> None:
    for method, path, body, params in one_write_of_each_kind(app, books):
        response = app.client.request(
            method,
            path,
            json=body,
            params=params,
            headers={"Origin": TRUSTED_ORIGIN},
        )
        assert response.is_success, f"{method} {path}: {response.text}"


def test_behind_a_proxy_that_changes_the_host(app: App, books: Folder) -> None:
    """The app sees its own host, and the page has another. The browser tells whether they match."""
    writes = one_write_of_each_kind(app, books)
    page = {"Origin": "https://books.example"}

    for method, path, body, params in writes:
        for site in ("cross-site", "same-site", "none", ""):
            headers = page | {"Sec-Fetch-Site": site}
            app.refused(method, path, body, status=403, headers=headers, **params)

    for method, path, body, params in writes:
        headers = page | {"Sec-Fetch-Site": "same-origin"}
        response = app.client.request(
            method, path, json=body, params=params, headers=headers
        )
        assert response.is_success, f"{method} {path}: {response.text}"


def test_only_json_is_accepted(app: App, books: Folder) -> None:
    """A form on another site can send these without the browser asking first."""
    for method, path, body, params in one_write_of_each_kind(app, books):
        for kind in (
            "text/plain",
            "application/x-www-form-urlencoded",
            "multipart/form-data; boundary=x",
        ):
            headers = {"Content-Type": kind}
            app.refused(method, path, body, headers=headers, **params)
