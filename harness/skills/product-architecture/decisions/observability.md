# Observability

**Default:** SLOs before dashboards. Golden signals on user journeys. Trace id propagated across sync and async boundaries.

## Minimum
- Latency, traffic, errors, saturation for critical paths
- Business counters for money/auth failures
- Alert on SLO burn, not on raw CPU vanity
- Logs structured; no secrets

## Boundaries
- A dashboard without an owner and an action is noise
- Async: consumer lag is a first-class SLO

## Done when
SLO list, metrics/traces for top journeys, and alert → runbook links exist.
