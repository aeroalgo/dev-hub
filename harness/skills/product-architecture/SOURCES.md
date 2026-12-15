# Sources

Stack-agnostic architecture pack synthesized for DevHub. Not a vendor fork; adapted principles and checklists.

## Primary (agent skills)

| Source | URL | What we took |
|--------|-----|--------------|
| mulosbron/software-architecture-skills | https://github.com/mulosbron/software-architecture-skills | Opinionated defaults, boundaries, DoD; monolith-first; broker/storage/idempotency/ADR/C4 decision style |
| rmsaitam/skill-system-design | https://github.com/rmsaitam/skill-system-design · skills.sh | Staged engagement, measurable NFR/SLO, capacity formulas, traceable SYSTEM-DESIGN artifact |
| MichaelWeissDEV/owl-registry `system-architecture-design` | https://github.com/MichaelWeissDEV/owl-registry | PACELC, outbox, modular monolith rules, C4/ADR framing |
| muthub-ai/c4-skills | https://github.com/muthub-ai/c4-skills | C4 + ADR scribe roles (what vs why) |
| majiayu000 system-design-analysis | https://github.com/majiayu000/claude-skill-registry · agentskills.in | Topic matrix (LB, cache, shard, replica, queues, auth, resilience, monitoring) |

## skills.sh / related

| Skill | URL |
|-------|-----|
| system-design (rmsaitam) | https://www.skills.sh/rmsaitam/skill-system-design/system-design |
| software-architect (lev-os) | https://www.skills.sh/lev-os/agents/software-architect |
| solution-architecture (j4flmao) | https://www.skills.sh/j4flmao/agent-skills/solution-architecture |
| oma-architecture (first-fluke) | https://www.skills.sh/first-fluke/oh-my-agent/oma-architecture |

## Learning / reference (not loaded by default)

| Source | URL |
|--------|-----|
| system-design-primer | https://github.com/donnemartin/system-design-primer |
| system-design-101 | https://github.com/ByteByteGoHq/system-design-101 |
| awesome-system-design | https://github.com/madd86/awesome-system-design |
| MADR | https://github.com/adr/madr |
| Backend engineering handbook — scalability building blocks | https://thevijayjoshi.github.io/backend-engineering-handbook/part-5-distributed-and-scale/ch29-scalability-building-blocks |

## Explicitly not copied

- Cloud-console runbooks and vendor CLI snippets as primary teaching material
- Framework folder templates sold as "the architecture"
- Interview-only puzzle dumps without product DoD
