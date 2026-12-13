# NEFTEGAZ prod — full playbook (боевой first-boot)

Дистиллят многосессионного cutover: ProxyJump / reverse SSH, Docker на nftgzserver1,
Vault init/unseal/AppRole/KV, GHCR private images, compose app stack, release_wrapper
gates, GitHub Actions Environment `production` deploy. Агент обязан следовать фазам
и таблице ошибок ниже.

---

## 0. Контекст продукта

- Репозиторий: `neftegaz-87/neftegaz-ai-layer` (**private**)
- Prod host: **nftgzserver1** (не Selectel `135.106.179.108` как app host — тот jump/RU)
- Ветка CI/deploy: `dev/aero`
- Workflow: `.github/workflows/ci-dev-aero.yml`  
  Stages: tests → build (GHCR) → manifest → **deploy** (только `workflow_dispatch` + `inputs.deploy=true` + ref `dev/aero`)
- Compose project: `neftegaz-prod` (`COMPOSE_PROJECT_NAME`)
- Канон образов: digests в `BACKEND_IMAGE` / `FRONTEND_IMAGE` из env/manifest, **не** local build на проде

### Почему «ручной up» ≠ «GHA deploy зелёный»

`docker compose up` поднимает контейнеры.  
GHA вызывает `deploy/release-wrapper.sh` → `scripts/infra/release_wrapper.py`, который **до** compose:

1. `backup_readiness.py --input $RELEASE_READINESS_INPUT` → нужен `PASS` + `READY` + все checks PASS
2. `vault_preflight.sh --probe` → role_id/secret_id files + curl Vault health

Без (1)(2) remote deploy падает с `readiness_blocked` / `vault_preflight_failed`, даже если контейнеры уже Up.

---

## 1. Topology и SSH

### Хосты

| Имя | Роль |
|-----|------|
| Локалка / agent | `ssh` aliases, `gh` |
| `vps-neftegaz-ru` / FI jump | иногда путь без ProxyJump для раскладки ключей |
| `vps-ru` / `135.106.179.108` | RU reverse proxy / jump; reverse SSH listener `127.0.0.1:22205` |
| `nftgzserver1` | prod Docker host |
| `vps-deploy` | GHA/deploy actor (ключ deploy) |

### SSH aliases (типичные)

- `nftgzserver1-ru` — через vps-ru ProxyJump
- `nftgzserver1-neftegaz-ru` — через RU `135.106.179.108` → `127.0.0.1:22205`
- Ключи: `~/.ssh/neftegaz-gha-deploy/` (локально) + deploy key на jump/prod

### Reverse tunnel

nftgz держит reverse SSH на jump: `127.0.0.1:22205` → sshd nftgz.  
Пользователь для tunnel ≠ nologin без shell если нужен persistent reverse; force-command на **deploy** user отдельный.

### Force-command GHA

Живой файл (не только git copy):

`/home/nftgzserver1/neftegaz/bin/gha-deploy-shell.sh`

Разрешены **только**:

- `tee $MANIFEST` — залить release-manifest.json
- `$WRAPPER deploy $MANIFEST`
- `$WRAPPER rollback`
- `$WRAPPER status`

Любая другая команда → exit 77 `forbidden command`.

Экспорты shell (дополнить при first-boot):

```bash
ROOT="${NEFTEGAZ_ROOT:-$HOME/neftegaz}"
export RELEASE_STATE_DIR="${ROOT}/var/lib/neftegaz/release"
export RELEASE_MANIFEST_ROOT="${ROOT}/var/lib/neftegaz/release/incoming"
export RELEASE_READINESS_INPUT="${ROOT}/var/lib/neftegaz/backup/readiness-input.json"
export DOCKER_HOST="${DOCKER_HOST:-unix:///var/run/docker.sock}"
# REQUIRED on host (Vault не резолвится как имя vault):
VIP="$(docker inspect -f '{{range.NetworkSettings.Networks}}{{.IPAddress}}{{end}}' neftegaz-prod-vault-1 2>/dev/null || true)"
export VAULT_ADDR="${VAULT_ADDR:-http://${VIP:-127.0.0.1}:8200}"
export VAULT_ROLE_ID_FILE="${VAULT_ROLE_ID_FILE:-/srv/neftegaz-secrets/vault/role_id}"
export VAULT_SECRET_ID_FILE="${VAULT_SECRET_ID_FILE:-/srv/neftegaz-secrets/vault/secret_id}"
```

