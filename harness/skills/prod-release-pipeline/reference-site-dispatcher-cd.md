# Scheme B — Site dispatcher CD (pinned ssh_config)

Companion to [`reference-release-schemes.md`](reference-release-schemes.md).  
Не путать со схемой A (wrapper + JUMP/PROD vars).

**Язык:** русский. Fail-closed. Плейсхолдеры вместо IP/брендов.

---

## 0. Контракт

- Репозиторий: private `<repo>`
- Ветка publish/CD: `<ci-branch>` (часто `main`; не путать с PR-only CI)
- Workflow: `<workflow>` jobs: `check-build` → `publish` → optional `release`
- Environments:
  - `<env-pack>` — OCI validate + Forgejo publish (candidate only)
  - `<env-release>` — CD over SSH (needs mode)
- Registry: часто loopback `<registry>` на `<prod>` (Forgejo/Gitea)
- Remote: force-command **dispatcher**, не `PROD_REMOTE_WRAPPER`

Обычный зелёный PR ≠ релиз. Pack/CD только явными флагами.

---

## 1. Topology

| Роль | Назначение |
|------|------------|
| `<ci-vm>` | self-hosted Actions runner (build/push/smoke/ssh-client) |
| `<jump>` | jump / reverse-SSH listener к `<prod>` |
| `<prod>` | Docker + dispatcher + policy + runtime generations |
| `<edge>` | optional public HTTPS edge (DNS) — не обязательно SSH target |
| `<deploy-user>` | OS user на `<prod>` с force-command → dispatcher |

Маршрут SSH для CD живёт на **`<ci-vm>`**, root-owned:

- `<etc>/ssh_config` — Host alias `<ssh-alias>` (напр. `site-cd-target`)
- `<etc>/known_hosts`, public `IdentityFile`
- ProxyJump/ProxyCommand → `<jump>` → `127.0.0.1:<reverse-port>` / user `<deploy-user>`

В GitHub **нет** JUMP_SSH_*/PROD_SSH_* для этого контура.

---

## 2. GitHub vars / secrets

### Repo-level (job `if` gate для publish)

| Name | Смысл |
|------|--------|
| `SITE_OCI_VALIDATE` | `true` иначе publish не стартует |
| `SITE_FORGEJO_PUBLISH` | `true` вместе с предыдущим |

Environment-only флагов для `if` часто **недостаточно** — gate читает repo/org `vars`.

### `<env-pack>` и `<env-release>` (внутри job)

| Name | Смысл |
|------|--------|
| `SITE_PUBLIC_URL` | build-time origin; = policy.url |
| `SITE_INDEXING` | `true`/`false`; = policy.indexing |
| `SITE_POLICY` / `SITE_CONFIG` / `SITE_SCHEMA` | epochs; = policy на `<prod>` |
| `SITE_CD_MODE` | только `<env-release>`: `preflight` \| `deploy` \| `first-candidate`; **unset** = pack without target |
| `SITE_CD_SSH_PRIVATE_KEY` | secret; отдельный Site identity → ssh-agent |

Не использовать: `JUMP_*`, `PROD_SSH_*`, `PROD_REMOTE_*`, AI-layer key.

---

## 3. Flow

```text
push <ci-branch>
  check-build          # tests; no release authority
  publish              # if repo SITE_OCI_* + SITE_FORGEJO_*
      prepare offline context (URL/indexing)
      build → push candidate to <registry>
      private probe + same-digest smoke on <ci-vm>
      upload small Actions manifest (digest/sha/run/…)
  release              # if pack ok AND SITE_CD_MODE set
      optional STATUS wait (first-candidate)
      project key → ssh-agent
      ssh -F <etc>/ssh_config <ssh-alias> <verb>
         verb: preflight | submit | first-candidate
  <prod> dispatcher
      verify policy/admissions/provenance
      HOLD or pull digest + candidate smoke + generation switch
```

### Когда образ «идёт» на prod

Никогда сам. Passive digest в registry после `publish`.  
Pull/switch только после SSH verb + dispatcher OK.

---

## 4. Target authority

На `<prod>` (root-owned), типично:

