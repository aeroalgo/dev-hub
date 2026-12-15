# Prod release pipeline — full playbook (scheme)

Дистиллят боевого first-boot: jump/reverse-SSH, Docker на prod, Vault
init/unseal/AppRole/KV, private images, compose app stack, release_wrapper
gates, GitHub Actions Environment deploy. Имена хостов/бренды/IP **не**
фигурируют — только роли и пути-шаблоны.

---

## 0. Контракт

- Репозиторий: private `<repo>`
- Prod host: `<prod>` (не путать с `<jump>` — jump не app host)
- Ветка CI/deploy: `<ci-branch>`
- Workflow: `<workflow>`  
  Stages: tests → build (registry) → manifest → **deploy**  
  Deploy обычно: `workflow_dispatch` + `inputs.deploy=true` + ref `<ci-branch>`
- Compose project: из env (`COMPOSE_PROJECT_NAME`)
- Канон образов: digests в `BACKEND_IMAGE` / `FRONTEND_IMAGE` (или аналог) из env/manifest; на проде предпочтительно **pull**, не local build

### Ручной `compose up` ≠ зелёный CI deploy

`docker compose up` поднимает контейнеры.  
CI вызывает `deploy/release-wrapper.sh` → `scripts/infra/release_wrapper.py`, который **до** compose:

1. `backup_readiness.py --input $RELEASE_READINESS_INPUT` → `PASS` + `READY` + все checks PASS
2. `vault_preflight.sh --probe` → role_id/secret_id files + curl Vault health

Без (1)(2) remote deploy падает (`readiness_blocked` / `vault_preflight_failed`), даже если контейнеры уже Up.

---

## 1. Topology и SSH

### Роли

| Роль | Назначение |
|------|------------|
| Agent / локалка | `ssh` aliases, `gh` |
| `<jump>` | jump; часто reverse-SSH listener `127.0.0.1:<reverse-port>` → prod sshd |
| `<prod>` | Docker prod host |
| `<deploy-actor>` | машина/ключ для GHA SSH (может совпадать с jump path) |

### SSH

- Alias на `<prod>` через ProxyJump/`ProxyCommand` на `<jump>` или на `127.0.0.1:<reverse-port>`
- Deploy key: `IdentitiesOnly yes`, known_hosts для jump **и** prod (часто `HostKeyAlias`)

### Force-command GHA

Живой файл на prod (не только git copy), типично:

`<app-root>/bin/gha-deploy-shell.sh`

Разрешены только:

- `tee $MANIFEST`
- `$WRAPPER deploy $MANIFEST`
- `$WRAPPER rollback`
- `$WRAPPER status`

Иначе exit 77 `forbidden command`.

Обязательные export (дополнить при first-boot):

```bash
ROOT="${APP_ROOT:-$HOME/<app>}"
export RELEASE_STATE_DIR="${ROOT}/var/lib/<app>/release"
export RELEASE_MANIFEST_ROOT="${ROOT}/var/lib/<app>/release/incoming"
export RELEASE_READINESS_INPUT="${ROOT}/var/lib/<app>/backup/readiness-input.json"
export DOCKER_HOST="${DOCKER_HOST:-unix:///var/run/docker.sock}"
# Vault hostname `vault` резолвится только в Docker DNS:
VIP="$(docker inspect -f '{{range.NetworkSettings.Networks}}{{.IPAddress}}{{end}}' <project>-vault-1 2>/dev/null || true)"
export VAULT_ADDR="${VAULT_ADDR:-http://${VIP:-127.0.0.1}:8200}"
export VAULT_ROLE_ID_FILE="${VAULT_ROLE_ID_FILE:-/srv/<app>-secrets/vault/role_id}"
export VAULT_SECRET_ID_FILE="${VAULT_SECRET_ID_FILE:-/srv/<app>-secrets/vault/secret_id}"
```

### Типичные SSH failures

| Симптом | Причина | Фикс |
|---------|---------|------|
| Permission denied (publickey) | нет deploy key / wrong user | ключ + IdentitiesOnly |
| Connection refused reverse-port | tunnel down | поднять reverse с prod на jump |
| Empty PROD_SSH_* в GHA | Vars/Secrets не в Environment | заполнить Environment |
| Private key «пустой» | ключ в Variable | только **Secret** |
| Jump ok, prod deny | force-command / wrong key | authorized_keys + shell |
| BatchMode + sudo password | нет TTY | NOPASSWD / root session / interactive sudo |

### GitHub Environment (минимум)

**Variables:** `JUMP_SSH_HOST`, `JUMP_SSH_USER`, `PROD_SSH_HOST`, `PROD_SSH_PORT`, `PROD_SSH_USER`, `PROD_SSH_KNOWN_HOSTS`, `PROD_REMOTE_WRAPPER`, `PROD_REMOTE_MANIFEST`  

**Secrets:** `PROD_SSH_PRIVATE_KEY`

---

## 2. Paths (шаблоны)

