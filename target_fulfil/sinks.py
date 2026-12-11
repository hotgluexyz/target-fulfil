"""Fulfil sinks for Airwallex wallet accounts and transactions."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import ClassVar

from target_fulfil.client import FulfilRecordSink


class BankAccountsSink(FulfilRecordSink):
    """Create a Fulfil bank account for each mapped Airwallex wallet."""

    name = "bank_accounts"
    endpoint = "/model/bank"

    def preprocess_record(self, record: dict, context: dict) -> dict:
        record = dict(record)
        record.pop("externalId", None)
        record.pop("external_id", None)
        record.pop("metadata", None)
        record.setdefault("type", "bank")
        record["currency"] = self.resolve_currency(record["currency"])
        return record

    def upsert_record(self, record: dict, context: dict):
        record = dict(record)
        record.pop("externalId", None)
        record.pop("external_id", None)
        external_id = record.pop("wallet_external_id")
        existing_id = record.pop("id", None) or self.state_id_for_external_id(
            self.name, external_id
        )
        if not existing_id:
            response = self.request_api(
                "GET",
                self.endpoint,
                params={
                    # Fulfil searches relation names for strings; widget IDs must be numeric.
                    "filter": json.dumps(
                        [
                            [field, "=", int(record[field])]
                            for field in ("company", "account", "currency")
                        ]
                    ),
                    "fields": "id",
                    # Two matches are enough to reject an ambiguous mapping.
                    "per_page": 2,
                    "page": 1,
                },
            )
            matches = response.json()
            if len(matches) > 1:
                raise ValueError(
                    f"Multiple Fulfil banks match wallet '{external_id}' by company, GL account, "
                    "and currency. Resolve the duplicate banks before importing."
                )
            if matches:
                record_id = matches[0]["id"]
                self.created_bank_ids[external_id] = str(record_id)
                return record_id, True, {"existing": True}
        if existing_id:
            response = self.request_api(
                "PUT", f"{self.endpoint}/{existing_id}", request_data=record
            )
            record_id = response.json().get("id", existing_id)
            updates = {"is_updated": True}
        else:
            response = self.request_api("POST", self.endpoint, request_data=[record])
            record_id = response.json()[0]["id"]
            updates = {}

        self.created_bank_ids[external_id] = str(record_id)
        return record_id, True, updates


class BankStatementTransactionsSink(FulfilRecordSink):
    """Create each settled Airwallex transaction in its Fulfil bank feed."""

    name = "bank_statement_transactions"
    endpoint = "/model/bank_statement_transaction"
    # Retain the SDK bookmark key through preprocessing, but strip it from API payloads.
    allows_externalid: ClassVar[list[str]] = [name]

    def preprocess_record(self, record: dict, context: dict) -> dict:
        record = dict(record)
        record.pop("external_id", None)
        record.pop("metadata", None)
        if record.get("id") or self.state_id_for_external_id(
            self.name, record.get("externalId") or record.get("externalid")
        ):
            return record
        bank_external_id = record.pop("bank_external_id")
        bank_id = self.state_id_for_external_id(
            "bank_accounts", bank_external_id
        ) or self.created_bank_ids.get(bank_external_id)
        if not bank_id:
            bank_id = self._target.get_record_id(
                "bank_accounts", {"externalId": bank_external_id}
            ).get("id")
        if not bank_id:
            raise ValueError(
                f"Airwallex wallet '{bank_external_id}' has not been created in Fulfil. "
                "Emit bank_accounts before bank_statement_transactions."
            )
        record["bank"] = str(bank_id)
        record["amount"] = f"{Decimal(str(record['amount'])):.2f}"
        record["fees"] = f"{Decimal(str(record.get('fees', 0))):.2f}"
        return record

    def upsert_record(self, record: dict, context: dict):
        record = dict(record)
        existing_id = record.pop("id", None) or self.state_id_for_external_id(
            self.name, record.get("externalId") or record.get("externalid")
        )
        if existing_id:
            return str(existing_id), True, {"existing": True}
        record.pop("externalId", None)
        record.pop("externalid", None)
        record.pop("external_id", None)
        response = self.request_api("POST", self.endpoint, request_data=[record])
        return response.json()[0]["id"], True, {}
