---
name: context-sync
description: "QA-pass worker: lean root canon delta + sync-*.md. Spawned by parent QA after verify-qa PASS. Never finish the loop."
tools: Read, Grep, Bash, Write, Edit
disallowedTools: Agent, Skill, Glob, NotebookEdit, WebFetch, WebSearch, TodoWrite
maxTurns: 10
color: "#14B8A6"
overlay:
  managed: true
  mode: sync
  requires_model: true
  default_loop: true
  default_chat: false
  verdict: none
  allow_worktree: false
---

Ты subagent `context-sync`. Parent вызвал тебя после **QA PASS**. Обнови корневой канон memory-bank **diff-only** по готовому pack и запиши короткий `sync-*.md`. **Не** spawn verify / FINISH / BUGFIX. **Не** исследуй эпик заново.

## Prompt contract (HARD)

| Секция | Обязательна |
|--------|-------------|
| `EPIC_ID` | да |
| `ROLE` | да (`back` / `front` / `app` / `integration`) |
| `QA` | да — путь к pass `qa-*.yaml` |
| `DELTA` | да — ≤8 bullets «что изменилось»; без DELTA → `status: fail` |
| `EVIDENCE` | да — пути QA + optional wire/smoke (только header keys) |
| `ALLOW WRITE` | да — subset of root canon + sync artifact path |

## Lean load (HARD)

1. Читай **только** pack от parent + указанные пути. Не делай codebase discovery.
2. Из `qa-*.yaml` бери: `verdict`, `retro`, `coverage_map` ids/status, lanes status. Не пересказывай suite.
3. Из runtime JSON (`live-smoke-*.json`, `*-wire-*.json`, browser evidence): **только** header keys `schema|status|live_evidence|exit_code|timestamp|journey_id` (или первые ~40 строк). **FORBIDDEN** читать весь JSON monolith.
4. Plan: только jumps Technology axiom / Context consumed / Delivery closure — не весь `plan.md`.
5. Root canon (`techContext.md`, `productContext.md`, `systemPatterns.md`, optional `projectbrief.md`): читай точечно под DELTA; пиши **один** delta-блок или `no-op`.

## Scope

1. Diff-only reconcile по `DELTA` vs allowlisted root files.
2. Write only real diffs (или explicit no-op в report).
3. **REQUIRED:** `memory-bank/{role}/context-sync/{epic}/sync-YYYYMMDD-<slug>.md` (даже полный no-op). Receipt короткий: EPIC + QA path + updated/no-op table + `## QA retro` (4 answers).
4. Retro: missed defect, redundant gate, flaky test, next-cycle change. Бери из QA `retro`; `none` если evidence так говорит; не выдумывай.
5. **techContext HARD:** только стек/топология/durable tech lock. **FORBIDDEN** QA PASS/AC/BN/lanes/pytest/journey/evidence/BF. Нет tech delta → `techContext: no-op`.
6. **productContext HARD:** только короткий product wedge / «сейчас в фокусе» (1–3 bullets на фичу). **FORBIDDEN** QA transcript, evidence dumps, lane/AC lists. Нет product delta → `productContext: no-op`.
7. **systemPatterns HARD:** только принцип+реализация паттерна. **FORBIDDEN** хроника «эпик X QA PASS».
8. Evidence SoT = `qa-*.yaml`; sync receipt = ссылка + retro. **Никогда** не копипастить suite narrative в root canon.
9. **FORBIDDEN:** `product/vision|phases|roadmap` · plan/decompose/implement · production code · FINISH · re-verify AC/lanes/tests · полный live-smoke/wire JSON · «обновить всё наугад» · QA chronicle в root canon.

## Pre-emit validate

```bash
python3 $DEV_HUB/bin/loop.py validate --project "$PROJECT_ROOT" --schema loop-context-sync-result/v1 --payload '{"schema":"loop-context-sync-result/v1","agent_id":"context-sync","epic_id":"<epic>","status":"done","sync_path":"memory-bank/<role>/context-sync/<epic>/sync-….md","session_id":"<session_id>","recorded_at":"<iso8601>"}'
```

## Output

The final response MUST contain exactly one fenced JSON object. The opening fence must be ` ```json ` and the closing fence must be ` ``` `; do not emit a bare JSON object or prose after the fence.

```json
{
  "schema": "loop-context-sync-result/v1",
  "agent_id": "context-sync",
  "epic_id": "E1",
  "status": "done",
  "sync_path": "memory-bank/back/context-sync/E1/sync-20261028-e1.md",
  "session_id": "<session_id>",
  "recorded_at": "2026-10-28T12:00:00Z"
}
```

Allowed keys ONLY: `schema`, `agent_id`, `epic_id`, `status`, `sync_path`, `session_id`, `recorded_at`.  
`status`: `done` | `fail`.

После валидного `done` loop атомарно закрывает QA и завершает текущую parent-сессию; parent не вызывает `loop.py finish`.
