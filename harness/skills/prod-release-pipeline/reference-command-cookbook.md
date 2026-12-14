# Prod release pipeline — command cookbook (scheme)

Подставь плейсхолдеры из операторского env/SSH config. Секреты — из files, не в чат.

```bash
ROOT="${APP_ROOT:?set APP_ROOT}"          # e.g. $HOME/<app>
REPO="$ROOT/repo"
ENVF="$ROOT/var/<app>-prod.env"
COMPOSE="docker compose --env-file $ENVF -f deploy/docker-compose.yml"
cd "$REPO"
```

---

## A. SSH / статус

```bash
ssh -o BatchMode=yes -o ConnectTimeout=20 <prod-alias> \
  'hostname; id; groups; docker version'

# на jump: reverse listener
ss -lntp | grep <reverse-port> || true
```

---

## B. Registry login + pull

```bash
# GHCR classic example — или docker login <own-registry>
docker logout ghcr.io || true
echo "$REGISTRY_TOKEN" | docker login <registry-host> -u <registry-user> --password-stdin

grep -E '^BACKEND_IMAGE=|^FRONTEND_IMAGE=' "$ENVF"
$COMPOSE pull backend frontend
```

403 на blob при Login Succeeded → не fine-grained GHCR PAT; либо свой registry.

---

## C. Host files

```bash
sudo mkdir -p /srv/<app>-data/review/config
sudo tee /srv/<app>-data/review/config/companies.json >/dev/null <<'EOF'
{"companies":[{"id":"1","name":"Bootstrap Org","inn":["0000000000"]}]}
EOF
sudo chmod 0644 /srv/<app>-data/review/config/companies.json

# extraction.json — local LLM service DNS inside compose network
cat > "$REPO/config/extraction.json" <<'EOF'
{
  "deterministic": {
    "column_synonyms": {"fio": ["ФИО"], "position": ["Должность"], "snils": ["СНИЛС"], "birth_date": ["Дата рождения"], "requested_program": ["Программа"], "customer_org": ["Организация"], "customer_inn": ["ИНН"]},
    "column_patterns": {"fio": ["фио"], "position": ["должность"], "snils": ["снилс"], "birth_date": ["дата рожд"], "requested_program": ["программа"], "customer_org": ["организация"], "customer_inn": ["инн"]},
    "applicant_fio_stop_phrases": ["итого", "всего"],
    "leaves_perimeter": false
  },
  "openai_compatible": [
    {
      "name": "local-llm",
      "base_url": "http://llm:11434",
      "chat_path": "v1/chat/completions",
      "model": "local-model:latest",
      "api_key": null,
      "timeout_seconds": 300,
      "verify_tls": true,
      "leaves_perimeter": false,
      "local_hosts": ["llm"],
      "required_pii": true,
      "use_json_schema": false,
      "extra_body": {"reasoning_effort": "none"}
    }
  ]
}
EOF

sudo mkdir -p /srv/<app>-data/review/{queue,quarantine,output,journal,cache,registry,oauth}
sudo mkdir -p /srv/<app>-data/signing/{ready,snapshots,archive,failed}
sudo chown -R 1000:1000 /srv/<app>-data/review /srv/<app>-data/signing

sudo chmod 755 /srv/<app>-secrets /srv/<app>-secrets/vault
sudo mkdir -p /srv/<app>-secrets/vault/render
sudo chown 1000:1000 /srv/<app>-secrets/vault/render
sudo chown root:root /srv/<app>-secrets/vault/role_id /srv/<app>-secrets/vault/secret_id
sudo chmod 444 /srv/<app>-secrets/vault/role_id
sudo chmod 400 /srv/<app>-secrets/vault/secret_id
```

---

## D. Vault first-boot

