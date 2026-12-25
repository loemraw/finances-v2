"""Black-box acceptance smoke tests against the real isolated finances-v2 stack."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx

from .conftest import LiveStack


def test_real_stack_serves_spa_health_and_boundary_fakes(live_stack: LiveStack) -> None:
    root_resp = httpx.get(f"{live_stack.app_url}/")
    assert root_resp.status_code == 200
    assert "text/html" in root_resp.headers["content-type"]
    assert "<title>finances-v2</title>" in root_resp.text

    health = httpx.get(f"{live_stack.app_url}/api/health").json()
    assert health["status"] == "ok"
    assert health["head_commit_id"] == 1
    assert health["commit_count"] == 1

    # Both local boundary fakes are alive and controllable in the isolated stack.
    assert httpx.get(f"{live_stack.simplefin_url}/_health").status_code == 200
    assert httpx.get(f"{live_stack.plaid_url}/_health").status_code == 200


def test_api_mutation_records_immutable_ledger_commit_and_patch(
    live_stack: LiveStack,
) -> None:
    resp = httpx.put(
        f"{live_stack.app_url}/api/settings/timezone",
        json={"value": "America/New_York", "reason": "Acceptance test timezone update"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"key": "timezone", "value": "America/New_York"}

    commits = httpx.get(
        f"{live_stack.app_url}/api/history/commits", params={"limit": 5}
    ).json()
    latest = commits[0]
    assert latest["actor"] == "user"
    assert latest["reason"] == "Acceptance test timezone update"
    assert latest["parent_id"] == 1
    assert any(
        p["table_name"] == "app_setting"
        and p["row_pk"] == "timezone"
        and p["op"] == "update"
        and p["diff"]["value"]
        == {"old": "America/Los_Angeles", "new": "America/New_York"}
        for p in latest["patches"]
    )


def test_simultaneous_first_saves_of_a_setting_all_succeed(
    live_stack: LiveStack,
) -> None:
    clients = 8
    start = Barrier(clients)

    def put(key: str, value: str) -> int:
        start.wait(timeout=10)
        url = f"{live_stack.app_url}/api/settings/{key}"
        return httpx.put(url, json={"value": value}, timeout=15.0).status_code

    # Several keys, because one round alone can miss the race.
    keys = [f"race_{n}" for n in range(10)]
    values = [str(n) for n in range(clients)]
    with ThreadPoolExecutor(clients) as pool:
        statuses = {key: list(pool.map(put, [key] * clients, values)) for key in keys}

    assert statuses == {key: [200] * clients for key in keys}
    stored = {
        row["key"]: row["value"]
        for row in httpx.get(f"{live_stack.app_url}/api/settings").json()
    }
    assert all(stored[key] in values for key in keys)
