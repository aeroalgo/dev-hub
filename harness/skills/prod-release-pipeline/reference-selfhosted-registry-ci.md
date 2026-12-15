# Variant: self-hosted loopback registry + CI VM

Обезличенный дополнительный вариант к Phase B (свой registry).  
Имена продуктов/хостов/репозиториев **не** фиксировать — только роли.

## Когда применять

- Образы нельзя (или не хотят) пушить во внешний registry (GHCR и аналоги).
- Build идёт на **self-hosted** runner рядом с registry.
- Prod забирает образы с **loopback** через reverse-SSH tunnel к машине registry.
- Orchestrator CI (GitHub Actions / аналог) остаётся внешним: статусы jobs видны там, тяжёлая сборка — у себя.

## Роли

| Роль | Смысл |
|------|--------|
| `<ci-host>` | Хост с registry и (опционально) KVM/QEMU |
| `<ci-vm>` | Изолированная VM на `<ci-host>` со вторым runner’ом приложения |
| `<registry>` | Container registry на loopback `<ci-host>` (часто `:3000`) |
| `<prod>` | Prod Docker host |
| `<jump>` | Jump / reverse-SSH к `<prod>` |
| `<orchestrator>` | Внешний CI (workflow stages) |
| `<robot-push>` | Учётка push в registry |
| `<robot-pull>` | Учётка pull на `<prod>` |

## Топология

```
<orchestrator>
    │  jobs: test/build → self-hosted labels
    │  job:  deploy   → hosted runner + SSH
    ▼
<ci-vm>  (self-hosted runner)
    docker build/push ──► <registry URL в VM>
                              │
                              │  (SLIRP gateway / loopback proxy / guestfwd*)
                              ▼
                         <registry> на <ci-host> loopback
                              ▲
                              │  reverse-SSH -R loopback:registry
                              │
                           <prod>  docker pull 127.0.0.1:<reg-port>/…
```

\* `guestfwd` в QEMU user-net **может** ломаться при sandbox `spawn=deny` у qemu-процесса — тогда не использовать; рабочий путь: SLIRP gateway хоста + при необходимости **loopback-proxy в VM** (socat/nginx), если registry в auth realm отдаёт `127.0.0.1`.

## Поток релиза

1. **Test / build** на `<ci-vm>` (labels self-hosted).
2. Push: `<registry>/<owner>/{backend,frontend}:sha-<commit>` + digest.
3. **Manifest** (часто на hosted runner): в image refs для prod **всегда** форма  
   `127.0.0.1:<reg-port>/<owner>/…:sha-<commit>@sha256:…`  
   (то, что видит `<prod>` через tunnel), даже если push шёл с другого URL внутри VM.
4. **Deploy job** на hosted runner: SSH → `<prod>` (через `<jump>`), положить manifest, вызвать `release-wrapper deploy`.
5. `<prod>`: `docker login 127.0.0.1:<reg-port>` как `<robot-pull>`, pull-by-digest, health/smoke.

Orchestrator **не** хранит слои образов; он возит только non-secret manifest и SSH-оркестрацию deploy.

## Подъём (чеклист)

### На `<ci-host>`

- [ ] Registry слушает loopback (или firewall только localhost).
- [ ] `insecure-registries` / TLS — по политике; для loopback HTTP часто insecure allowlist.
- [ ] Robot `<robot-push>` / `<robot-pull>` с минимальными правами.
- [ ] systemd (или аналог): reverse-SSH `-R 127.0.0.1:<reg-port>:127.0.0.1:<reg-port>` на `<prod>` (или на jump, если так задумано).
- [ ] Host-level application runner **не** дублировать те же labels, что у `<ci-vm>` (конфликт online).

### На `<ci-vm>`

- [ ] SSH с `<ci-host>` (hostfwd порт → `:22`); при потере ключа — inject pubkey через guestfish/virt-customize на остановленном диске.
- [ ] `loginctl enable-linger` для user systemd runner (иначе Offline после logout SSH).
- [ ] User в группе `docker`; после `usermod` — новый login / `newgrp`.
- [ ] Доступ к registry:
  - probe HTTP `200` с URL, который будет в `REGISTRY`;
  - если realm auth указывает на `127.0.0.1`, а registry на gateway — поднять **loopback proxy** в VM на тот же порт → gateway хоста.
- [ ] `insecure-registries` включает фактический `REGISTRY` host:port.
- [ ] Второй runner (не трогать чужой site/org runner в той же VM): отдельные dir, labels, unit.
- [ ] Env runner: `REGISTRY=…`, `REGISTRY_OWNER=<robot-push>`, путь к push-token (не печатать в чат).

### В workflow

- [ ] Build/push: `runs-on` = labels `<ci-vm>`; login по token-file на runner; **нет** внешнего registry host в tags.
- [ ] Manifest: image refs только loopback-форма для `<prod>`.
- [ ] Deploy: hosted + Environment approval; SSH secrets/vars; без `packages: write` внешнего registry.
- [ ] Assert в тестах workflow: запрещённый внешний registry host отсутствует в YAML.

## Типичные отказы

| Симптом | Причина | Что делать |
|---------|---------|------------|
| Runner Offline после SSH exit | нет linger у user systemd | `loginctl enable-linger <user>` |
| `permission denied` docker.sock | нет группы docker | usermod + re-login |
| curl registry `200`, `docker login` → `127.0.0.1:… connection refused` | auth realm = loopback VM | loopback-proxy в VM → gateway registry |
| QEMU crash / No route после guestfwd | sandbox spawn=deny | убрать guestfwd; SLIRP + proxy |
| Два runner с одними labels | host + VM | оставить один; снять второй с orchestrator UI |
| Deploy зелёный, образов нет | смотрели внешний registry | проверить loopback registry на `<ci-host>` и tunnel на `<prod>` |

## Антипаттерны

- Dual-path: GHCR «на всякий» + свой registry в одном workflow.
- Manifest с URL, доступным только из VM (gateway IP), на `<prod>` он не резолвится так же.
- Хранить registration token / robot token в чате или в git.
- Чинить pull fallback’ом `compose build` на prod.

## Связь с каноном skill

Основной hot loop и Phase A/C–G — в [`reference-full-playbook.md`](reference-full-playbook.md).  
Эта страница = **вариант Phase B**: loopback self-hosted registry + CI VM, без внешнего package registry.