```bash
export VAULT_ROOT_TOKEN_FILE=/root/<app>-vault-recovery/root-token
export VAULT_ROLE_ID_FILE=/srv/<app>-secrets/vault/role_id
export VAULT_SECRET_ID_FILE=/srv/<app>-secrets/vault/secret_id

$COMPOSE up -d --no-deps vault
# init once / unseal from recovery — see vault-bootstrap runbook

ROOT_TOKEN=$(sudo cat "$VAULT_ROOT_TOKEN_FILE")
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault secrets enable -path=secret kv-v2 || true
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault auth enable approle || true
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault policy write backend-read - \
  < deploy/vault/policies/backend-read.hcl
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault write \
  auth/approle/role/backend policies=backend-read token_ttl=10m token_max_ttl=20m

# Полный набор ключей = все поля agent templates (см. ctmpl + config.hcl)
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault kv put secret/<path>/backend/static \
  KEY1=placeholder \
  KEY2=placeholder
# …добавь все required keys из templates

$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault read -field=role_id \
  auth/approle/role/backend/role-id | sudo tee "$VAULT_ROLE_ID_FILE" >/dev/null
$COMPOSE exec -T -e VAULT_TOKEN="$ROOT_TOKEN" vault vault write -field=secret_id -f \
  auth/approle/role/backend/secret-id | sudo tee "$VAULT_SECRET_ID_FILE" >/dev/null
sudo chmod 444 "$VAULT_ROLE_ID_FILE"
sudo chmod 0400 "$VAULT_SECRET_ID_FILE"

$COMPOSE up -d --force-recreate --no-build vault-agent
sleep 15
$COMPOSE ps vault-agent
$COMPOSE exec -T vault-agent sh -ec 'ls -la /vault/render/backend.env; stat -c %a /vault/render/backend.env'
```

Предпочтительно: JSON payload + `compose cp` + `kv put @/tmp/...`.

---

## E. Compose up

```bash
$COMPOSE up -d --no-build
$COMPOSE ps --format 'table {{.Name}}\t{{.Service}}\t{{.Status}}'
$COMPOSE logs --tail=120 backend
$COMPOSE logs --tail=80 vault-agent
```

---

## F. Release gates

```bash
mkdir -p "$ROOT/var/lib/<app>/backup"
export RELEASE_READINESS_INPUT="$ROOT/var/lib/<app>/backup/readiness-input.json"

python3 - <<'PY'
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))  # run from repo
from scripts.infra.backup_readiness import synthetic_input, evaluate_readiness, load_policy
out = Path.home() / "<app>" / "var/lib/<app>/backup/readiness-input.json"
# предпочтительно абсолютный путь из RELEASE_READINESS_INPUT
import os
out = Path(os.environ["RELEASE_READINESS_INPUT"])
data = synthetic_input()
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
report = evaluate_readiness(data, load_policy(Path("deploy/backup/policy.yaml")))
print(report["status"], report["cutover"])
raise SystemExit(0 if report["status"] == "PASS" else 2)
PY

python3 scripts/infra/backup_readiness.py \
  --input "$RELEASE_READINESS_INPUT" \
  --policy deploy/backup/policy.yaml \
  --report-format json | python3 -c 'import sys,json; r=json.load(sys.stdin); print(r["status"], r["cutover"]); raise SystemExit(0 if r["status"]=="PASS" else 2)'

VIP=$(docker inspect -f '{{range.NetworkSettings.Networks}}{{.IPAddress}}{{end}}' <project>-vault-1)
export VAULT_ADDR="http://${VIP}:8200"
export VAULT_ROLE_ID_FILE=/srv/<app>-secrets/vault/role_id
export VAULT_SECRET_ID_FILE=/srv/<app>-secrets/vault/secret_id
curl -sS -o /dev/null -w 'vault_health=%{http_code}\n' --max-time 5 "$VAULT_ADDR/v1/sys/health"
bash scripts/infra/vault_preflight.sh --probe
```

В `gha-deploy-shell.sh` должны быть те же `VAULT_ADDR` / `VAULT_*_FILE` / `RELEASE_READINESS_INPUT`.

Internal smoke edge (если TLS):

```bash
$COMPOSE exec -T edge wget -q -O /dev/null --no-check-certificate \
  https://127.0.0.1:8443/healthz
```

---

## G. CI deploy (локалка / agent)

```bash
gh workflow run "<workflow-name>" --ref <ci-branch> \
  -f deploy=true -f operation=deploy
gh run list --workflow=<workflow-file> --limit 5
gh run watch <run-id>
gh run view <run-id> --log-failed
```

---

## H. Post-up

```bash
$COMPOSE exec -T llm <llm-cli> list || true
# pull model when needed
# rotate live KV secrets via vault rotation runbook
# replace bootstrap companies.json with CRM export
```

---

## I. Health one-liner

```bash
$COMPOSE ps --format '{{.Service}} {{.Status}}' | sort
$COMPOSE exec -T backend true && echo backend_exec_ok
```

---

## J. Rollback

```bash
gh workflow run "<workflow-name>" --ref <ci-branch> \
  -f deploy=true -f operation=rollback
```

---

## С нуля за один проход

1. A SSH  
2. B pull  
3. C host files  
4. D Vault + recreate agent  
5. E up  
6. F gates + shell exports  
7. G CI deploy  

Ошибка → матрица в playbook, не следующий шаг вслепую.