### Типичные SSH failures

| Симптом | Причина | Фикс |
|---------|---------|------|
| Permission denied (publickey) | нет deploy key / wrong user | положить ключ, `IdentitiesOnly yes` |
| Connection refused 22205 | reverse tunnel down | поднять reverse с nftgz на jump |
| Empty PROD_SSH_* в GHA | Vars/Secrets не в Environment `production` | заполнить Environment, не только repo |
| Private key «пустой» | ключ положили в **Variable** | только **Secret** `PROD_SSH_PRIVATE_KEY` |
| Jump ok, prod deny | force-command / wrong key on prod | сверить authorized_keys + gha-deploy-shell |
| BatchMode + sudo password | нет TTY | NOPASSWD точечно / root session / один interactive sudo |

### GitHub Environment `production` (минимум)

**Variables:** `JUMP_SSH_HOST`, `JUMP_SSH_USER`, `PROD_SSH_HOST`, `PROD_SSH_PORT`, `PROD_SSH_USER`, `PROD_SSH_KNOWN_HOSTS`, `PROD_REMOTE_WRAPPER`, `PROD_REMOTE_MANIFEST`  

**Secrets:** `PROD_SSH_PRIVATE_KEY`  

Workflow валидирует non-empty перед SSH.

---

## 2. Paths на nftgzserver1

| Path | Назначение |
|------|------------|
| `/home/nftgzserver1/neftegaz/repo` | git checkout / rsync tree |
| `/home/nftgzserver1/neftegaz/var/neftegaz-prod.env` | compose `--env-file` |
| `/home/nftgzserver1/neftegaz/bin/gha-deploy-shell.sh` | SSH force-command |
| `/home/nftgzserver1/neftegaz/var/lib/neftegaz/release/incoming/release-manifest.json` | GHA tee target |
| `/home/nftgzserver1/neftegaz/var/lib/neftegaz/backup/readiness-input.json` | RELEASE_READINESS_INPUT |
| `/root/neftegaz-vault-recovery/` | init JSON, unseal, root-token (**0400**, не в чат) |
| `/srv/neftegaz-secrets/vault/role_id` | AppRole, mode **444**, owner root |
| `/srv/neftegaz-secrets/vault/secret_id` | AppRole, mode **400**, owner root |
| `/srv/neftegaz-secrets/vault/render` | preflight writable dir (часто `chown 1000:1000`) |
| `/srv/neftegaz-secrets/oidc` | OIDC bind |
| `/srv/neftegaz-data/review/{queue,quarantine,output,journal,cache,registry,oauth,config}` | backend binds |
| `/srv/neftegaz-data/review/config/companies.json` | company directory bind |
| `/srv/neftegaz-data/signing/{ready,snapshots,archive,failed}` | signing binds |
| `repo/config/` → `/app/config` | extraction.json и пр. |
| Docker volume `neftegaz-prod_vault_render` | agent render → backend `/run/neftegaz-secrets` |

Compose file: `deploy/docker-compose.yml`  
Env example (не секреты): `deploy/env/production.example`

`REVIEW_UID`/`REVIEW_GID` = **1000** — все writable data dirs должны быть `1000:1000`.

---

## 3. Phase A — доступ и Docker

1. `ssh -o BatchMode=yes nftgzserver1-neftegaz-ru 'hostname; id; docker version; groups'`
2. Пользователь в группе `docker` (иначе `sg docker` / root).
3. System Docker ok (в бою: Docker 29.x).
4. Repo существует и содержит `deploy/docker-compose.yml`. Если «не git» — либо `git clone`/`fetch`, либо rsync с канонического SHA; для digests важнее env/manifest чем dirty tree.
5. Env file заполнен (`BACKEND_IMAGE`, `FRONTEND_IMAGE`, REVIEW_*_DIR, VAULT_* paths).

