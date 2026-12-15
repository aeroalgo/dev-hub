---
name: prod-release-pipeline
description: >-
  Prod release schemes: (A) compose+Vault+release_wrapper via JUMP/PROD SSH
  vars; (B) Site dispatcher CD via runner-pinned ssh_config + SITE_* gates;
  hybrid specs from A+B parts. Trigger: DEVOPS PROD PIPELINE, Site CD,
  release scheme / hybrid, or green prod Actions deploy for these patterns.
---

# Prod release pipeline (schemes A / B)

**Язык:** русский.  
**Fail-closed:** чини причину, не маскируй.

## Каталог схем (сначала при сомнении / hybrid)

[`reference-release-schemes.md`](reference-release-schemes.md) — **A** wrapper+manifest
vs **B** dispatcher+ssh_config, различия и шаблон гибридной спеки.

## HARD READ по выбранной схеме

**Scheme A** (AI Layer–style / JUMP / PROD_REMOTE / production env) — целиком:

1. [`reference-full-playbook.md`](reference-full-playbook.md)
2. [`reference-command-cookbook.md`](reference-command-cookbook.md)

**Scheme B** (Site CD / SITE_* / site-release / dispatcher) — целиком:

1. [`reference-release-schemes.md`](reference-release-schemes.md)
2. [`reference-site-dispatcher-cd.md`](reference-site-dispatcher-cd.md)

**Hybrid** — schemes catalog + только reference тех `parts`, что в спеке.

**On-trigger (свой loopback registry + CI VM):**  
[`reference-selfhosted-registry-ci.md`](reference-selfhosted-registry-ci.md) — когда build/push не в GHCR/внешний registry, а на `<ci-host>` loopback + self-hosted runner в VM, prod pull через reverse-SSH.

Без обязательных reference выбранной схемы skill не считается загруженным;
(selfhosted) — по триггеру задачи.

**Не путать с** `DEVOPS DEPLOY` (dev-hub `devops-deploy`) — другой контракт.  
**Не подставлять** env/identity схемы A в B и наоборот без явной hybrid-спеки.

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
| `<env-name>` | GitHub Environment для deploy secrets/vars (схема A) |
| `<env-pack>` / `<env-release>` | Environments pack vs CD (схема B) |
| `<etc>` | root policy/ssh dir на runner или prod (схема B) |
| `<ssh-alias>` | fixed Host alias в runner `ssh_config` (схема B) |

Конкретные FQDN/IP/имена хостов **не** хранить в skill — брать из env/SSH config оператора.
Схему A vs B см. [`reference-release-schemes.md`](reference-release-schemes.md).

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
- Scheme B: по `HOLD: ssh failed` **сразу** ротировать ключ — сначала jump/target Accepted + unit `--bounded status` (часто native/policy drift; stderr глушится)
- Scheme B: `gh run rerun --failed` для Site release (stale SITE_* → `job identity or status`)
- Scheme B: считать `curl https://<policy.url>` proof деплоя на CD-host (DNS может быть на другой машине; proof = localhost:3100 + image tag + generation)
- Scheme B: оставлять native `PACKAGE`/`REF` на GHCR/`dev` при Forgejo/`main` policy
- Scheme B: ослаблять `presentation_path` / control transition «чтобы прошёл» harness-diff — cutover или новая reviewed transition
- Scheme B: `observed()` disk sample на target в **stdout** (ломает JSON → CI `JSONDecodeError` при уже VERIFIED)

## Scheme B postmortem (обязательно при Site CD HOLD)

[`reference-site-dispatcher-cd.md`](reference-site-dispatcher-cd.md) **§8** — полный разбор:

| § | Тема |
|---|------|
| 8.1–8.2 | ложный `ssh failed` / native≠policy Forgejo |
| 8.3–8.4 | `path not eligible` / operator enroll |
| 8.5 | `rerun --failed` → `job identity or status` |
| 8.6 | `retained upload receipt: mode` / pending после VERIFIED |
| 8.7 | `JSONDecodeError` / observed stdout |
| 8.8 | policy.url ≠ CD-host proof |
| 8.9–8.11 | чеклист, ловушки, канон после зелёного git CD |

## Отчёт

Фаза · `compose ps` · readiness/vault gate · `gh run` status · blockers · follow-ups (live secrets, model pull, real backup evidence).

## Pack companions

`docker-compose`, `docker-management`.  
Workflow: `.cursor/rules/devops/workflow-prod-pipeline.mdc`.
