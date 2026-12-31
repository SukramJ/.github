# Security audit profile

Input for a security audit of this repository. It describes surfaces and assumptions, not
findings. Findings never go into this file.

## What it is

A reusable workflow and one Python script that check new and edited issues against the
issue forms of the calling repository, plus the default security policy. Eleven
repositories call the workflow from `main`, with a token that may write their issues.

## Who may do what

| Actor | May | Must not reach |
| --- | --- | --- |
| Anybody with a GitHub account | open and edit an issue | code execution in the job, other issues, text of their choice in the guard's name, downloads from other hosts |
| Owner, members, collaborators | write issues the guard leaves alone | |
| A calling repository | grant `issues: write`, supply its forms | |

## Entry points

| Entry point | Where | Protection expected |
| --- | --- | --- |
| Issue body, labels, state | `issue_guard.py`, through the API | data only, never shell text; bounded patterns |
| Links to uploaded files | `issue_guard.py` | GitHub's upload address only, limits on number, size and time |
| Issue forms of the caller | `.github/ISSUE_TEMPLATE/*.yml`, default branch | `yaml.safe_load` |
| Python packages | `issue-guard/requirements.txt` | fixed versions with hashes, wheels only |
| `main` of this repository | every caller runs it | pull request with green CI, no force push |

## Slices

1. Everything: both workflows, the script, the requirements.

## Accepted by decision

- Callers use `@main`: a fix reaches all of them at once. `main` is protected instead.

## Audit log

| Date | Commit | Slice |
| --- | --- | --- |
| 2026-12-31 | 342d8e4 | 1 |