Infra-first (можно до app images): vault, postgres, redis, qdrant, ollama, loki, vector — `up -d` этих сервисов.

---

## 4. Phase B — GHCR (самый частый блокер чата)

### Правила GitHub Packages / GHCR

Официально: **только classic PAT** для GitHub Packages auth.  
Fine-grained (`github_pat_…`): Docker пишет `Login Succeeded`, затем:

```
unexpected status from HEAD request to https://ghcr.io/v2/.../blobs/sha256:…: 403 Forbidden
```

### Правильный токен

1. Зайти под **`neftegaz-87`** (owner пакетов / private repo).
2. Classic: https://github.com/settings/tokens/new?scopes=repo,read:packages  
   Токен начинается с **`ghp_`**.
3. Private repo + private packages ⇒ нужны и `repo`, и `read:packages`.

### Login / pull

```bash
docker logout ghcr.io
echo "$CR_PAT" | docker login ghcr.io -u neftegaz-87 --password-stdin
# sanity одной ссылки из env:
docker pull "$BACKEND_IMAGE"   # или явный @sha256
cd /home/nftgzserver1/neftegaz/repo
docker compose --env-file /home/nftgzserver1/neftegaz/var/neftegaz-prod.env \
  -f deploy/docker-compose.yml pull backend frontend
```

### Анти-паттерны из чата

- Вставили `echo 'ghp_XXX'` как placeholder буквально → denied
- Сломали строку `\` → prompt `>` continuation — Ctrl+C, без trailing `\`
- Логин под `-u neftegaz-87` токеном **другого** аккаунта без доступа к package
- Токен в scrollback SSH → **Revoke**, новый, не логировать

Репо private → anonymous pull невозможен.

---

## 5. Phase C — host files до backend

### 5.1 companies.json

Compose bind:

`REVIEW_COMPANY_DIRECTORY` → `/app/company-directory/companies.json`  
`create_host_path: false` → файла нет = compose error  
`{"companies":[]}` = файл есть, backend: `company directory is empty`

Нужен ≥1 элемент с `id`/`company_id` и `name`/`title`:

```json
{"companies":[{"id":"824","name":"НПО Нефтегаз","inn":["8603999210"]}]}
```

Позже заменить CRM export. Ownership: readable для 1000.

### 5.2 extraction.json

Bind: `../config` (от `deploy/`) = `repo/config` → `/app/config`  
Command: `--extraction-config /app/config/extraction.json`  
В git часто только `extraction.example.json` → `Configured extraction file is unavailable`.

Минимальный рабочий конфиг:

- deterministic block (можно из example)
- один `openai_compatible`: `base_url=http://ollama:11434`, `chat_path=v1/chat/completions`, `leaves_perimeter=false` (или null + host в ai_net), `required_pii=true`
- **без** TODO gigachat / внешнего провайдера с битыми URL (валидатор pydantic упадёт)
- `extra_body.reasoning_effort=none` для Qwen3-like

`ollama list` может быть пуст на first-boot — старт backend от модели не зависит; recognition потом `ollama pull <model>`.

### 5.3 Data directory permissions

Backend user `1000:1000`. Если dirs созданы через `sudo mkdir` → `root:root` →:

```
PermissionError: ... '/var/lib/neftegaz/output/.source-previews'
```

Фикс:

```bash
sudo chown -R 1000:1000 /srv/neftegaz-data/review
sudo chown -R 1000:1000 /srv/neftegaz-data/signing
```

### 5.4 Secrets directory traversal

`/srv/neftegaz-secrets/vault` часто `750 root:root` → uid 1000 не может `stat` role_id → `vault_preflight_failed: role_id_missing`.

```bash
sudo chmod 755 /srv/neftegaz-secrets /srv/neftegaz-secrets/vault
sudo mkdir -p /srv/neftegaz-secrets/vault/render
sudo chown 1000:1000 /srv/neftegaz-secrets/vault/render
sudo chown root:root /srv/neftegaz-secrets/vault/role_id /srv/neftegaz-secrets/vault/secret_id
sudo chmod 444 /srv/neftegaz-secrets/vault/role_id
sudo chmod 400 /srv/neftegaz-secrets/vault/secret_id
```

