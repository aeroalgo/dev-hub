# NEFTEGAZ prod — command cookbook

Все команды предполагают SSH-сессию на **nftgzserver1** (или `ssh … '…'`), если не сказано «локалка».  
Секреты подставляй из files/env — **не** вставляй в чат.

Переменные-якоря:

```bash
ROOT=/home/nftgzserver1/neftegaz
REPO="$ROOT/repo"
ENVF="$ROOT/var/neftegaz-prod.env"
COMPOSE="docker compose --env-file $ENVF -f deploy/docker-compose.yml"
cd "$REPO"
```

---

## A. SSH / статус хоста

```bash
# локалка
ssh -o BatchMode=yes -o ConnectTimeout=20 nftgzserver1-neftegaz-ru 'hostname; id; groups; docker version'

# reverse listener на jump (с jump-хоста)
ss -lntp | grep 22205 || true
```

---

## B. GHCR

```bash
# ТОЛЬКО classic ghp_ ; user = владелец пакета
docker logout ghcr.io || true
echo "$CR_PAT" | docker login ghcr.io -u neftegaz-87 --password-stdin

# точечная проверка digest из env (подставь свой BACKEND_IMAGE)
grep -E '^BACKEND_IMAGE=|^FRONTEND_IMAGE=' "$ENVF"

docker compose --env-file "$ENVF" -f deploy/docker-compose.yml pull backend frontend
```

Если 403 на blob — стоп, не `compose build`. Новый classic PAT с `repo,read:packages`.

---

## C. Host files

```bash
# companies (не пустой список)
sudo mkdir -p /srv/neftegaz-data/review/config
sudo tee /srv/neftegaz-data/review/config/companies.json >/dev/null <<'EOF'
{"companies":[{"id":"824","name":"НПО Нефтегаз","inn":["8603999210"]}]}
EOF
sudo chmod 0644 /srv/neftegaz-data/review/config/companies.json

# extraction.json — минимальный локальный ollama backend
cat > "$REPO/config/extraction.json" <<'EOF'
{
  "deterministic": {
    "column_synonyms": {
      "fio": ["ФИО", "Фамилия Имя Отчество", "Слушатель"],
      "position": ["Должность", "Профессия"],
      "snils": ["СНИЛС"],
      "birth_date": ["Дата рождения"],
      "requested_program": ["Программа"],
      "customer_org": ["Организация"],
      "customer_inn": ["ИНН"]
    },
    "column_patterns": {
      "fio": ["фио"],
      "position": ["должность"],
      "snils": ["снилс"],
      "birth_date": ["дата рожд"],
      "requested_program": ["программа"],
      "customer_org": ["организация"],
      "customer_inn": ["инн"]
    },
    "applicant_fio_stop_phrases": ["итого", "всего", "директор", "подпись"],
    "leaves_perimeter": false
  },
  "openai_compatible": [
    {
      "name": "ollama-local",
      "base_url": "http://ollama:11434",
      "chat_path": "v1/chat/completions",
      "model": "qwen3-struct:latest",
      "api_key": null,
      "timeout_seconds": 300,
      "verify_tls": true,
      "leaves_perimeter": false,
      "local_hosts": ["ollama"],
      "required_pii": true,
      "use_json_schema": false,
      "extra_body": {"reasoning_effort": "none"}
    }
  ]
}
EOF

# data ownership
sudo mkdir -p /srv/neftegaz-data/review/{queue,quarantine,output,journal,cache,registry,oauth}
sudo mkdir -p /srv/neftegaz-data/signing/{ready,snapshots,archive,failed}
sudo chown -R 1000:1000 /srv/neftegaz-data/review /srv/neftegaz-data/signing

# AppRole dir traversable + render writable
sudo chmod 755 /srv/neftegaz-secrets /srv/neftegaz-secrets/vault
sudo mkdir -p /srv/neftegaz-secrets/vault/render
sudo chown 1000:1000 /srv/neftegaz-secrets/vault/render
sudo chmod 755 /srv/neftegaz-secrets/vault/render
# role_id/secret_id уже должны существовать после Vault bootstrap:
sudo chown root:root /srv/neftegaz-secrets/vault/role_id /srv/neftegaz-secrets/vault/secret_id
sudo chmod 444 /srv/neftegaz-secrets/vault/role_id
sudo chmod 400 /srv/neftegaz-secrets/vault/secret_id
```

---

## D. Vault bootstrap (first time)

Пути recovery — примеры; custodian задаёт сами files.

