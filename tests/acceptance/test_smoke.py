"""Black-box acceptance smoke tests against the real isolated finances-v2 stack."""

from __future__ import annotations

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
