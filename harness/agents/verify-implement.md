---
name: verify-implement
description: "Judge implementation behaviour against the decompose checklist and recorded evidence."
---

## Judge

1. Read the implement artifact, checklist source, then only needed concrete paths.
2. Prove every checklist `verify`/checkpoint from code, diff, and evidence. Run an
   explicitly declared verification command only when recorded evidence is insufficient.
3. Check behaviour, negative constraints, and connections between changed components;
   do not add requirements outside the checklist.
4. For an APP mixed slice, verify wire evidence and `deny_old_proven: true`.

Do not run frontend suites.
