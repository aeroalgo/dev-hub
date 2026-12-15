# Decompose templates

**Shard (BACK / FRONT / APP / INTEG):** [epic-step.yaml](epic-step.yaml) — **единственный** канон: `schema: epic-decompose/v1`, `role: back|front|app|integration`, `as_built`/`delta` = list.

**FORBIDDEN:** invented schemas (`epic-decompose-shard/*`, `epic-decompose-step/*`, …), `as_built: {as_is, delta}` dict. DECOMPOSE promotion is validated by the `verify-decompose` boundary (fail-closed).

| Артефакт | Путь (layout v2) |
|----------|------|
| Machine hub | `plan/<plan_id>/yaml/decompose-index.yaml` — единственный канон status |
| Shard | `plan/<plan_id>/yaml/steps/sNN\|eNN-<slug>.yaml` |
| Purge shard (brownfield) | [legacy-purge-step.yaml](legacy-purge-step.yaml) — `sunset_inventory` + `grep_control` + cp-inventory-a/b/c/i |

**`<plan_id>` HARD:** = stem plan-файла без `plan-`, **включая descriptive slug** (`T-HUB-033-harness-execution-discipline`, не `T-HUB-033`). Queue short `id:` ≠ имя папки. Канон: `shared/epic-scoped-paths.mdc` §Folder naming. Parallel: `implement/<plan_id>/`.

**FORBIDDEN:** flat decompose directories · `yaml/index.md` · `yaml/index.yaml` · любые markdown-индексы.

**Status:** DECOMPOSE status is advanced only by an accepted `verify-decompose` PASS boundary.
**IMPLEMENT load_now:** work shard + `yaml/decompose-index.yaml`.

**Delta layer (все роли):** `as_built` · `delta` · `deletes` · `out_of_scope` — что уже есть / что меняем / что **удаляем** / что не трогать.

**Replacement cleanup:** brownfield replace → index `## Replacement cleanup` (Kind A|B|C|I + Fallback?) + ladder add→wire→enforce→purge + `deletes:` + финальный `*-legacy-fallback-purge` с **полным inventory scan** (`legacy-purge-step.yaml`: `sunset_inventory`, `grep_control`, cp-inventory-a/b/c/**i**). QA: `sunset_inventory_scan` + `sot_enforce_scan`. Канон: `shared/workflow-legacy-fallback-cleanup.mdc` §2 · `shared/workflow-behavior-first.mdc` §3.
**Checkpoints:** 2–4 атомарных cp; у каждого `criterion` + `verify` (не один mega-cp = весь goal).  
**Test scope (HARD):** каждый `verify` — targeted по `files`/`delta` текущего шага; full suite не помещать в decompose-shard и запускать только в QA после IMPLEMENT.
**Granularity:** один IMPLEMENT = один prod-модуль или один test-file; атомарность внутри — checkpoints, не лишние sNN.  
**Maximal detail:** coverage и replacement cleanup хранятся в YAML-шардах DECOMPOSE; IMPLEMENT читает только текущий shard и YAML-индекс.

**needs_creative (BACK/FRONT):** `no` | `yes (CR-…)` | `yes (CR-…) — **closed**` · index колонка `yes (CR-…) ✅` после close.