| Path | Назначение |
|------|------------|
| `<app-root>/repo` | checkout / sync tree |
| `<app-root>/var/<app>-prod.env` | compose `--env-file` |
| `<app-root>/bin/gha-deploy-shell.sh` | SSH force-command |
| `<app-root>/var/lib/<app>/release/incoming/release-manifest.json` | GHA tee target |
| `<app-root>/var/lib/<app>/backup/readiness-input.json` | RELEASE_READINESS_INPUT |
| `/root/<app>-vault-recovery/` | init/unseal/root-token (**0400**, не в чат) |
| `/srv/<app>-secrets/vault/role_id` | AppRole **444** root |
| `/srv/<app>-secrets/vault/secret_id` | AppRole **400** root |
| `/srv/<app>-secrets/vault/render` | preflight writable (`chown` app uid) |
| `/srv/<app>-data/review/**` | backend binds |
| `/srv/<app>-data/review/config/companies.json` | company directory |
| `/srv/<app>-data/signing/**` | signing binds |
| `repo/config/` → `/app/config` | extraction.json |
| Docker volume `<project>_vault_render` | agent → backend secrets mount |

`REVIEW_UID`/`REVIEW_GID` (или аналог) = app uid — writable data dirs под этот uid.

---

## 3. Phase A — доступ и Docker

1. `ssh -o BatchMode=yes <prod-alias> 'hostname; id; docker version; groups'`
2. Deploy-user в группе `docker`
3. Repo содержит `deploy/docker-compose.yml`
4. Env заполнен (image refs, REVIEW_*_DIR, VAULT_* paths)
5. Infra-first: vault, postgres, redis, vector DB, LLM runtime, logs — можно до app images

---

## 4. Phase B — registry / GHCR

### Если registry = GHCR

- Officially: GitHub Packages container auth — **classic PAT** (`ghp_…`), не fine-grained (`github_pat_…`)
- Fine-grained: `Login Succeeded` + blob **403**
- Private repo/package: scopes `repo` + `read:packages`
- `-u` = владелец токена / package access

### Если registry свой

- Build на build-host / self-hosted runner
- Push в `<registry>/<repo>/backend:sha-…`
- Manifest и prod env указывают на этот registry
- Prod: `docker login <registry>` своим credential store

### Если registry = loopback на CI-хосте + runner в VM

Отдельный вариант (обезличенная топология, tunnel, socat/realm, linger):  
[`reference-selfhosted-registry-ci.md`](reference-selfhosted-registry-ci.md).

Кратко: push с `<ci-vm>` → registry на `<ci-host>`; в manifest для `<prod>` — всегда `127.0.0.1:<port>/…@digest`; pull на prod через reverse-SSH; deploy job orchestrator’а по SSH, без хранения слоёв во внешнем package registry.

### Анти-паттерны

- Placeholder token в команде
- Сломанный `\` → prompt `>`
- Токен в scrollback → Revoke
- `compose build` на проде как обход failed pull
- Dual-path GHCR + свой registry в одном workflow
- Manifest с VM-only URL (недоступен с prod loopback)

---

## 5. Phase C — host files

### Company directory

Bind с `create_host_path: false` → файла нет = compose error.  
`{"companies":[]}` → runtime `company directory is empty`.  
Нужен ≥1 элемент с id + name/title.

### Extraction config

Bind host `repo/config` → `/app/config/...json`.  
Example в git ≠ runtime file.  
Минимум: deterministic + один local openai_compatible backend с `leaves_perimeter=false` на внутренний LLM service DNS. Без битых TODO external/gigachat блоков, если валидатор строгий.

### Permissions

App user uid (часто 1000). После `sudo mkdir` → `chown -R <uid>:<gid>` на data dirs.  
Иначе `PermissionError` на mkdir внутри mounts.

### Secrets dir traverse

Dir `750 root` → deploy-user не `stat` role_id → `role_id_missing`.  
`chmod 755` на secrets/vault; role_id 444 / secret_id 400 root; render dir writable для preflight.

---

## 6. Phase D — Vault

Канон: project vault-bootstrap runbook.

1. Start vault; `vault status` (Sealed=false)
2. Init **once** на Raft volume; recovery offline
3. Unseal после reboot из recovery file (stdin/`< file`, не литерал `-`)
4. Enable kv-v2 + approle; least-privilege policy на static path
5. KV **полный** набор ключей под agent templates (`error_on_missing_key=true`)  
   - env render (portal/oauth/client secrets)  
   - отдельные rendered files (если templates есть)
6. Write role_id/secret_id files; chmod/chown
7. `exit_on_retry_failure=true` → после появления KV нужен **`--force-recreate vault-agent`**
8. Healthcheck: render file exists + mode **440**
9. App services `depends_on: vault-agent: service_healthy`

Placeholder secrets допустимы для first-boot; live secrets — rotate runbook. Не печатать values.

---

## 7. Phase E — compose

```bash
cd <app-root>/repo
COMPOSE="docker compose --env-file <env-file> -f deploy/docker-compose.yml"
$COMPOSE up -d --no-build
$COMPOSE ps
$COMPOSE logs --tail=100 <failed>
```

### Backend crash ladder

1. Missing company bind path  
2. Empty companies list  
3. Missing extraction config  
4. Permission denied on data dirs  
5. vault-agent not healthy  
6. Дальше — app/OIDC/domain mismatches

### Edge proxy

Часто TLS internal на staged port. Internal smoke **не** должен бить `http://` в TLS listener → 400 → `internal_smoke_failed`.  
Probe: `wget --no-check-certificate https://127.0.0.1:<edge-port>/healthz` (или эквивалент).