| Path | Роль |
|------|------|
| `<etc>/release-policy.json` | package, epochs, url, indexing, workflow/compose pins |
| admissions / profiles | first-candidate, pull, ingress, … |
| dispatcher libexec | fixed verbs; hash-pinned native |
| generations | current/previous; rollback/HOLD in contract |

Policy.package должен совпадать с каноном registry (напр. loopback Forgejo), не со старым GHCR, иначе CD HOLD.

---

## 5. Standing profiles (qualification) — зачем

Root один раз аттестует **класс worker’а**, не каждый commit.
CI **не может** выписать себе authority; только сверяет standing file.

| File | Host | Route | Когда |
|------|------|-------|--------|
| `<etc>/publisher-profile.json` | `<ci-vm>` | `publisher` | `prepare` / pack |
| `<etc>/pull-profile.json` | `<prod>` | `pull` | CD pull на target |

Типичные поля: `worker` (host+Docker root/dev+engine/buildx+containerd),
`expires`, `pins` (workflow/Dockerfile/lockfile…), `baseline`, budgets/phases,
context ceilings. Проверка: `now < expires` **и** live `worker` == profile.

`HOLD: expired standing profile or worker identity drift` =
протух `expires` **или** сменился Docker/диск/hostname/containerd (не «просто
перезапуск job»).

### От чего защищает

- pack/push с **неаттестованного** runner (подмена CI VM / чужой Docker)
- тихий drift worker после апгрейда engine/диска без повторной квалификации
- бесконечный «вечный» permit без expiry
- (через `pins`) сборка при незапланированном изменении release workflow/recipe
  без root pin update

### Чего не делает

- не деплоит на `<prod>` и не заменяет dispatcher/policy
- не SSH-маршрут (это `ssh_config`)
- не GitHub `SITE_*` epochs

Продление только `expires` допустимо, если `worker`/pins ещё валидны.
Смена worker → **новый** profile (operator/root), не маскировать HOLD.

## 6. CI runner prerequisites (`<ci-vm>`)

| Item | Зачем |
|------|--------|
| `<etc>/ssh_config` + pub + known_hosts | CD route |
| `<etc>/publisher-profile.json` (standing, unexpired, matching worker) | pack gate |
| `FORGEJO_PUSH_TOKEN_FILE` (или аналог) в service env runner | publish push |
| token file mode 0600, readable by Actions user | no env-literal token in workflow |
| native buildx / resource slices per product playbook | OCI budget |

---

## 7. Отличия от схемы A (кратко)

- Маршрут SSH: runner file ≠ GitHub JUMP/PROD vars  
- Remote: dispatcher ≠ release-wrapper  
- Authority: target policy ≠ mostly CI+wrapper  
- Envs: pack/release split + explicit CD mode  
- Identity: отдельный product key  

Гибрид: только через [`reference-release-schemes.md`](reference-release-schemes.md) `parts:` — без подмены имён env.

---

## 8. Postmortem — ложный `HOLD: ssh failed` → Forgejo cutover (ucneftegaz-site)

Конкретный прогон Scheme B на `main` (Site CI pack+release). Сохранять как чеклист
диагностики: **текст HOLD в CI часто врёт про слой**.

### 8.1 Симптомы

| Где | Что видели |
|-----|------------|
| GitHub Actions `release` | `HOLD: ssh failed` за ~2–5 с после старта agent-скрипта |
| CI log | stderr SSH **глушится** (`command(..., stderr=DEVNULL)` → `Path(args[0]).name + " failed"` → буквально `ssh failed`) |
| Jump `sshd` | `Accepted publickey` с FP Site-ключа с IP `<ci-vm>` |
| Prod `auth.log` | `Accepted` для `<deploy-user>`, затем `sudo … ssh.py status` |
| Prod `ucneftegaz-site-cd.service` | `Main process exited, status=1` на `--bounded status` |

Вывод: канал SSH (agent → jump force-command `nc` → reverse `22205` → deploy-user) **живой**.
Падает **remote verb**, а не transport.

### 8.2 Проблема A — drift native vs policy.package

**Причина.** На `<prod>` hash-pinned native (`release-v2.py`) всё ещё имел:

- `PACKAGE = "ghcr.io/…"`
- `REF = "refs/heads/dev"`

а `release-policy.json` уже был Forgejo loopback:

