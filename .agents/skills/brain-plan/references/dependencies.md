# Milestones and Plan Scenarios

One dependency applies across all plans containing its tasks; tasks link by ID vault-wide.

1. Create a milestone via `task-create "title" --kind milestone --request-id KEY` (add `--due` only with agreed commitment; project/direction optional), then [add it to target plans](plans.md#composition-and-gantt).
2. If B depends on A's completion, read `task-dependency B` to inspect predecessors and successors. Add via `task-dependency B --add A --revision REV_B` or remove via `--remove A --revision REV_B` using B's read revision (re-read on conflict; show the cycle chain to the owner on cycle errors). Verify new `revision`, `predecessors`, `linkPath`/`linkLine` evidence, and history via `task-dependency B --history --limit 5`.
3. For "what changes if A finishes on DATE?" run `task-scenario A --forecast YYYY-MM-DD`, reporting forecast shifts, affected plans, and uncomputable rows with `path` (negative `slackDays` = days behind due date; positive = calendar buffer; completion requires separate evidence).
4. A milestone can land on the completion day of its latest predecessor; a dependent task preserves its calendar span between start and due date, floored by any later standalone estimate. Preview answers what-if questions without writing.
5. When instructed to save a whole scenario, page `--offset` and `--plans-offset`. If `protectedTotal > 0`, treat as read-only simulation: show `protected=true` rows (including manually cleared forecasts) — the agent cannot apply any part of such a scenario. After an explicit decision on a date [write it individually](schedule.md#how-to-change-a-date) and re-run, or let the owner apply the calculation in Gantt.
6. When instructed to save and zero protected rows exist, repeat with `--apply REV` from the scenario output (show fresh simulation on conflict), then verify `id`, `due`, `forecast`, and `completed` via `plan-show PLAN --task TASK` (`task-schedule TASK --history` stores shift reasons).
