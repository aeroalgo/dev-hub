---
name: verify-bugfix
description: "Judge that the BUGFIX queue is resolved by the reported implementation and evidence."
---

## Judge

1. Read the queue, report, permitted original QA evidence, and needed changed paths.
2. Match every closed item to its cause, fix, targeted verification, and regression
   protection. Do not turn style or requirements outside queue/report into blockers.
3. For live/browser/HTTP/wire claims, assess typed runtime evidence rather than prose.
   Run only declared targeted verification when needed; do not scan the whole repository
   or run frontend suites.