---

## 8. Phase F — release gates

### Readiness

Path = `RELEASE_READINESS_INPUT` из force-command.  
Schema `backup-readiness-input/v1`; evaluator `backup_readiness.py`; policy YAML.  
Wrapper: только `PASS` + `READY` + all checks PASS (WARN ≠ green).

Канон: restic backup + verify + restore_drill + audit → input.  
First-boot без restic: `synthetic_input()` только с явной пометкой «bootstrap evidence, не backup SoT».

### vault_preflight --probe

Files + curl `$VAULT_ADDR/v1/sys/health`.  
С хоста `http://vault:8200` не резолвится — IP контейнера или published localhost port.

---

## 9. Phase G — CI deploy

```bash
gh workflow run "<workflow-name>" --ref <ci-branch> \
  -f deploy=true -f operation=deploy
gh run list --workflow=<workflow-file> --limit 5
gh run watch <id>
```

UI «Run workflow» часто только если workflow на default branch — для feature branch используй CLI.

Deploy job: validate env → SSH config jump+prod → `tee` manifest → wrapper deploy.  
Fail после healthy stack → смотри `last-failure.json` / stderr codes, не rebuild вслепую.

---

## 10. Матрица ошибок

| # | Симптом | Root cause | Fix |
|---|---------|------------|-----|
| 1 | SSH Permission denied | key/jump/tunnel | keys + reverse up |
| 2 | GHA env empty | wrong Environment / Variable vs Secret | Env; key=Secret |
| 3 | Registry login denied | bad token | valid credential |
| 4 | Login ok, blob 403 | fine-grained / no packages | classic+scopes или свой registry |
| 5 | compose pull 403 | same | same |
| 6 | bind source missing | file missing | create |
| 7 | company directory empty | empty list | ≥1 company |
| 8 | extraction unavailable | no config file | write valid config |
| 9 | Permission denied writable path | root-owned data | chown app uid |
| 10 | vault-agent no secret | KV missing | kv put full |
| 11 | agent unhealthy after kv | exit_on_retry_failure | force-recreate agent |
| 12 | template missing key | incomplete KV | add all template keys |
| 13 | app waiting on agent | agent unhealthy | fix 10–12 |
| 14 | role_id_missing | dir not traversable | chmod 755 |
| 15 | vault_unavailable probe | VAULT_ADDR=docker DNS | container IP |
| 16 | readiness_blocked | no input file | write PASS input |
| 17 | readiness WARN | thresholds | remediate / real evidence |
| 18 | Sealed after reboot | needs unseal | unseal from recovery |
| 19 | kv put @file failed | file missing in container | compose cp then put |
| 20 | sudo password BatchMode | no TTY | interactive/NOPASSWD |
| 21 | LLM list empty | no model | pull later; often not start blocker |
| 22 | PAT in terminal log | echo password | Revoke |
| 23 | Run workflow button missing | workflow not on default branch | gh CLI --ref |
| 24 | force-command 77 | wrong SSH command | only tee/wrapper |
| 25 | compose build suggested | pull failed | fix registry |
| 26 | internal_smoke_failed (edge) | http probe on tls site | https + no-check-certificate |

---

## 11. Security

- Recovery keys, root token, secret_id, registry tokens, portal secrets — только protected files / secret stores
- Не коммитить runtime configs с секретами
- Утечка в chat/SSH history → rotate
- Не ослаблять healthchecks, `create_host_path: false`, release_wrapper, AppRole least privilege
- Placeholder portal secrets = bootstrap; заменить до интеграционных тестов

---

## 12. Done

**Runtime:** critical services healthy.  
**Autodeploy:** Phase F green + CI deploy success.  
**Follow-ups:** real registry path (если уходите с внешнего), live secrets, model pull, restic evidence.

---

## 13. Related (пути в репо, без брендов)

- `deploy/docker-compose.yml`, `deploy/env/production.example`
- `deploy/vault/agent/config.hcl`, templates, policies
- `deploy/gha-runner/gha-deploy-shell.sh`, `deploy/release-wrapper.sh`
- `scripts/infra/release_wrapper.py`, `backup_readiness.py`, `vault_preflight.sh`
- vault / backup runbooks under `docs/runbooks/`
- CI workflow under `.github/workflows/`
- Cookbook: `reference-command-cookbook.md`
