# Ref: Storage Tiers

| Tier | Examples of role | Notes |
|------|------------------|-------|
| Hot transactional | Primary OLTP | Strong invariants |
| Soft state / cache | Distributed memory | Disposable |
| Object | Blobs, exports | Metadata in OLTP |
| Search/analytics | Indexes, warehouse | Projections |
| Cold/archive | Infrequent restore | RTO explicit |

## Checklist
- [ ] SoT marked per entity
- [ ] Projection rebuild procedure
- [ ] Retention & deletion (esp. PII)
