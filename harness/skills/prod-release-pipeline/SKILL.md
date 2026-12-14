---
name: prod-release-pipeline
description: >-
  Autonomous first-boot and CI deploy of a private compose + Vault AppRole +
  release_wrapper production stack behind jump/reverse-SSH. Trigger: DEVOPS
  PROD PIPELINE, or when the user asks to green prod compose / Actions deploy
  for this release pattern (no product/host names required).
---

# Prod release pipeline (scheme)

**Язык:** русский.  
**Fail-closed:** чини причину, не маскируй.  
**HARD READ:** после этого файла прочитай целиком:

1. [`reference-full-playbook.md`](reference-full-playbook.md)
2. [`reference-command-cookbook.md`](reference-command-cookbook.md)

**On-trigger (свой loopback registry + CI VM):**  
[`reference-selfhosted-registry-ci.md`](reference-selfhosted-registry-ci.md) — когда build/push не в GHCR/внешний registry, а на `<ci-host>` loopback + self-hosted runner в VM, prod pull через reverse-SSH.

Без (1)+(2) skill не считается загруженным; (selfhosted) — по триггеру задачи.

**Не путать с** `DEVOPS DEPLOY` (dev-hub `devops-deploy`) — другой контракт.

## Цель

Довести до одного из исходов:

1. Critical containers **healthy** на prod-хосте **и**
2. `backup_readiness` → `PASS`/`READY` **и** `vault_preflight --probe` ok **и**
3. CI deploy job success  

либо явный blocker с логом и next command из playbook.

## Роли схемы (плейсхолдеры)

| Роль | Смысл |
|------|--------|
| `<jump>` | jump / reverse-SSH listener к prod |
| `<prod>` | Docker prod host |
| `<deploy-user>` | OS user на prod для compose + force-command |
| `<app-root>` | домашний корень приложения на prod, напр. `~$DEPLOY_USER/<app>` |
| `<registry>` | registry образов (свой / loopback / внешний) |
| `<ci-host>` / `<ci-vm>` | хост registry и опциональная CI VM (вариант self-hosted loopback) |
| `<repo>` | git owner/name |
| `<ci-branch>` | ветка pipeline с optional deploy |
| `<workflow>` | workflow file со stages test→build→manifest→deploy |
| `<env-name>` | GitHub Environment для deploy secrets/vars |

Конкретные FQDN/IP/имена хостов **не** хранить в skill — брать из env/SSH config оператора.

## Предпосылки доступа

| Доступ | Зачем |
|--------|--------|
| SSH на `<prod>` (часто через `<jump>` / reverse port) | host ops |
| sudo на `<prod>` (или root-сессия) | chown, recovery files, chmod secrets dir |
| `gh` на `<repo>` | workflow_dispatch deploy |
| Registry auth (classic PAT / свой registry token) | image pull/push |
| GitHub Environment `<env-name>` | JUMP_*/PROD_SSH_* vars+secrets |

## Hot loop

```
A SSH / keys / force-command
B registry login + pull digests
C host files: company dir, extraction config, chown app uid, secrets dir 755
D Vault: unseal, KV full keys, force-recreate vault-agent, render mode 440
E compose up --no-build → ps healthy
F readiness-input PASS + vault_preflight (VAULT_ADDR reachable from host)
G gh workflow run deploy=true → watch → fix remote gates if fail
```

## Критичные запреты

- Fine-grained GitHub PAT для GHCR → Login ok, blob **403** (нужен classic + packages scope, либо свой registry)
- Пустой company directory JSON → backend crash
- Нет extraction config на bind path → crash
- Data dirs `root:root` при app uid 1000 → Permission denied на writable mounts
- Неполный Vault KV → vault-agent template fail
- После появления KV без `--force-recreate vault-agent` → agent мёртв (`exit_on_retry_failure`)
- `VAULT_ADDR=http://vault:8200` с **хоста** → probe fail (Docker DNS)
- Secrets dir mode без traverse для deploy-user → `role_id_missing`
- Печать root-token / PAT / secret_id в чат
- Ослабление healthcheck / release_wrapper «чтобы прошло»
- Smoke `http://` на TLS edge → `internal_smoke_failed` (нужен `https` + no-check-certificate)

## Отчёт

Фаза · `compose ps` · readiness/vault gate · `gh run` status · blockers · follow-ups (live secrets, model pull, real backup evidence).

## Pack companions

`docker-compose`, `docker-management`.  
Workflow: `.cursor/rules/devops/workflow-prod-pipeline.mdc`.