---

## 6. Phase D — Vault (полный first-boot)

Канон: `docs/runbooks/vault-bootstrap.md`. Кратко по бою:

### 6.1 Start vault only / status

```bash
COMPOSE="docker compose --env-file /home/nftgzserver1/neftegaz/var/neftegaz-prod.env -f deploy/docker-compose.yml"
$COMPOSE up -d --no-deps vault
$COMPOSE exec -T vault vault status
```

### 6.2 Init (один раз на Raft volume)

Не init повторно на уже initialized. Recovery в `/root/neftegaz-vault-recovery/`.  
`-key-shares=1 -key-threshold=1` использовали в бою.  
Unseal: ключ через stdin/`< file`, не литерал `-` как ключ.

### 6.3 Enable KV + AppRole + policy

```bash
vault secrets enable -path=secret kv-v2   # or already exists
vault auth enable approle
vault policy write backend-read < deploy/vault/policies/backend-read.hcl
vault write auth/approle/role/backend policies=backend-read token_ttl=10m token_max_ttl=20m
```

Policy path: **только** `secret/data/neftegaz/backend/static` read.

### 6.4 KV payload — полный набор ключей

Agent templates (`deploy/vault/agent/config.hcl` + `backend-secrets.ctmpl`) требуют:

**backend.env:**  
`BITRIX_PORTAL_URL`, `BITRIX_EXPECTED_DOMAIN`, `BITRIX_EXPECTED_MEMBER_ID`, `BITRIX_CLIENT_ID`, `BITRIX_CLIENT_SECRET`, `BITRIX_OAUTH_SERVER`, `REVIEW_OIDC_CLIENT_SECRET`, `REVIEW_ELMS_HANDOFF_SECRET`

**отдельные файлы Mintrud:**  
`MINTRUD_CONFIG_JSON`, `MINTRUD_DEDUP_SALT`, `MINTRUD_API_KEY_NEFTEGAZ`, `MINTRUD_API_KEY_NEFTEYUGANSK`

`error_on_missing_key = true` — любого ключа нет → template error.  
Частичный `kv put` только Bitrix (как в чате v1) → agent всё равно unhealthy.

Bootstrap placeholders допустимы для подъёма; живые Bitrix — отдельный rotate (`docs/runbooks/vault-rotation.md`).  
Не печатать values. Предпочтительно: JSON file → `docker compose cp` → `vault kv put … @/tmp/…` → rm.

### 6.5 AppRole files

```bash
vault read -field=role_id auth/approle/role/backend/role-id > "$VAULT_ROLE_ID_FILE"
vault write -field=secret_id -f auth/approle/role/backend/secret-id > "$VAULT_SECRET_ID_FILE"
chmod 0444 role_id; chmod 0400 secret_id; chown root:root …
```

### 6.6 vault-agent поведение

- Auth AppRole ok даже при пустом KV; падает template runner.
- Лог: `no secret exists at secret/data/neftegaz/backend/static`
- `template_config.exit_on_retry_failure = true` → после N ретраев agent **сдаётся**; появление KV **не** оживляет процесс.
- Фикс: `$COMPOSE up -d --force-recreate --no-build vault-agent`
- Healthcheck: `test -s /vault/render/backend.env && mode == 440` (+ chown 1000:1000 в template command)
- Backend/frontend/caddy `depends_on: vault-agent: service_healthy`

### 6.7 Sealed after reboot

После ребута host: unseal снова из recovery file. GHA/deploy не «сам» unseal без custodian path.

---

## 7. Phase E — compose application stack

```bash
cd /home/nftgzserver1/neftegaz/repo
ENVF=/home/nftgzserver1/neftegaz/var/neftegaz-prod.env
COMPOSE="docker compose --env-file $ENVF -f deploy/docker-compose.yml"
$COMPOSE up -d --no-build
$COMPOSE ps
$COMPOSE logs --tail=100 backend   # при Restarting
```