- `package: "127.0.0.1:3000/robot-ci-push/ucneftegaz-site"`
- `mode: deploy`, workflow pin на `main`

`POLICY.package = exact(PACKAGE)` → `Target.__init__` → `Hold` → unit exit 1 → CI
видит только `HOLD: ssh failed`.

**Как нашли.** Сопоставить:

1. jump/target auth (ключ OK);
2. `journalctl -u ucneftegaz-site-cd` (status FAIL);
3. `grep '^PACKAGE\|^REF ' /usr/local/libexec/…-release-v2.py` vs policy JSON;
4. `NATIVE_SHA` в `…-ssh.py` vs `sha256sum` native.

**Как чинили.** Replace-not-wrap на target (root custody):

1. Установить актуальный `release-site.py` → `…-release-v2.py` (Forgejo `REGISTRY`/`PACKAGE`, `REF=main`);
2. Обновить `NATIVE_SHA` в `…-ssh.py` на новый digest;
3. Режим файлов root-owned, без group-write (custody check);
4. Бэкап предыдущих байтов (`*.bak-<oldsha>`).

После этого unit `status` стал `Deactivated successfully`, CI продвинулся дальше.

### 8.3 Проблема B — `HOLD: path not eligible`

**Причина.** Enrolled `generation.current.sha` отстоял от candidate на много
коммитов (harness / `.cursor` / symlink `120000` / повторные правки control-путей).

Два легальных пути compat:

| Путь | Условие | Почему не сработало |
|------|---------|---------------------|
| Presentation delta | каждый path из compare ∈ `presentation_path` | harness, deploy/, workflow, package.json, … — FAIL |
| Reviewed control transition | ровно 8 control-путей current→baseline, затем presentation-tail baseline→candidate | baseline (reviewed control revision) оставлял в tail снова control+symlink; leaf mode требует `100644`, а часть путей — `120000` |

Документ продукта: optional `transition` в policy — standing source fact, не «проглотить
любой diff». Пустой presentation-tail запрещён; baseline сам по себе не UI-релиз.

**Как нашли.** После зелёного SSH/status в логе release: `HOLD: path not eligible`
(`delta_digest`). `gh api …/compare/<current>...<candidate>` + классификация
presentation vs control.

### 8.4 Решение cutover (когда CD-delta закрыт)

Fail-closed: не ослаблять `presentation_path` / не маскировать HOLD.

Operator enroll уже собранного candidate (pack зелёный):

1. Manifest из Actions artifact (`image` / `image_config` / `build` / `sha`);
2. На `<prod>`: `docker login` pull-user → `docker pull <registry>/<owner>/<name>@sha256:<image>`;
3. `docker tag … <project>:<sha>` (`image_tag` = `PROJECT:sha`);
4. Переписать `generation.json` (current = identity из manifest, previous = старый current,
   `operation` = ровно 32 hex `[a-f0-9]{32}`);
5. `docker compose` с `SITE_IMAGE`, `SITE_CONFIG_DIR`, epochs, `SITE_SMOKE_PATH` —
   `up -d --no-deps --no-build --force-recreate stable candidate` (нужен root к
   `runtime.env` mode 0600; обычный deploy-user часто **не** читает env_file);
6. Smoke: `GET 127.0.0.1:3100<smoke_path>` + marker; `cat /app/.release-sha` == candidate sha.

Итог прогона: stable/candidate на Forgejo digest, smoke 200, generation enrolled на
candidate sha. CD через SSH для **этого** SHA обойдён осознанно (delta gate
закрыт историей main); дальнейшие релизы — только presentation-only от нового current
либо новая reviewed transition без symlink-ловушек.

### 8.5 Проблема C — `gh run rerun --failed` → `job identity or status`

**Симптом.** После зелёных check-build/publish повтор только failed release:
CI снова `HOLD: ssh failed` (~2–5 с). На target в stderr (если пишется):
`HOLD: job identity or status`.

**Причина.** `needs.publish.outputs.upstream|publisher` остаются с **attempt-1**.
`verify_run` читает jobs **текущего** attempt — у check-build/publish уже
**новые** `id`. `job(..., identifier=op["upstream"])` → FAIL.

