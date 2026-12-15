# Ref: Billing Ledger

## SoT
Append-only journal of entries (debit/credit). Account balances are projections of the journal.

## Lifecycle examples
- Charge intent → authorize/capture → ledger post → invoice line
- Refund → compensating entries + credit note
- Subscription → entitlement grant tied to paid period

## Webhooks
1. Verify authenticity
2. Idempotency key / event id unique constraint
3. Apply ledger transition in transaction
4. Ack only after durable apply

## Reconciliation
Periodic compare: provider settlements ↔ ledger ↔ invoices/entitlements. Diffs are tickets, not ignored logs.

## Checklist
- [ ] Integer/minor currency units
- [ ] No destructive balance updates
- [ ] Idempotent provider ingestion
- [ ] Reconciliation owner + cadence
- [ ] Entitlement choke point named
