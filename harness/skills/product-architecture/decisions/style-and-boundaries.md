# Style and Boundaries

**Default:** Modular monolith with hard module boundaries. Microservices are an organizational tool, not a default code shape.

## Gate before services
1. ≥3 teams that must deploy independently?
2. Measured scale/availability pain with numbers?
3. Platform ready (CI, runtime, tracing, on-call)?

If any answer is no → modular monolith. If user insists → ADR that records the override.

## Boundaries
- One module owns its data. No cross-module SQL joins / shared tables as API.
- Sync in-process calls inside the monolith; network only at explicit ports.
- Distributed monolith (must deploy together **or** share DB) = fail.

## Done when
Style chosen, module/context map named, Conway fit stated, ADR written.