**Что делать.** Не `gh run rerun --failed` для Site release.

| Действие | Когда |
|----------|--------|
| `gh run rerun <id>` **без** `--failed` (все jobs) | тот же SHA, нужны свежие SITE_* |
| Новый push на `main` | предпочтительно для полного pack+release |

**Как проверить.** Сверить `SITE_UPSTREAM`/`SITE_PUBLISHER` из лога release с
`gh api …/actions/runs/<id>/attempts/<N>/jobs` → `.id` для
`Site CI / check-build` и `Site CI / publish`.

### 8.6 Проблема D — `retained upload receipt: mode` после реального switch

**Симптом.** Stable уже на новом `:sha`, `generation.current` уже новый,
ledger `operations/<id>.json` уже `"status":"VERIFIED"`, но CI — failure /
`ssh failed`. На target: `HOLD: retained upload receipt: mode`.
Остаётся `state/pending.json` (`phase: SWITCHED`).

**Причина.** `finish(VERIFIED)` пишет ledger **до** `clean_release(obsolete)`.
Obsolete = `before.previous`. Если у того release `upload-receipt.json` имеет
`mode: "first-candidate"`, а `clean_release` валидирует receipt через
`OPERATION.mode = preflight|submit` → Hold. `pending.unlink()` не вызывается.

**Что делать (operator, fail-closed порядок):**

1. Убедиться: ledger VERIFIED + generation.current == stable `.release-sha` +
   local smoke `127.0.0.1:3100<smoke_path>` 200.
2. Удалить obsolete release dir
   `/srv/<project>/releases/<old-first-candidate-sha>/` (только этот SHA).
3. Снять `pending.json` **или** `local-recovery reconcile` (если cgroup/caps
   позволяют на хосте; из привилегированного docker/nsenter часто
   `invalid cgroup v2 membership`).
4. Не оставлять pending: следующий submit с **другим** op id даст
   `different pending operation; operator reconcile`.
5. Следующий зелёный CD — **новый** main commit (тот же SHA →
   `candidate identity equals current`).

**В коде (follow-up / control transition):** `clean_release` должен принимать
`mode: preflight|submit|first-candidate` на retained receipt. До merge —
только operator cleanup как выше.

### 8.7 Проблема E — target `VERIFIED`, CI `JSONDecodeError`

**Симптом.** На target OUT/journal: JSON
`{"status":"VERIFIED","sha":"…"}`. Generation и stable уже на candidate.
CI release: `HOLD: JSONDecodeError` (иногда снова маскируется как слой выше).

**Причина.** `observed()` на pull печатал
`sampled minimum free bytes: …` в **stdout**. SSH stdout = этот текст + JSON.
`ssh()` → `decoded(response)` падает. Deploy на сервере при этом **уже**
состоялся.

**Что делать.**

1. На target native: `print(..., file=sys.stderr)` для disk sample в `observed()`.
2. Обновить `NATIVE_SHA` в `…-ssh.py` + pin `dispatcher` в `pull-profile.json`
   (тот же digest).
3. Новый presentation-only push на `main` (не rerun --failed).
4. Проверка: `/tmp/site-cd-last.out` (если включён capture) = **только** JSON;
   sample — в `.err` / journal.

**Внимание.** Правка `deploy/site/release-site.py` в git — control path
(`CONTROL_CHANGES`). Presentation-only CD её не пронесёт: native на target
обновляют operator’ом + pin; merge в repo — через reviewed control transition.

### 8.8 Проблема F — `policy.url` / публичный домен ≠ proof этого CD-хоста

**Симптом.** В policy `url: "https://nftgz.ru"`, внешний `curl https://nftgz.ru/posts`
даёт 200 — создаётся ложное ощущение, что «сайт на CD-target обновлён».

**Факт.** Публичный A-record домена может указывать на **другую** машину
(другой IP / другой ingress), чем `<prod>` Site CD (`nftgzserver1-…`,
локальный compose + `127.0.0.1:3100`). Policy URL — канон продукта и
manifest-binding, **не** доказательство, что внешний DNS смотрит на этот host.

**Что считать proof деплоя на CD-target:**

