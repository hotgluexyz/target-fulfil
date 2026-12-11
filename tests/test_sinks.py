"""Behavioral tests for Fulfil's Airwallex wallet sinks."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest
from hotglue_singer_sdk.target_sdk import target as sdk_target

from target_fulfil.client import FulfilSink
from target_fulfil.sinks import BankAccountsSink, BankStatementTransactionsSink
from target_fulfil.target import TargetFulfil


def make_sink(sink_class, state):
    """Build the minimum sink object needed by the public sink hooks."""
    sink = object.__new__(sink_class)
    sink.latest_state = state
    sink._target = SimpleNamespace(_latest_state=state)
    return sink


@pytest.mark.parametrize(
    ("config", "workspace"),
    [
        ({}, "https://dev.fulfil.io"),
        ({"base_url": "https://workspace.fulfil.io"}, "https://workspace.fulfil.io"),
        ({"base_url": "https://workspace.fulfil.io/"}, "https://workspace.fulfil.io"),
        ({"base_url": "https://workspace.fulfil.io///"}, "https://workspace.fulfil.io"),
        ({"base_url": "https://workspace.fulfil.io/api/v2"}, "https://workspace.fulfil.io"),
        ({"base_url": "https://workspace.fulfil.io/api/v2/"}, "https://workspace.fulfil.io"),
        ({"base_url": "https://workspace.fulfil.io/api/v2///"}, "https://workspace.fulfil.io"),
    ],
)
@pytest.mark.parametrize(
    ("sink_class", "endpoint", "path"),
    [
        (BankAccountsSink, None, "/model/bank"),
        (BankAccountsSink, "/model/bank/42", "/model/bank/42"),
        (BankAccountsSink, "/model/currency", "/model/currency"),
        (BankStatementTransactionsSink, None, "/model/bank_statement_transaction"),
    ],
)
def test_request_urls_include_api_version_once(config, workspace, sink_class, endpoint, path):
    sink = make_sink(sink_class, {})
    sink._config = config  # noqa: SLF001 - SDK config property is read-only.

    assert sink.url(endpoint) == f"{workspace}/api/v2{path}"


@pytest.mark.parametrize("id_source", ["bookmark", "injected"])
def test_bank_account_reuses_the_record_saved_for_its_wallet(id_source):
    state = {
        "bookmarks": {"bank_accounts": [{"success": True, "externalId": "wallet-usd", "id": "42"}]}
    }
    sink = make_sink(BankAccountsSink, state if id_source == "bookmark" else {})
    sent = {}
    sink.request_api = lambda method, endpoint, request_data: (
        sent.update(method=method, endpoint=endpoint, payload=request_data)
        or SimpleNamespace(json=lambda: {"id": "42"})
    )

    record_id, success, updates = sink.upsert_record(
        {
            "externalId": "wallet-usd",
            "wallet_external_id": "wallet-usd",
            "name": "Airwallex USD",
            **({"id": "42"} if id_source == "injected" else {}),
        },
        {},
    )

    assert (record_id, success, updates) == ("42", True, {"existing": True})
    assert sent == {}


def test_bank_account_removes_hotglue_metadata_and_resolves_currency():
    sink = make_sink(BankAccountsSink, {"bookmarks": {}})
    sink.currency_ids = {}
    sink.request_api = lambda *args, **kwargs: SimpleNamespace(json=lambda: [{"id": 99}])

    payload = sink.preprocess_record(
        {
            "externalId": "wallet-usd",
            "currency": "USD",
            "metadata": {"source": "airwallex"},
        },
        {},
    )

    assert payload == {"currency": 99, "type": "bank"}


def test_bank_account_creates_a_single_record_list():
    sink = make_sink(BankAccountsSink, {"bookmarks": {}})
    sent = {}
    sink.request_api = lambda method, endpoint, request_data=None, **kwargs: (
        sent.update(method=method, endpoint=endpoint, payload=request_data)
        or SimpleNamespace(json=lambda: [] if method == "GET" else [{"id": "42"}])
    )

    record_id, success, updates = sink.upsert_record(
        {
            "externalId": "wallet-usd",
            "wallet_external_id": "wallet-usd",
            "company": 7,
            "account": 617,
            "currency": 143,
        },
        {},
    )

    assert (record_id, success, updates) == ("42", True, {})
    assert sent == {
        "method": "POST",
        "endpoint": "/model/bank",
        "payload": [{"company": 7, "account": 617, "currency": 143}],
    }


def test_transaction_resolves_its_bank_from_the_wallet_bookmark():
    state = {
        "bookmarks": {"bank_accounts": [{"success": True, "externalId": "wallet-usd", "id": "42"}]}
    }
    sink = make_sink(BankStatementTransactionsSink, state)

    payload = sink.preprocess_record(
        {
            "externalId": "txn-1",
            "bank_external_id": "wallet-usd",
            "amount": 12.5,
            "fees": 0,
            "metadata": {"source": "airwallex"},
        },
        {},
    )

    assert payload == {
        "externalId": "txn-1",
        "amount": "12.50",
        "fees": "0.00",
        "bank": "42",
    }


def test_transaction_uses_bank_created_before_a_state_checkpoint():
    BankAccountsSink.created_bank_ids.clear()
    bank_sink = make_sink(BankAccountsSink, {"bookmarks": {}})
    bank_sink.request_api = lambda *args, **kwargs: SimpleNamespace(json=lambda: [{"id": "42"}])
    bank_sink.upsert_record(
        {
            "externalId": "wallet-usd",
            "wallet_external_id": "wallet-usd",
            "company": 7,
            "account": 617,
            "currency": 143,
        },
        {},
    )
    transaction_sink = make_sink(BankStatementTransactionsSink, {"bookmarks": {}})

    payload = transaction_sink.preprocess_record(
        {"bank_external_id": "wallet-usd", "amount": "12.50"}, {}
    )

    assert payload == {"amount": "12.50", "fees": "0.00", "bank": "42"}


def test_transaction_creates_a_single_record_list():
    sink = make_sink(BankStatementTransactionsSink, {"bookmarks": {}})
    sent = {}
    sink.request_api = lambda method, endpoint, request_data: (
        sent.update(method=method, endpoint=endpoint, payload=request_data)
        or SimpleNamespace(json=lambda: [{"id": "99"}])
    )

    record_id, success, updates = sink.upsert_record({"externalId": "txn-1"}, {})

    assert (record_id, success, updates) == ("99", True, {})
    assert sent == {
        "method": "POST",
        "endpoint": "/model/bank_statement_transaction",
        "payload": [{}],
    }


@pytest.fixture
def fake_fulfil_api(monkeypatch):
    api = SimpleNamespace(banks=[], writes=[])

    def request(
        _sink, method, endpoint=None, request_data=None, **kwargs: object
    ) -> SimpleNamespace:
        if method == "GET":
            # A same-GL bank in a different company or currency is not a match.
            assert endpoint == "/model/bank"
            assert json.loads(kwargs["params"]["filter"]) == [
                ["company", "=", 7],
                ["account", "=", 617],
                ["currency", "=", 143],
            ]
            return SimpleNamespace(json=lambda: api.banks)
        api.writes.append((method, endpoint, request_data))
        if method == "PUT":
            assert "id" not in request_data
            return SimpleNamespace(json=lambda: {"id": 42})
        assert "id" not in request_data[0]
        assert "externalId" not in request_data[0]
        if endpoint == "/model/bank_statement_transaction":
            assert request_data[0]["bank"] == "42"
            assert request_data[0]["amount"] == "-98.76"
            return SimpleNamespace(json=lambda: [{"id": 99}])
        assert endpoint == "/model/bank"
        return SimpleNamespace(json=lambda: [{"id": 42}])

    monkeypatch.setattr(FulfilSink, "request_api", request)
    return api


@pytest.mark.parametrize(
    "scenario",
    [
        "new",
        "preexisting",
        "ambiguous",
        "snapshot",
        "snapshot-parent",
        "changed",
        "failed",
        "unrelated",
    ],
)
def test_singer_bank_reuse_and_transaction_idempotency(
    tmp_path,
    monkeypatch,
    fake_fulfil_api,
    scenario,
):
    """Resolve real SDK snapshots and expose the correct IDs in emitted bookmarks."""
    monkeypatch.setattr(sdk_target, "SNAPSHOT_DIR", str(tmp_path))
    monkeypatch.setattr(sdk_target, "flow_id", "bank-feed")
    FulfilSink.created_bank_ids.clear()
    if scenario in {"snapshot", "snapshot-parent"}:
        (tmp_path / "bank_accounts_bank-feed.snapshot.csv").write_text(
            "InputId,RemoteId\nwallet-usd,42\n"
        )
    if scenario == "snapshot":
        (tmp_path / "bank_statement_transactions_bank-feed.snapshot.csv").write_text(
            "InputId,RemoteId\ntxn-1,99\n"
        )
    bank = {
        "externalId": "wallet-usd",
        "wallet_external_id": "wallet-usd",
        "company": "7",
        "account": "617",
        "currency": "143",
        "name": "Airwallex USD",
    }
    transaction = {
        "externalId": "txn-1",
        "transaction_id": "provider-txn-987",
        "bank_external_id": "wallet-usd",
        "amount": -98.76,
        "sequence": 1,
    }
    messages = []
    records = [("bank_accounts", bank), ("bank_statement_transactions", transaction)]
    if scenario in {"snapshot-parent", "changed", "failed", "unrelated"}:
        records = records[1:]
    for stream, record in records:
        messages.extend(
            [
                {
                    "type": "SCHEMA",
                    "stream": stream,
                    "schema": {"type": "object", "properties": {key: {} for key in record}},
                    "key_properties": ["externalId"],
                },
                {"type": "RECORD", "stream": stream, "record": record},
            ]
        )

    fake_fulfil_api.banks = {
        "preexisting": [{"id": 42}],
        "ambiguous": [{"id": 42}, {"id": 43}],
    }.get(scenario, [])
    writes = fake_fulfil_api.writes
    target = TargetFulfil(config={"access_key": "test-only"})
    target.incremental_target_state_path = str(tmp_path / "previous-state.json")
    if scenario in {"changed", "failed", "unrelated"}:
        (tmp_path / "previous-state.json").write_text(
            json.dumps(
                {
                    "bookmarks": {
                        "bank_accounts": [{"externalId": "wallet-usd", "id": 42, "success": True}],
                        "bank_statement_transactions": [
                            {
                                "externalId": "provider-txn-987"
                                if scenario == "unrelated"
                                else "txn-1",
                                "id": 88,
                                "success": scenario != "failed",
                                "hash": "different-content",
                            },
                        ],
                    },
                    "summary": {},
                }
            )
        )
    target.listen(io.StringIO("\n".join(json.dumps(row) for row in messages) + "\n"))
    state = target._latest_state  # noqa: SLF001 - actual SDK export state.
    transaction_state = state["bookmarks"]["bank_statement_transactions"][-1]
    assert transaction_state["externalId"] == "txn-1"
    assert transaction_state["success"] is (scenario != "ambiguous")
    if scenario == "ambiguous":
        assert not writes
        assert "Multiple Fulfil banks" in state["bookmarks"]["bank_accounts"][-1]["error"]
    else:
        assert str(transaction_state["id"]) == ("88" if scenario == "changed" else "99")
    if scenario in {"new", "preexisting", "snapshot"}:
        assert str(state["bookmarks"]["bank_accounts"][-1]["id"]) == "42"
        assert state["summary"]["bank_accounts"]["existing"] == (
            scenario in {"preexisting", "snapshot"}
        )
        assert state["summary"]["bank_accounts"]["updated"] == 0
    assert not any(endpoint.startswith("/model/bank/") for _, endpoint, _ in writes)
    if scenario in {"snapshot", "changed"}:
        assert not any(endpoint == "/model/bank_statement_transaction" for _, endpoint, _ in writes)
    elif scenario != "ambiguous":
        assert (
            sum(endpoint == "/model/bank_statement_transaction" for _, endpoint, _ in writes) == 1
        )
    assert sum(
        method == "POST" and endpoint == "/model/bank" for method, endpoint, _ in writes
    ) == (scenario == "new")
