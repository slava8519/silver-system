# Series and Formats

Run commands with `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`) with vault-relative paths; clarify the vault only if ambiguous. One-off issues need only a template; a series groups issues of one editorial line (select by ID even if another report has a similar title).

- Create series: `report-series-create "Title" --template ID --cadence weekly --start YYYY-MM-DD --request-id KEY`.
- Read series and issues: `report-series-show SERIES_ID` and `report-list --series SERIES_ID --limit 5`.

Start date sets day 1 of period 1 (`daily`, `weekly`, `biweekly`, `monthly`, `quarterly`, `yearly`). Issues are prepared on owner command; the series calendar determines the next window.

## Issue Folders

Check `collection` in the series response: new `--series ID` issues save into `Reports/Collections/<collection>/` (default `Series-<series_id>`). The owner can set `collection` in the series Markdown frontmatter under `Settings/Formats/ReportSeries/` (e.g., `TeamDigest` — suggest a unique ASCII name <= 96 chars starting with a letter, using letters/digits/`-`/`_`, then re-read the series). `WeeklyReviews` is reserved for closed-plan weekly reviews.

One-off issues without a series save into `Reports/` (use returned `path` and ID). Changing `collection` affects only new issues; archived issues and their relative links require separate migration.

## Scheduled Preparation

For recurring runs use the client scheduler, specifying vault path (and CLI path), series ID, timezone, run time, and target state (draft for review vs finalized issue), confirming period 1 against owner intent (creating a series sets the calendar only).

At runtime get today's local date in the target timezone. `report-series-list --due-on YYYY-MM-DD` returns series whose period end date has arrived or passed (pass yesterday's date if only fully elapsed days count); for one series compare `nextEnd` in `report-series-show SERIES_ID` against the same cutoff. For upcoming meeting prep state the meeting date separately from the evidence window.

Prepare and review each due period using a `--request-id` derived from series ID + dates, then re-read the series or page 1 of issues (after gaps process missed periods within the allowed range; exit cleanly if nothing is due, or report exact missing data and stop to retry once records arrive).

## Create or Refine a Template

Read `report-template-show ID`. From a sample report distinguish permanent format rules from single-issue details; if an active format guide is supplied, preserve required headings, conditional rules, vocabulary, nesting, number formatting, and topic order. Author rules go into `guidance`, readers into `audience`, and skeleton into `body` (checking how it pastes into the delivery channel).

Create via stdin Markdown: `report-template-save "Title" --audience "Readers" --guidance "Rules" --body-file - --request-id KEY`. For a new version of an existing template add `--id ID --revision REV` from a fresh read, preserving unaffected rules (re-read and merge on conflict). Compare versions via `report-template-show ID --version N`; inspect an old issue's template version via `report-show ISSUE_ID --brief`.

Apply single-issue wording tweaks only to that issue; save a new template version when the owner changes future rules; fix underlying facts in their primary records via the record or planning skill.
