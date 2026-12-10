# Инвентаризация замены surface-verdicts

## Сделано

| Зона | Файлы | Что заменено |
|---|---|---|
| Canon | `harness/instructions/surface-verdicts.md` | таблица поверхностей |
| Agents | `harness/agents/*.md` (symlink `.claude/agents`) | блок Surface vocabulary + GATE/YAML/STEP/REPAIR/SYNC/FIX |
| Spawn | `harness/instructions/spawn-hard.md` | словарь + GATE_VERDICT в контракте |
| Kernel prompts | `loop/kernel/cli.py`, `lifecycle.py`, `engine.py` | YAML_VERDICT / GATE_VERDICT / SYNC_STATUS в parent/child protocol |
| Schema desc | `loop/kernel/schema_registry.py` | описания контрактов |
| Templates | `harness/cursor/templates/qa/*`, review, context-sync, finish-doc-router, refactor/security README | YAML_VERDICT / SYNC_STATUS / GATE_VERDICT |
| README | `loop/README.md` | GATE vs YAML vs SYNC |
| Tests | `loop/tests/test_kernel.py` | asserts под новые строки |

## Не трогали (намеренно)

| Что | Почему |
|---|---|
| Overlay frontmatter `verdict: pass-fail` / `pass-blocked-fail` / `none` | машинный meta агента, не prose |
| Wire JSON keys `verdict` / `status` | schema/v1 совместимость |
| Значения в JSON примерах `"PASS"` / `"done"` | канон wire |
| `.codex/agents/*.policy.json` overlay.verdict | policy enum |
| Product memory-bank qa-*.yaml | артефакты эпиков, не harness |

## Правило после замены

Prose всегда: `GATE_VERDICT=…` / `YAML_VERDICT=…` / `SYNC_STATUS=…` / …
Wire field остаётся `verdict` или `status`.