| Проверка | Да | Нет |
|----------|----|-----|
| `docker ps` stable image `project:<candidate-sha>` | ✓ | |
| `docker exec … cat /app/.release-sha` == candidate | ✓ | |
| `generation.json` current.sha == candidate | ✓ | |
| `curl -fsS http://127.0.0.1:3100<smoke_path>` на **этом** host | ✓ | |
| CI release conclusion success + target JSON `VERIFIED` | ✓ | |
| `curl https://<policy.url>/…` с ноутбука | | ✗ (может быть другой edge) |

Перед отчётом «улетело на сервер» сверять DNS/egress IP target с A-record
публичного имени. Если не совпадают — явно писать: «CD-target OK; публичный
домен пока на другом хосте».

### 8.9 Диагностический порядок (полный git CD)

```text
1. CI HOLD текст (часто "ssh failed" / "JSONDecodeError")
2. Если "ssh failed" → НЕ крутить ключ первым:
     jump Accepted? target Accepted? unit --bounded status/submit exit?
3. Снять реальный remote HOLD:
     journalctl -u ucneftegaz-site-cd
     и/или /tmp/site-cd-last.err (если ssh.py пишет stderr native)
4. native PACKAGE/REF == policy.package / branch pin?
5. NATIVE_SHA == sha256sum release-v2.py == pull-profile.pins.dispatcher?
6. status OK → следующий HOLD:
     path not eligible | job identity | receipt mode | profile | …
7. rerun? только полный workflow / новый push — НЕ --failed
8. После submit: pending.json? ledger VERIFIED? generation? stable tag?
9. Smoke ТОЛЬКО на target localhost:3100 (+ .release-sha)
10. Публичный policy.url — отдельно от proof CD-host
11. compare current...candidate → presentation? transition? enroll?
```

### 8.10 Ловушки (сводка)

| Ловушка | Эффект | Что делать |
|---------|--------|------------|
| `stderr=DEVNULL` в CI `command()` | любой remote non-zero → `ssh failed` | читать journal / site-cd-last.err на target |
| `gh run rerun --failed` | `job identity or status` | полный rerun или новый commit |
| `observed()` print на target **stdout** | `JSONDecodeError` при живом VERIFIED | sample → stderr; pin native+profile |
| `clean_release` + receipt `first-candidate` | Hold после ledger VERIFIED; pending висит | снять obsolete release + pending; потом новый commit |
| Публичный `curl policy.url` | ложный «сайт обновлён» | proof = localhost:3100 + image tag + generation |
| Repo `SITE_OCI_VALIDATE` / `SITE_FORGEJO_PUBLISH` unset | publish `if` закрыт | GitHub vars (не только .env) |
| `SITE_CD_MODE` unset | pack без release | `preflight` / `deploy` / `first-candidate` |
| Standing pull/publisher profile expiry / pin drift | HOLD до/на pull | обновить profile (worker+pins+expires) |
| Policy.package GHCR при Forgejo publish | status/submit HOLD | native+policy один PACKAGE |
| Generation.operation не 32 hex | status HOLD после ручного enroll | ровно `[a-f0-9]{32}` |
| Compose от непривилегированного user | `permission denied` на root `runtime.env` | root / допустимый reader |
| postgres `memory.swap.max` ≠ 0 при effective_caps | unit/submit HOLD | swap.max=0 (MemorySwap=Memory в Docker) |
| Candidate residue / чужой pending | submit HOLD | убрать residue; reconcile свой op |

### 8.11 Что получилось (канон после полного git CD)

- Native на target = Forgejo PACKAGE + `main` REF; `NATIVE_SHA` ↔ bytes ↔
  `pull-profile.pins.dispatcher`.
- Policy.package = loopback Forgejo; mode `deploy` для submit.
- `observed()` disk sample на target → **stderr** (stdout = только JSON receipt).
- Generation.current = sha, который крутит stable; pending отсутствует после
  успешного finish.
- CD через git: presentation-only push на `main` → check-build → publish →
  release `VERIFIED` (без `--failed` rerun).
- Не смешивать Scheme A `JUMP_*`/`PROD_*` с Site release.
- Cutover/handoff: «CD delta закрыт → operator enroll», не «SSH сломан».
- Отчёт деплоя: proof на CD-host; публичный DNS — отдельная строка правды.