### Critical services

`vault`, `vault-agent`, `postgres`, `redis`, `qdrant`, `ollama`, `loki`, `vector`, `backend`, `frontend`, `caddy`

### Backend crash ladder (порядок из чата)

1. Missing companies bind path  
2. Empty companies list  
3. Missing extraction.json  
4. Permission denied on output/cache dirs  
5. Missing rendered secrets / vault-agent not healthy (не дойдёт до start)  
6. Дальше — app config / OIDC / bitrix domain mismatches (уже post-healthy)

Каждый шаг: чини причину → `up -d` / recreate → logs.

### Caddy

Стартует после healthy backend+frontend. Listener 80/443 — смотри publish в compose/env.

---

## 8. Phase F — release gates

### 8.1 readiness-input

Path (GHA): `/home/nftgzserver1/neftegaz/var/lib/neftegaz/backup/readiness-input.json`  

Schema: `backup-readiness-input/v1`  
Evaluator: `scripts/infra/backup_readiness.py`  
Policy: `deploy/backup/policy.yaml`  
Wrapper accepts only report `status=PASS`, `cutover=READY`, **all** checks PASS (WARN = not green).

Канон ops (`docs/runbooks/backup-operations.md`):

1. restic backup + verify → manifest verified  
2. restore_drill disposable → evidence passed  
3. server audit → normalized readiness-input  
4. evaluate → PASS

**First-boot без restic:** можно записать `synthetic_input()` из того же модуля (тестовый зелёный fixture) **только** с явной пометкой в отчёте агента: bootstrap evidence, не замена off-host backup SoT. Потом заменить реальным snapshot. Не выдавать за «бэкап настроен».

Проверка:

```bash
python3 scripts/infra/backup_readiness.py \
  --input "$RELEASE_READINESS_INPUT" \
  --policy deploy/backup/policy.yaml \
  --report-format json
# expect status PASS cutover READY exit 0
```

### 8.2 vault_preflight --probe

`scripts/infra/vault_preflight.sh --probe`:

- vault.hcl raft, no -dev  
- policy path narrow  
- role_id file: exists, uid 0, mode 444, non-empty  
- secret_id: uid 0, mode 400, non-empty  
- RENDER_DIR writable  
- curl `$VAULT_ADDR/v1/sys/health`

С хоста `VAULT_ADDR=http://vault:8200` **не резолвится**. Vault в compose часто только `expose`, не `ports`. Используй IP контейнера (см. Phase A shell exports). Проверка: `curl -sS -o /dev/null -w '%{http_code}\n' "$VAULT_ADDR/v1/sys/health"` → 200.

---

## 9. Phase G — GHA deploy

### Запуск

Кнопка «Run workflow» в UI видна, если файл workflow есть на **default branch** (часто `master`). Для `dev/aero` канон — CLI:

```bash
gh workflow run "CI self-hosted (dev/aero)" --ref dev/aero \
  -f deploy=true -f operation=deploy
gh run list --workflow=ci-dev-aero.yml --limit 5
gh run watch <id>
gh run view <id> --log-failed
```

Push в `dev/aero` гоняет tests/build/manifest **без** deploy, пока не dispatch с `deploy=true`.

### Что делает deploy job

1. Download release-manifest artifact  
2. Validate env non-empty  
3. Write SSH config: Host jump + Host production (ProxyJump)  
4. `ssh production "tee $REMOTE_MANIFEST" < manifest`  
5. `ssh production "$REMOTE_WRAPPER deploy $REMOTE_MANIFEST"`  
6. Remote: gha-deploy-shell → release-wrapper → preflight → compose with manifest images

### Если GHA fail после ручного healthy stack

Смотри remote stderr: `release_wrapper_readiness:…` / `vault_preflight_failed:…`.  
Чини Phase F, не rebuild образов вслепую.

### Self-hosted runners

Tests/build на labels `self-hosted, linux, x64, neftegaz, aero`.  
Deploy job в workflow: `runs-on: ubuntu-24.04` (GitHub-hosted) + SSH наружу — нужны сеть до jump и валидный key.

