# SukramJ/.github

Shared GitHub tooling for the repositories of SukramJ and thingfabric.

## Issue guard

A reusable workflow that checks every new or edited issue against the repository's
own issue forms. It needs no per-repository configuration: everything it checks is
read from `.github/ISSUE_TEMPLATE/*.yml` of the calling repository.

| Rule | Read from the form |
| --- | --- |
| Every required checkbox is present and ticked | `checkboxes` options with `required: true` |
| Raw data is there as a file: uploaded, or pasted whole (text that parses as JSON or JSON lines, also in a code block); an excerpt does not count | `textarea` fields whose `id` starts with `raw_` |
| A diagnostic report a bridge generated stands in for the raw uploads; its text is not scanned for analysis prose | a `textarea` with `id: report` holding, as text or in an uploaded `.json` file, a schema marker: `go-fabric.diagreport/v1` (go-fabric's hosts), `go-bridgeui.diagreport/v1`, `openccu-loom.report/v1` |
| The comment is in German | form file name ends in `_de.yml` |

On a violation the issue is labelled `invalid-template` and gets one explanatory comment.
When raw data is missing, the comment explains step by step how to add it and repeats the
`description` of each missing field, because GitHub does not show it when an issue is edited.
Write these descriptions so that they stand on their own.
It is also closed as not planned, unless raw data is all that is missing: then it stays
open. When the reporter edits the issue and it is complete, the label goes and an issue
the guard closed is reopened. A body containing an analysis (cause, diagnosis,
proposed fix) is labelled `ai-analysis-not-used` and gets one notice that such content
is not used. Issues by the owner, members and collaborators, transferred issues and
issues labelled `skip-template-check` are left alone.

### Generated reports

A host that opens an issue from a diagnostic report opens the issue form with the
report in its `report` field, never a free body (a free body is `bypassed`):
`https://github.com/<owner>/<repo>/issues/new?template=bug_report.yml&title=<title>&report=<text>`.
The reporter still ticks the checklist and describes what they observed; the report
stands in for the raw uploads, so the form must not mark the `raw_` fields
`required` (the guard enforces them when no report is there).

### Using it

Add `.github/workflows/issue-guard.yml` to a repository:

```yaml
name: Issue guard

# yamllint disable-line rule:truthy
on:
  issues:
    types: [opened, edited, reopened]

permissions:
  issues: write
  contents: read

jobs:
  guard:
    uses: SukramJ/.github/.github/workflows/issue-guard.yml@main
    with:
      auto_close: ${{ vars.AUTO_CLOSE_INVALID_TEMPLATE || 'true' }}
```

Set the repository variable `AUTO_CLOSE_INVALID_TEMPLATE` to `false` to label and
comment without closing.

A repository that requires actions pinned by commit SHA (the repository setting
`sha_pinning_required`, or a pin check in its CI) calls a tagged commit instead of
`@main`:

```yaml
    uses: SukramJ/.github/.github/workflows/issue-guard.yml@<40-hex sha> # vX.Y.Z
```

The actions inside the reusable workflow are pinned the same way. The guard script
itself is still checked out from `main`.

### Development

```sh
pip install -r tests/requirements.txt
ruff check issue-guard tests && ruff format --check issue-guard tests
pytest -q tests
```

The packages the guard installs are fixed with hashes in `issue-guard/requirements.txt`,
those of the tests in `tests/requirements.txt`. Every calling repository runs what is on
`main`, so a change goes through a pull request with a green CI.
