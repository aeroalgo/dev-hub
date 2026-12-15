# HARD — Claude Code runtime adapter

Общая политика gate, verdict, ALLOW и repair-loop находится в
`harness/instructions/spawn-hard.md` и обязательна без изменений.

Claude Code transport overlay:

- запускай субагентов через `Agent` с canonical `subagent_type`;
- для gate-run передавай packed `BLOCKERS` / `ALLOW` / `VERIFY` sections;
- дождись завершения `Agent` перед обработкой verdict;

Этот overlay не дублирует общую политику и не может её ослабить.