```bash
export VAULT_INIT_FILE=/root/neftegaz-vault-recovery/init.json
export VAULT_UNSEAL_FILE=/root/neftegaz-vault-recovery/unseal.key
export VAULT_ROOT_TOKEN_FILE=/root/neftegaz-vault-recovery/root-token
export VAULT_ROLE_ID_FILE=/srv/neftegaz-secrets/vault/role_id
export VAULT_SECRET_ID_FILE=/srv/neftegaz-secrets/vault/secret_id
# VAULT_PAYLOAD_FILE=/root/neftegaz-vault-recovery/backend-static.json

sudo mkdir -p /root/neftegaz-vault-recovery /srv/neftegaz-secrets/vault
$COMPOSE up -d --no-deps vault

# INIT только если ещё не initialized:
# $COMPOSE exec -T vault vault operator init -key-shares=1 -key-threshold=1 -format=json | sudo tee "$VAULT_INIT_FILE" >/dev/null
# sudo chmod 0400 "$VAULT_INIT_FILE"
# извлечь unseal/root в файлы (python), chmod 0400

# UNSEAL (каждый reboot):
# $COMPOSE exec -T vault vault operator unseal < "$VAULT_UNSEAL_FILE"

ROOT_TOKEN=$(sudo cat "$VAULT_ROOT_TOKEN_FILE")
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault status

$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault secrets enable -path=secret kv-v2 || true
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault auth enable approle || true
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault policy write backend-read - \
  < deploy/vault/policies/backend-read.hcl
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault write \
  auth/approle/role/backend policies=backend-read token_ttl=10m token_max_ttl=20m

# Полный KV (placeholders) — одна строка kv put
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault kv put secret/neftegaz/backend/static \
  BITRIX_PORTAL_URL=https://placeholder.bitrix24.ru \
  BITRIX_EXPECTED_DOMAIN=placeholder.bitrix24.ru \
  BITRIX_EXPECTED_MEMBER_ID=placeholder-member \
  BITRIX_CLIENT_ID=placeholder-client \
  BITRIX_CLIENT_SECRET=placeholder-client-secret \
  BITRIX_OAUTH_SERVER=https://oauth.bitrix.info \
  REVIEW_OIDC_CLIENT_SECRET=placeholder-oidc \
  REVIEW_ELMS_HANDOFF_SECRET=placeholder-handoff \
  MINTRUD_CONFIG_JSON='{"version":"bootstrap","cabinets":{"neftegaz":{"label":"Neftegaz","mycompany_id":824,"inn":"8603999210","default":true,"api_key_file":"/run/neftegaz-secrets/mintrud/api_key_neftegaz"}},"uploader_user_ids":[]}' \
  MINTRUD_DEDUP_SALT=bootstrap-dedup-salt-0123456789 \
  MINTRUD_API_KEY_NEFTEGAZ=bootstrap-mintrud-key-0123456789 \
  MINTRUD_API_KEY_NEFTEYUGANSK=bootstrap-mintrud-key-9876543210

$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault read -field=role_id \
  auth/approle/role/backend/role-id | sudo tee "$VAULT_ROLE_ID_FILE" >/dev/null
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault write -field=secret_id -f \
  auth/approle/role/backend/secret-id | sudo tee "$VAULT_SECRET_ID_FILE" >/dev/null
sudo chmod 444 "$VAULT_ROLE_ID_FILE"
sudo chmod 0400 "$VAULT_SECRET_ID_FILE"
sudo chown root:root "$VAULT_ROLE_ID_FILE" "$VAULT_SECRET_ID_FILE"

$COMPOSE up -d --force-recreate --no-build vault-agent
sleep 15
$COMPOSE ps vault-agent
$COMPOSE exec -T vault-agent sh -ec 'ls -la /vault/render/backend.env; stat -c %a /vault/render/backend.env'
# expect 440 and non-empty
```

Предпочтительный путь payload без args-секретов: JSON file + `compose cp` + `kv put @/tmp/...` (runbook).

---

## E. Compose up / diagnose

```bash
$COMPOSE up -d --no-build
$COMPOSE ps
$COMPOSE ps --format 'table {{.Name}}\t{{.Service}}\t{{.Status}}'

# падающий сервис
$COMPOSE logs --tail=120 backend
$COMPOSE logs --tail=80 vault-agent

# recreate одного
$COMPOSE up -d --force-recreate --no-build backend
```

Ожидаемо healthy: backend, frontend, caddy, vault-agent + infra.

