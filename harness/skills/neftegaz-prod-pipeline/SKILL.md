---
name: neftegaz-prod-pipeline
description: >-
  Autonomous first-boot and GHA deploy of neftegaz-ai-layer production on
  nftgzserver1 (ProxyJump reverse-SSH 22205, GHCR classic PAT, Vault AppRole,
  release_wrapper readiness). Trigger: DEVOPS NEFTEGAZ PROD / DEVOPS AI-LAYER
  PROD, or user asks to green prod compose / GitHub Actions deploy on that host.
---

# NEFTEGAZ prod pipeline (nftgzserver1)

**Язык:** русский.  
**Fail-closed:** чини причину, не маскируй.  
**HARD READ:** после этого файла **обязательно** прочитай целиком:

1. [`reference-full-playbook.md`](reference-full-playbook.md) — полный канон из боевого first-boot (SSH, GHCR, Vault, compose, readiness, GHA, все ошибки)
2. [`reference-command-cookbook.md`](reference-command-cookbook.md) — copy-paste команды по фазам

Без этих двух файлов **нельзя** считать skill загруженным.

**Не путать с** `DEVOPS DEPLOY` (`dev-hub/bin/devops-deploy`) — другой контракт.

## Цель

Довести до одного из исходов:

1. Все critical containers **healthy** на nftgzserver1 **и**
2. `backup_readiness` → `PASS`/`READY` **и** `vault_preflight --probe` ok **и**
3. GHA `ci-dev-aero` deploy job success  

либо явный blocker с логом и next command из playbook.

## Предпосылки доступа (агент должен иметь)

| Доступ | Зачем |
|--------|--------|
| SSH `nftgzserver1-neftegaz-ru` (ProxyJump) | host ops |
| sudo на nftgz (или уже root-сессия) | chown, recovery files, chmod secrets dir |
| `gh` на репо `neftegaz-87/neftegaz-ai-layer` | workflow_dispatch deploy |
| Classic PAT `ghp_` с `repo`+`read:packages` | GHCR pull (fine-grained **нельзя**) |
| GitHub Environment `production` vars/secrets | GHA SSH jump |

## Hot loop (кратко — детали в playbook)

```
A SSH/keys/force-command
B GHCR classic login + pull digests
C host files: companies.json, extraction.json, chown 1000, secrets dir 755
D Vault: unseal, KV full keys, force-recreate vault-agent, backend.env mode 440
E compose up --no-build → ps healthy
F readiness-input PASS + vault_preflight (VAULT_ADDR=container IP)
G gh workflow run deploy=true → watch → fix remote gates if fail
```

Повторяй observe → fix root cause → re-verify. Не крути GHA пока F не зелёный.

## Критичные запреты (из боя)

- Fine-grained `github_pat_` для GHCR → Login ok, blob **403**
- `{"companies":[]}` → backend crash
- Нет `config/extraction.json` → crash
- Data dirs `root:root` при `REVIEW_UID=1000` → Permission denied `.source-previews`
- Неполный KV (без MINTRUD_*) → vault-agent template fail
- После появления KV без `--force-recreate vault-agent` → agent мёртв (`exit_on_retry_failure`)
- `VAULT_ADDR=http://vault:8200` с **хоста** → probe fail
- Dir `/srv/neftegaz-secrets/vault` mode `750` → `role_id_missing` для uid 1000
- Печать root-token / PAT / secret_id в чат
- Ослабление healthcheck / release_wrapper «чтобы прошло»

## Отчёт пользователю

Фаза · `compose ps` summary · readiness/vault gate · `gh run` URL/status · blockers · что осталось (живые Bitrix, ollama model, real restic evidence).  
В конце — модель ИИ.

## Pack companions

Также Read: `docker-compose`, `docker-management`.  
Workflow: `.cursor/rules/devops/workflow-neftegaz-prod.mdc`.
