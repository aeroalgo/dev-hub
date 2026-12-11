# Context sync — <epic_id>

**Дата:** YYYY-MM-DD  
**Роль:** BACK | FRONT | APP | INTEG
**Worker:** `agent_type=context-sync` (после QA PASS; `maxTurns: 10`)
**Epic:** <epic_id>  
**QA evidence:** `memory-bank/{role}/qa/<epic_id>/qa-YYYYMMDD-<slug>.yaml`  
**Force:** no | yes (reason)

## Parent pack (required)

| Field | Value |
|-------|-------|
| DELTA | ≤8 bullets |
| EVIDENCE | QA path; optional wire/smoke paths (header-only) |
| ALLOW WRITE | root canon subset only (no context-sync/) |

## Evidence used (lean)

| Source | Path / jump | Notes |
|--------|-------------|-------|
| QA | … | verdict / retro / coverage ids / lanes |
| Wire/smoke | … | header only — not full JSON |
| Technology axiom | plan §… | jump only |
| Context consumed | plan §… | jump only |
| Root before | tech / productContext / patterns | targeted under DELTA |

## QA retro

| Вопрос | Ответ |
|--------|-------|
| Какой дефект пропустили предыдущие gates? | … |
| Какой gate/check оказался лишним? | … |
| Какой тест флапает или был хрупким? | … |
| Что изменить в следующем цикле? | … |

## Changes

| File | Action | Summary |
|------|--------|---------|
| `techContext.md` | updated \| no-op | one delta block |
| `productContext.md` | updated \| no-op | wedge / now only |
| `systemPatterns.md` | updated \| no-op | … |
| `domain/SP-*.md` | created \| n/a | … |
| `projectbrief.md` | updated \| no-op | … |

## Forbidden check

- [ ] Не трогали `product/vision|phases|roadmap`
- [ ] Не трогали plan/decompose/implement/code
- [ ] Не читали full live-smoke/wire JSON
- [ ] Не re-verify AC/lanes/tests
- [ ] Не дописывали QA PASS/AC/lanes/evidence/pytest/journey в `techContext.md` / `productContext.md`
- [ ] Нет durable DELTA → root canon = `no-op` (evidence только в qa)
- [ ] Не создавали `context-sync/` и `sync-*.md`

## Return

- sync result `outcome=done` → `payload={}`; loop атомарно закрывает QA
- `status: fail` → parent остаётся в QA (нет DELTA / allowlist breach)