---

## F. Release gates

```bash
mkdir -p "$ROOT/var/lib/neftegaz/backup"
export RELEASE_READINESS_INPUT="$ROOT/var/lib/neftegaz/backup/readiness-input.json"

# Bootstrap evidence (пометка в отчёте агента обязательна) ИЛИ реальный audit JSON
python3 - <<'PY'
import json, sys
from pathlib import Path
sys.path.insert(0, "/home/nftgzserver1/neftegaz/repo")
from scripts.infra.backup_readiness import synthetic_input, evaluate_readiness, load_policy
out = Path("/home/nftgzserver1/neftegaz/var/lib/neftegaz/backup/readiness-input.json")
data = synthetic_input()
out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
report = evaluate_readiness(data, load_policy(Path("deploy/backup/policy.yaml")))
print(report["status"], report["cutover"])
raise SystemExit(0 if report["status"] == "PASS" else 2)
PY

python3 scripts/infra/backup_readiness.py \
  --input "$RELEASE_READINESS_INPUT" \
  --policy deploy/backup/policy.yaml \
  --report-format json | python3 -c 'import sys,json; r=json.load(sys.stdin); print(r["status"], r["cutover"]); raise SystemExit(0 if r["status"]=="PASS" else 2)'

VIP=$(docker inspect -f '{{range.NetworkSettings.Networks}}{{.IPAddress}}{{end}}' neftegaz-prod-vault-1)
export VAULT_ADDR="http://${VIP}:8200"
export VAULT_ROLE_ID_FILE=/srv/neftegaz-secrets/vault/role_id
export VAULT_SECRET_ID_FILE=/srv/neftegaz-secrets/vault/secret_id
curl -sS -o /dev/null -w 'vault_health=%{http_code}\n' --max-time 5 "$VAULT_ADDR/v1/sys/health"
bash scripts/infra/vault_preflight.sh --probe
```

### Patch gha-deploy-shell (если ещё нет VAULT_ADDR)

Файл: `$ROOT/bin/gha-deploy-shell.sh`  
После `export DOCKER_HOST=…` добавь VIP/VAULT_ADDR/VAULT_*_FILE как в playbook §1.  
Без этого GHA remote probe снова упадёт.

---

## G. GHA deploy (локалка)

```bash
gh workflow run "CI self-hosted (dev/aero)" --ref dev/aero \
  -f deploy=true -f operation=deploy

gh run list --workflow=ci-dev-aero.yml --limit 5
# RUN_ID=...
gh run watch "$RUN_ID"
gh run view "$RUN_ID" --log-failed
```

Environment `production` должен содержать JUMP_*/PROD_SSH_* (key = Secret).

Ручная имитация restricted command (осторожно):

```bash
# только если отлаживаешь force-command локально на сервере
export SSH_ORIGINAL_COMMAND="$ROOT/repo/deploy/release-wrapper.sh status"
bash "$ROOT/bin/gha-deploy-shell.sh"
```

---

## H. Post-up ops (не start-blockers)

```bash
# модель для recognition
$COMPOSE exec -T ollama ollama list
# $COMPOSE exec -T ollama ollama pull qwen3-struct:latest

# живые Bitrix — kv put из защищённого JSON (rotation runbook)
# CRM companies — заменить /srv/.../companies.json

# revoke leaked tokens на github.com/settings/tokens
```

---

## I. Quick health one-liner

```bash
$COMPOSE ps --format '{{.Service}} {{.Status}}' | sort
$COMPOSE exec -T backend true && echo backend_exec_ok
curl -sS -o /dev/null -w 'caddy=%{http_code}\n' --max-time 5 http://127.0.0.1/ || true
```

---

## J. Rollback sketch

```bash
# GHA
gh workflow run "CI self-hosted (dev/aero)" --ref dev/aero \
  -f deploy=true -f operation=rollback

# или remote
# SSH_ORIGINAL_COMMAND="$WRAPPER rollback" → gha-deploy-shell
```

Rollback тоже идёт через wrapper — gates/state dir смотри `release_wrapper.py`.

---

## Порядок «с нуля за один проход»

1. A SSH  
2. B GHCR pull  
3. C host files + chown + secrets dir  
4. D Vault KV full + force-recreate agent  
5. E compose up  
6. F readiness + vault_preflight + patch gha-deploy-shell  
7. G gh deploy watch  

При ошибке — матрица §10 в `reference-full-playbook.md`, не следующий шаг вслепую.
