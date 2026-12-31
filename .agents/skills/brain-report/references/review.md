# Independent Issue Review

When multi-agent review is available, send one reviewer the draft, period, claim-to-source alignment, and needed excerpts, and another the draft, exact template version, audience, and prior series issue (if any). Reviewers return findings to the author; one author saves the issue file. In single-agent mode run both passes sequentially.

- **Fact check:** verify each key claim's content, date, units, conditions, and decision owner; trace summary/event claims back to primary sources; revise claims if a source was retracted or became an editorial comment/code example; flag unsupported causal links, missed period events, or stale status carryovers; verify partial measurements, completions, and promises separately.
- **Editorial check:** read as the recipient; check required/conditional headings, topic order, nesting, and consistent labels; ensure the opening sentence states the main point, action items have clear subjects, and agenda questions present a clear choice; verify grammar, expanded unfamiliar abbreviations, units, dates, and separation of author opinion from observation.

Each finding needs only the draft excerpt, violated rule or source line, and concrete fix. The author resolves discrepancies against template and source, re-reads edited sections with context, and narrows claims or leaves open questions when data is missing (reporting checks run, open questions, and participating reviewers on request).

After editing a finalized issue, re-read via `report-show ID`: the new revision reverts to `draft` — re-verify every citation before re-finalizing (approval time applies to the approved revision; direct Markdown edits also revert to draft; `approvalState: legacy` means timestamp lacks a content digest until explicit re-finalization stores one).

To add or fix citations pass the full ordered JSON array to `report-edit ID --revision REV --body-file - --sources-file "$SOURCES"` with Markdown on stdin (keep existing links via `{"keep":"keep value from report-show"}`; add new links via `{path, line, quote, claim?}`; an empty array clears all citations; omit `--sources-file` for body-only edits; verify via 0-based `report-source ID --index N`; UI: **Edit Sources**).

For published issues check `publicationState`: `current` = matches published text, `changed` = local revision differs from saved publication, `unknown` = original unavailable (`publishedBody` in `report-show ID` returns published text on divergence).
