# Billing and Money

**Default:** Append-only ledger (double-entry) as SoT for balances. PSP/provider is external; internal ledger is reconcilable. Webhooks are untrusted until verified and idempotently applied.

## Building blocks
- Ledger entries immutable; balances derived
- Invoice/credit-note lifecycle explicit
- Entitlements/quotas enforced at a single choke point
- Provider webhook: verify signature → idempotency key → apply → ack
- Nightly (or continuous) reconciliation: provider vs ledger vs invoices

## Boundaries
- No float money
- No "update balance" without ledger entry
- Refunds/voids are new entries, not deletes
- Pricing changes do not mutate historical invoice lines silently

## Done when
Ledger model, idempotent webhook path, reconciliation job, and entitlement enforcement point are in ADR.
