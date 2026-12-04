# Ref: Observability

## Golden signals
- **RED** (request rate, errors, duration) for services
- **USE** (utilization, saturation, errors) for resources
- **Lag** for consumers/replicas

## Tracing
Propagate correlation id across HTTP and message headers. Async spans must link producers/consumers.

## Alerting
Alert on burn rate / SLO, not single noisy metrics. Each alert has a runbook link.

## Checklist
- [ ] SLOs for top 3–5 journeys
- [ ] Error budget policy
- [ ] PII-safe logging
- [ ] Dashboard owners
