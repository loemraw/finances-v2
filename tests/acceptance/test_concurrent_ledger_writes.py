"""Black-box acceptance tests for concurrent writes serializing into one linear ledger history."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from typing import Any

import httpx
import pytest

from .conftest import LiveStack, run_live_stack
from .test_accounts import ASSET_TABLES, _assert_asset_shape, _has_patch
from .test_asset_rates import SETTING_TABLES

# Requests sent at once in every round, each on its own HTTP connection.
CONCURRENT_REQUESTS = 10
# Independent-mutation rounds run against one stack; every round must stay clean.
MUTATION_ROUNDS = 3
# Unknown-asset rounds each need a stack with no unknown asset yet.
UNKNOWN_ASSET_ROUNDS = 2
REQUEST_TIMEOUT = 30.0
# Simultaneous read-only rounds sent before each burst of writes.
WARM_UP_ROUNDS = 3

Outcome = httpx.Response | httpx.HTTPError | threading.BrokenBarrierError
RequestFn = Callable[[httpx.Client], httpx.Response]


def _open_warm_clients(
    stack: ExitStack, app_url: str, count: int
) -> list[httpx.Client]:
    """Open `count` clients, each holding its own already-established keep-alive connection."""
    clients: list[httpx.Client] = []
    for _ in range(count):
        client = stack.enter_context(
            httpx.Client(
                base_url=app_url,
                timeout=REQUEST_TIMEOUT,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            )
        )
        warm = client.get("/api/health")
        assert warm.status_code == 200, warm.text
        clients.append(client)
    return clients


def _warm_server_concurrently(clients: list[httpx.Client]) -> None:
    """Send rounds of simultaneous read-only requests so the server is ready for parallel work."""
    for _ in range(WARM_UP_ROUNDS):
        outcomes = _send_together(
            clients,
            [lambda c: c.get("/api/assets", params={"include_unknown": "true"})]
            * len(clients),
        )
        assert all(r.status_code == 200 for r in _responses(outcomes)), _describe(
            outcomes
        )


def _send_together(
    clients: list[httpx.Client], requests: list[RequestFn]
) -> list[Outcome]:
    """Release every request at the same instant from its own thread and connection."""
    assert len(clients) == len(requests)
    barrier = threading.Barrier(len(requests))
    outcomes: list[Outcome | None] = [None] * len(requests)

    def worker(index: int) -> None:
        try:
            barrier.wait(timeout=REQUEST_TIMEOUT)
            outcomes[index] = requests[index](clients[index])
        except (httpx.HTTPError, threading.BrokenBarrierError) as exc:
            outcomes[index] = exc

    threads = [
        threading.Thread(target=worker, args=(i,), daemon=True)
        for i in range(len(requests))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=REQUEST_TIMEOUT * 2)
        assert not thread.is_alive(), "concurrent request did not finish"
    assert all(outcome is not None for outcome in outcomes), "a request raised"
    return [outcome for outcome in outcomes if outcome is not None]


def _describe(outcomes: list[Outcome]) -> list[str]:
    described: list[str] = []
    for outcome in outcomes:
        if isinstance(outcome, httpx.Response):
            described.append(f"{outcome.status_code}: {outcome.text[:200]}")
        else:
            described.append(f"{type(outcome).__name__}: {outcome}")
    return described


def _responses(outcomes: list[Outcome]) -> list[httpx.Response]:
    """Require that every concurrent request produced an HTTP response."""
    assert all(isinstance(o, httpx.Response) for o in outcomes), _describe(outcomes)
    return [o for o in outcomes if isinstance(o, httpx.Response)]


def _health(client: httpx.Client) -> dict[str, Any]:
    resp = client.get("/api/health")
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["status"] == "ok"
    return payload


def _all_commits_newest_first(client: httpx.Client) -> list[dict[str, Any]]:
    resp = client.get("/api/history/commits", params={"limit": 200})
    assert resp.status_code == 200, resp.text
    commits = resp.json()
    assert isinstance(commits, list)
    assert len(commits) < 200, "history exceeds one page; test must page"
    return commits


def _assert_linear_chain(commits_newest_first: list[dict[str, Any]]) -> None:
    """The full history is one unbroken chain: None -> c1 -> c2 -> ... -> HEAD."""
    oldest_first = list(reversed(commits_newest_first))
    ids = [commit["id"] for commit in oldest_first]
    assert len(set(ids)) == len(ids), f"duplicate commit ids: {ids}"
    previous: int | None = None
    for commit in oldest_first:
        assert commit["parent_id"] == previous, (
            f"commit {commit['id']} has parent_id {commit['parent_id']}, "
            f"expected {previous}; chain ids oldest first: {ids}"
        )
        previous = commit["id"]


@pytest.fixture(scope="module")
def concurrency_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveStack]:
    with run_live_stack(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="acceptance-backend-concurrency.log",
    ) as stack:
        yield stack


# ---------------------------------------------------------------------------
# Concurrent POST /api/assets/unknown against an empty stack
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("round_number", range(1, UNKNOWN_ASSET_ROUNDS + 1))
def test_concurrent_unknown_asset_requests_create_it_once_with_one_commit(
    tmp_path_factory: pytest.TempPathFactory,
    round_number: int,
) -> None:
    with (
        run_live_stack(
            tmp_path_factory,
            seed_profile="empty",
            log_filename=f"acceptance-backend-concurrent-unknown-{round_number}.log",
        ) as stack,
        ExitStack() as clients_stack,
        httpx.Client(base_url=stack.app_url, timeout=REQUEST_TIMEOUT) as client,
    ):
        before = _health(client)
        assert before["head_commit_id"] is None
        assert before["commit_count"] == 0

        clients = _open_warm_clients(clients_stack, stack.app_url, CONCURRENT_REQUESTS)
        _warm_server_concurrently(clients)
        assert _health(client)["commit_count"] == 0
        outcomes = _send_together(
            clients,
            [lambda c: c.post("/api/assets/unknown")] * CONCURRENT_REQUESTS,
        )
        responses = _responses(outcomes)
        statuses = sorted(resp.status_code for resp in responses)
        assert statuses == [200] * (CONCURRENT_REQUESTS - 1) + [201], _describe(
            outcomes
        )

        payloads = [resp.json() for resp in responses]
        first = payloads[0]
        _assert_asset_shape(first)
        assert first["is_unknown"] is True
        assert all(payload == first for payload in payloads), payloads

        after = _health(client)
        assert after["commit_count"] == 1
        commits = _all_commits_newest_first(client)
        assert len(commits) == 1
        _assert_linear_chain(commits)
        assert after["head_commit_id"] == commits[0]["id"]
        assert _has_patch(
            commits[0], tables=ASSET_TABLES, op="insert", row_pk=first["id"]
        )

        listed = client.get("/api/assets", params={"include_unknown": "true"})
        assert listed.status_code == 200, listed.text
        unknown_assets = [a for a in listed.json() if a["is_unknown"]]
        assert unknown_assets == [first]


# ---------------------------------------------------------------------------
# Concurrent independent mutations keep a linear history
# ---------------------------------------------------------------------------


def _asset_request(name: str, symbol: str, reason: str) -> RequestFn:
    def send(client: httpx.Client) -> httpx.Response:
        return client.post(
            "/api/assets", json={"name": name, "symbol": symbol, "reason": reason}
        )

    return send


def _setting_request(key: str, value: str, reason: str) -> RequestFn:
    def send(client: httpx.Client) -> httpx.Response:
        return client.put(
            f"/api/settings/{key}", json={"value": value, "reason": reason}
        )

    return send


def test_concurrent_independent_mutations_all_persist_on_one_linear_chain(
    concurrency_stack: LiveStack,
) -> None:
    with (
        ExitStack() as clients_stack,
        httpx.Client(
            base_url=concurrency_stack.app_url, timeout=REQUEST_TIMEOUT
        ) as client,
    ):
        clients = _open_warm_clients(
            clients_stack, concurrency_stack.app_url, CONCURRENT_REQUESTS
        )
        for round_number in range(1, MUTATION_ROUNDS + 1):
            _warm_server_concurrently(clients)
            before = _health(client)
            assets = [
                (
                    f"Concurrent Asset R{round_number} N{i}",
                    f"CCR{round_number}N{i}",
                    f"Concurrent asset R{round_number} N{i}",
                )
                for i in range(CONCURRENT_REQUESTS // 2)
            ]
            settings = [
                (
                    f"concurrent_r{round_number}_n{i}",
                    f"value-r{round_number}-n{i}",
                    f"Concurrent setting R{round_number} N{i}",
                )
                for i in range(CONCURRENT_REQUESTS - len(assets))
            ]
            requests: list[RequestFn] = []
            for asset_args, setting_args in zip(assets, settings, strict=True):
                requests.append(_asset_request(*asset_args))
                requests.append(_setting_request(*setting_args))

            outcomes = _send_together(clients, requests)
            responses = _responses(outcomes)
            assert all(200 <= resp.status_code < 300 for resp in responses), (
                f"round {round_number}: {_describe(outcomes)}"
            )

            asset_ids_by_reason: dict[str, int] = {}
            for resp, (name, symbol, reason) in zip(
                responses[0::2], assets, strict=True
            ):
                created = resp.json()
                _assert_asset_shape(created)
                assert created["name"] == name
                assert created["symbol"] == symbol
                asset_ids_by_reason[reason] = created["id"]
            for resp, (key, value, _reason) in zip(
                responses[1::2], settings, strict=True
            ):
                assert resp.json() == {"key": key, "value": value}

            after = _health(client)
            assert after["commit_count"] == before["commit_count"] + len(requests)

            commits = _all_commits_newest_first(client)
            assert len(commits) == after["commit_count"]
            _assert_linear_chain(commits)
            assert commits[0]["id"] == after["head_commit_id"]

            new_commits = commits[: len(requests)]
            by_reason: dict[str, list[dict[str, Any]]] = {}
            for commit in new_commits:
                by_reason.setdefault(commit["reason"], []).append(commit)
            expected_reasons = {reason for _, _, reason in assets} | {
                reason for _, _, reason in settings
            }
            assert set(by_reason) == expected_reasons
            assert all(len(group) == 1 for group in by_reason.values())
            for reason, asset_id in asset_ids_by_reason.items():
                assert _has_patch(
                    by_reason[reason][0],
                    tables=ASSET_TABLES,
                    op="insert",
                    row_pk=asset_id,
                )
            for key, _value, reason in settings:
                assert _has_patch(
                    by_reason[reason][0], tables=SETTING_TABLES, op="insert", row_pk=key
                )

            listed_assets = client.get("/api/assets")
            assert listed_assets.status_code == 200, listed_assets.text
            persisted_assets = {(a["name"], a["symbol"]) for a in listed_assets.json()}
            for name, symbol, _reason in assets:
                assert (name, symbol) in persisted_assets

            listed_settings = client.get("/api/settings")
            assert listed_settings.status_code == 200, listed_settings.text
            persisted_settings = {s["key"]: s["value"] for s in listed_settings.json()}
            for key, value, _reason in settings:
                assert persisted_settings.get(key) == value