---

## 10. Полная матрица ошибок (чат + следствия)

| # | Симптом | Root cause | Fix |
|---|---------|------------|-----|
| 1 | SSH Permission denied | key/jump/tunnel | keys + 22205 up |
| 2 | GHA env empty | wrong Environment / Variable vs Secret | production Env; key=Secret |
| 3 | GHCR denied on login | bad/placeholder token | classic ghp_ |
| 4 | Login ok, blob 403 | fine-grained or missing packages scope | classic repo+read:packages |
| 5 | compose pull 403 | same as 4 | same |
| 6 | bind source does not exist companies.json | file missing | create JSON |
| 7 | company directory is empty | empty list | ≥1 company |
| 8 | extraction file unavailable | no extraction.json | write valid config |
| 9 | Permission denied .source-previews | root-owned data | chown 1000:1000 |
| 10 | vault-agent no secret exists | KV missing | kv put full keys |
| 11 | agent unhealthy after kv put | exit_on_retry_failure | force-recreate agent |
| 12 | template missing key | incomplete KV | add MINTRUD_* etc |
| 13 | backend waiting on agent | agent unhealthy | fix 10–12 |
| 14 | role_id_missing preflight | dir not traversable | chmod 755 vault secrets |
| 15 | vault_unavailable probe | VAULT_ADDR=vault hostname | container IP |
| 16 | readiness_blocked input_unavailable | no readiness-input.json | write PASS input |
| 17 | readiness WARN | disk/mem thresholds | remediations or real evidence |
| 18 | Sealed vault after reboot | needs unseal | unseal from recovery |
| 19 | kv put @file failed | file missing in container | compose cp then put |
| 20 | sudo password BatchMode | no TTY | interactive/NOPASSWD |
| 21 | ollama list empty | no model | pull later; not start blocker |
| 22 | PAT in terminal log | echo password | Revoke immediately |
| 23 | Run workflow button missing | workflow not on default branch | gh CLI --ref dev/aero |
| 24 | force-command 77 | wrong SSH command | only tee/wrapper ops |
| 25 | compose build suggested | pull failed | fix GHCR, don't build as bypass |
| 26 | `internal_smoke_failed` + caddy probe | smoke uses `http://127.0.0.1:8443/healthz`, Caddyfile `tls internal` → HTTP 400 | probe must be `wget --no-check-certificate https://127.0.0.1:8443/healthz` (see `release_wrapper._internal_smoke`) |

---

## 11. Security / custodian

- Recovery keys, root token, secret_id, classic PAT, Bitrix secrets — только protected files / secret stores.
- Не коммитить `config/extraction.json` с реальными ключами если hygiene запрещает; example остаётся в git.
- После утечки в чат/SSH history — rotate.
- Не ослаблять: healthchecks, `create_host_path: false`, release_wrapper gates, AppRole least privilege.
- Placeholder Bitrix на first-boot = осознанный bootstrap; заменить до реальных интеграционных тестов Bitrix.

---

## 12. Done definition

**Manual runtime done:**  
`compose ps` → backend, frontend, caddy, vault-agent healthy; остальные infra healthy.

**Autodeploy done:**  
Phase F green + `gh run` deploy success (manifest applied via wrapper).

**Ops follow-ups (не блокируют «контейнеры up», блокируют «настоящий backup SoT»):**  
restic off-host, restore drill evidence, live Bitrix KV, ollama model, CRM companies export, revoke leaked tokens.

---

## 13. Related files

- `deploy/docker-compose.yml`, `deploy/env/production.example`
- `deploy/vault/agent/config.hcl`, `templates/backend-secrets.ctmpl`, `policies/backend-read.hcl`
- `deploy/gha-runner/gha-deploy-shell.sh`, `deploy/release-wrapper.sh`
- `scripts/infra/release_wrapper.py`, `backup_readiness.py`, `vault_preflight.sh`
- `docs/runbooks/vault-bootstrap.md`, `vault-rotation.md`, `backup-operations.md`
- `.github/workflows/ci-dev-aero.yml`
- Command cookbook: `reference-command-cookbook.md`
