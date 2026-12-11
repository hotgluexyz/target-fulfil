# target-fulfil

Singer target for Fulfil bank feeds. It supports the two streams emitted by
the Airwallex ETL:

- `bank_accounts` reuses an existing Fulfil bank account for the mapped company,
  GL account, and currency, or creates one when no bank matches. Multiple matches
  fail explicitly instead of choosing a bank or creating another duplicate.
- `bank_statement_transactions` creates the wallet's settled transactions.

Transactions resolve their `bank` ID from successful bank bookmarks, banks
created/reused in the current run, or the SDK's bank snapshot. Returning an
existing bank ID records the wallet's `externalId` → Fulfil ID association in
target state for Hotglue's InputId/RemoteId snapshots. The source-stable
`externalId` is never sent to Fulfil.

Existing banks are reused without updates, whether identified by the SDK's
snapshot ID, a successful bookmark, or the company/GL/currency lookup. The target
preserves their names, numbers, and other bank fields even if the ETL sends
different values. Transactions with a snapshot ID or successful bookmark
are skipped, including when their content changes; failed prior records remain
retryable. This protection depends on retaining the target snapshots/state and
does not guarantee deduplication after lost transaction state, concurrent jobs,
or an ambiguous POST response. Existing duplicate banks and stale bank mappings
must be reconciled explicitly before a rerun; the target does not delete banks
or silently override saved IDs.

## Configuration

```json
{
  "access_key": "fulfil_pat_...",
  "base_url": "https://dev.fulfil.io"
}
```

`base_url` is the Fulfil workspace root URL, without `/api/v2`. It is optional
and defaults to `https://dev.fulfil.io`. The target appends `/api/v2`
automatically. Legacy URLs already ending in `/api/v2` are also accepted, and
trailing slashes are supported for either form. The token is sent in the
`X-API-KEY` header.

## Input contracts

`bank_accounts` must provide `externalId`, `wallet_external_id`, `name`,
`account`, `company`, `currency`, and `statement_import_start_date`.

`bank_statement_transactions` must provide `externalId`, `bank_external_id`,
`transaction_id`, `date`, `amount`, `sequence`, and optional `fees`, `description`, and
`reference`. Amounts follow Fulfil's convention: positive deposits and negative
withdrawals.

## Local verification

```bash
uv venv --python 3.10 .venv
uv pip install --python .venv/bin/python -e '.[dev]'
.venv/bin/pytest
```
