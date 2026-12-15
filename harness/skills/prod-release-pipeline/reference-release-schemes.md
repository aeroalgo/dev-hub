# Release schemes catalog (A / B) — hybrid specs

Две канонические схемы выкатки в одном skill-root. Использовать при
проектировании, сравнении и **гибридных** спеках (собрать новый контур из
кусков A+B без подмены чужих env/identity).

Имена хостов/бренды/IP **не** канон — роли и плейсхолдеры. Конкретика — из
env/SSH оператора или product docs.

| ID | Короткое имя | Канон-reference | Типичный продукт |
|----|--------------|-----------------|------------------|
| **A** | wrapper + manifest | [`reference-full-playbook.md`](reference-full-playbook.md) (+ cookbook, selfhosted) | AI Layer–style / compose+Vault |
| **B** | dispatcher + pinned ssh_config | [`reference-site-dispatcher-cd.md`](reference-site-dispatcher-cd.md) | public Site / CMS edge |

---

## Scheme A — wrapper + GitHub-routed SSH

```text
GHA workflow
  → Environment <env-name> (часто production)
  → vars JUMP_* / PROD_SSH_* + secret PROD_SSH_PRIVATE_KEY
  → SSH (маршрут собран из vars)
  → PROD_REMOTE_WRAPPER + PROD_REMOTE_MANIFEST
  → compose / readiness / vault gates on <prod>
```

| Ось | A |
|-----|---|
| Оркестратор | GitHub Actions |
| Где маршрут SSH | GitHub Environment vars |
| Ключ | `PROD_SSH_PRIVATE_KEY` (или аналог) |
| Remote entry | `<wrapper>` (`release-wrapper` / force-command shell) |
| Авторитет «ставить» | CI + wrapper gates (readiness/vault/…) |
| Образ | registry + digests в manifest/env |
| GitHub Environments | обычно одно `<env-name>` на deploy |

---

## Scheme B — dispatcher + runner-pinned ssh_config

```text
GHA workflow (check-build → publish → optional release)
  → repo vars: SITE_OCI_VALIDATE + SITE_FORGEJO_PUBLISH (job if gate)
  → Environment site-release-pack: epochs/URL → Forgejo candidate + smoke
  → Environment site-release + SITE_CD_MODE + SITE_CD_SSH_PRIVATE_KEY
  → ssh -F <etc>/ssh_config <alias>   # маршрут НЕ из JUMP_*/PROD_*
  → force-command dispatcher on <prod>
  → root policy + admissions → pull/switch generations
```

| Ось | B |
|-----|---|
| Оркестратор | GitHub Actions |
| Где маршрут SSH | root-owned `ssh_config` на **CI runner** (`<ci-vm>`) |
| Ключ | отдельный product secret (напр. `SITE_CD_SSH_PRIVATE_KEY`) → ssh-agent |
| Remote entry | dispatcher (fixed verbs: status/preflight/submit/…) |
| Авторитет «ставить» | **target** policy/admissions (HOLD), не «просто wrapper» |
| Образ | часто loopback Forgejo; package pin в policy |
| GitHub Environments | pack + release раздельно; CD только с явным mode |
| Квалификация worker | standing `publisher-profile` на `<ci-vm>`, `pull-profile` на `<prod>` (expiry+worker hash) |

Образ **не** «знает куда идти»: passive digest. Pull/switch решает dispatcher.

---

## Различия (для гибридных спеков)

| | **A** | **B** |
|--|-------|-------|
| Зачем так | гибкий remote deploy; маршрут крутится в GitHub | публичный/fail-closed; маршрут и identity изолированы |
| Можно ли смешать env | JUMP/PROD только для A | SITE_* / CD key только для B |
| Подставлять A-vars в B | **FORBIDDEN** — B их не читает | — |
| Подставлять B-vars в A | **FORBIDDEN** — A их не читает | — |
| Гибрид OK | напр. A-orchestration + B-registry pin | напр. B-dispatcher + A-readiness gate — только явной спекой |

### Правила гибрида

1. В спеке явно писать: `scheme: A|B|hybrid` и таблицу **каких кусков откуда**.
2. Не переносить имена env между схемами без rename+adapter в workflow.
3. Один SSH identity ≠ два продукта (B специально отделяет Site key от A).
4. «Где маршрут» выбрать одно: GitHub vars **или** runner `ssh_config` — не оба источника истины.
5. «Кто говорит HOLD»: wrapper-gates (A) **или** target policy (B) — в гибриде указать primary.

### Шаблон гибридной спеки (минимум)

```yaml
release_scheme: hybrid
parts:
  orchestration: A   # GHA stages / env name
  ssh_route: B       # runner ssh_config alias
  remote_entry: B    # dispatcher verbs
  authority: B       # target policy
  registry: B        # loopback forgejo | A ghcr/etc
  secrets:
    - from: B
      name: SITE_CD_SSH_PRIVATE_KEY   # example — product-specific
forbidden_reuse:
  - JUMP_SSH_* as Site route
  - PROD_REMOTE_WRAPPER as Site dispatcher
```

---

## Когда грузить что

| Триггер | Read |
|---------|------|
| A / AI Layer / wrapper / JUMP / PROD_REMOTE / production env | SKILL + full-playbook + cookbook (+ selfhosted on trigger) |
| B / Site CD / dispatcher / SITE_* / site-release / Forgejo candidate | SKILL + **этот файл** + [`reference-site-dispatcher-cd.md`](reference-site-dispatcher-cd.md) |
| B HOLD `ssh failed` / `path not eligible` / native≠policy / cutover / `job identity` / `JSONDecodeError` / receipt mode / публичный URL≠host | + [`reference-site-dispatcher-cd.md`](reference-site-dispatcher-cd.md) **§8 postmortem** (8.1–8.11) |
| hybrid / сравнить схемы / новый продукт «как …» | SKILL + **этот файл** (+ A и/или B reference по parts) |
