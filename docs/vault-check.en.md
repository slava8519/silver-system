---
type: doc
schema_version: 1
updated: 2026-11-28
status: implemented
---

# Vault integrity checks

[Русский](vault-check.md) · English

Run a check to see whether originals and links survived Inbox processing or manual edits in Obsidian. A full scan reads the selected vault and returns findings with paths and line numbers where available. The project compared three approaches based on their ability to find older damage, the cost of processing a queue and preservation of manual decisions.

## Comparing approaches

| Approach | What it finds | Cost and limits |
|---|---|---|
| Run a full scan before and after each intake operation and compare results | Distinguishes findings that appeared between the two runs | Reads the entire archive twice for every document. The owner might also edit a card between runs. |
| Verify the record when it is saved | Immediately identifies problems with this source’s receipt or original | Older missing originals or plan members could remain undiscovered until someone reads them. |
| Verify the saved source immediately, then scan the whole vault after processing a queue or on request | Checks individual writes and catches pre-existing problems in a full scan | Each full scan reads every managed original, including large attachments. It reports what could be verified at the time of the scan. |

The implementation uses the third approach. Batch and single-item intake both return a verification result after a successful write, including retries and owner clarifications. `check.scope` describes what was verified. The check reads Markdown files and attachments.

## What gets checked

| Area | Conditions checked |
|---|---|
| Saved original | Missing expected receipt or original, several archived files for one ID, or a mismatch between the file’s bytes and the SHA-256 in its filename. Binary attachments are also hashed. |
| Processing record | Malformed header or processing log, the start line of an interrupted review, or a batch quotation missing from its recorded line. A full scan also verifies target IDs and fact IDs. |
| Cards and plans | Invalid headers for recognized types, duplicate IDs, missing projects, areas, tasks or group members. Includes closed-plan snapshots, Gantt sections, task progress entries, forecast and completion history. For report issues it checks the evidence-section boundaries, each reference and the saved template version, verifying its contents when an original hash is available. |
| Quarterly project history | Paths and hashes of published quarterly files, ranges of moved lines and event markup. If another file still links to the quarter after its tracking reference disappears from the project, the finding identifies that file and line. |
| KR measurement evidence | In a full scan, the link and quotation for each primary measurement, baseline and individual criterion check. Verification accounts for renamed sources and shifted lines. Unavailable evidence identifies the KR journal line and saved source address. |
| Task progress evidence | Every sourced entry is checked against its saved quotation. A finding identifies the task card, journal line and source address. On the active OKR board, the list next to the total identifies tasks whose current evidence needs review and their contribution to each linked KR. |
| People and areas | Team membership, selected owner, the area of a fact, original quotations on person cards and explicitly saved intake rules for active areas. |

Checks use card IDs so a renamed person file remains linked to its fact. Corrected wording is checked against the original quotation. Closed plans are checked against their own snapshots. An open clarification question keeps its supporting citation and remains in Inbox.

Immediately after a write the check knows which receipt to expect. A missing receipt is a finding. During a full scan an archived file may legitimately exist before its receipt. In this case the scan verifies its bytes and checks that its ID is unambiguous.

Coverage includes managed cards, SHA-256-named originals and quarterly project history. To verify an older citation after archiving, follow its saved line link or run `report-source ID --index N` for the issue and compare the text. [Archiving rules](guide.en.md#quarterly-project-archive). Reading the source still matters for arbitrary hand-written Markdown links, what a decision means, and whether all relevant facts were captured. Empty areas, tasks without dates, people with identical names and multiple template versions are valid.

## Reproduce the check

Create a practice vault at a new path. It contains IT projects, personal notes and perfumery examples, with people, teams, sources and linked cards.

```sh
python3 examples/inbox_vault.py local/CheckPractice --teams
python3 -m second_brain --vault local/CheckPractice check
```

In this practice copy, duplicate an area file along with its YAML header. Run the check again. Each duplicate is reported with the other file’s path. Removing the extra practice copy clears these findings. Tests also cover missing originals, damaged receipts and hand edits. [Source checks](../tests/test_check_sources.py) · [Card checks](../tests/test_check_records.py)

The CLI and **Overview → Check vault** use the same operation. Run `check --snapshot new --limit 5` for a paginated scan. The result includes `checkedAt` and a `snapshot` ID. Pass the ID to `check --snapshot ID --limit 5 --offset 5` for the next page of the same scan. Browser pages retain its timestamp and ID. After correcting a file choose **Check again**. A standalone `check` reads the current state each time.

The user cache keeps the last eight results for each vault path, including timestamps, counts and findings with locations. Archived attachments and quotation text stay in the vault. If the cache is unavailable, the first page shows the completed result and explains that pagination will reread the files. The status is `ok` when the listed checks pass, `issues` when there are findings, and `incomplete` when the scan has incomplete access. A successful Inbox write returns its receipt regardless of the following check result. [Vault maintenance skill](../.agents/skills/brain-vault/SKILL.md#проверить-хранилище) · [CLI and HTTP checks](../tests/test_vault_check_interfaces.py)
