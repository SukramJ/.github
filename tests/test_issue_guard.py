"""Tests for the issue guard."""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.error import HTTPError

import issue_guard
import pytest

BUG_FORM = """
name: Bug report
body:
  - type: checkboxes
    attributes:
      label: I agree to the following
      options:
        - label: I have read the [documentation](https://example.org)
          required: true
        - label: I am running the latest release
          required: true
        - label: I have attached the raw data
          required: true
        - label: This is not a feature request
          required: true
  - type: textarea
    id: problem
    attributes:
      label: The problem
  - type: textarea
    id: raw_log
    attributes:
      label: Debug log
  - type: textarea
    id: raw_values
    attributes:
      label: Device values
  - type: textarea
    id: extra
    attributes:
      label: Additional information
"""

FEATURE_FORM = """
name: Feature request
body:
  - type: textarea
    id: idea
    attributes:
      label: Your idea
"""

UPLOAD = "https://github.com/user-attachments/files/123/keba.log"


@pytest.fixture
def forms(tmp_path: Path) -> list[issue_guard.IssueForm]:
    """Write an English and a German bug form plus a feature form and load them."""
    (tmp_path / "bug_report.yml").write_text(BUG_FORM, encoding="utf-8")
    (tmp_path / "bug_report_de.yml").write_text(
        BUG_FORM.replace("The problem", "Das Problem").replace("Additional information", "Weitere Angaben"),
        encoding="utf-8",
    )
    (tmp_path / "feature_request.yml").write_text(FEATURE_FORM, encoding="utf-8")
    (tmp_path / "config.yml").write_text("blank_issues_enabled: false\n", encoding="utf-8")
    return issue_guard.load_forms(tmp_path)


def _body(*, ticked: bool = True, log: str = UPLOAD, values: str = UPLOAD, problem: str = "The problem") -> str:
    mark = "x" if ticked else " "
    return (
        "### I agree to the following\n\n"
        f"- [{mark}] I have read the documentation\n"
        f"- [{mark}] I am running the latest release\n"
        f"- [{mark}] I have attached the raw data\n"
        f"- [{mark}] This is not a feature request\n\n"
        f"### {problem}\n\nThe wallbox stops charging after an hour.\n\n"
        f"### Debug log\n\n{log}\n\n"
        f"### Device values\n\n{values}\n\n"
        "### Additional information\n\n_No response_\n"
    )


def test_load_forms_reads_raw_fields_and_language(forms: list[issue_guard.IssueForm]) -> None:
    """Read raw_ fields, required checkboxes and the language from the file name; skip config.yml."""
    by_name = {form.path.name: form for form in forms}
    assert set(by_name) == {"bug_report.yml", "bug_report_de.yml", "feature_request.yml"}
    bug = by_name["bug_report.yml"]
    assert bug.raw_fields == ("debug log", "device values")
    assert bug.raw_titles == ("Debug log", "Device values")
    assert bug.required_checkboxes[0] == "i have read the documentation"
    assert bug.language == "en"
    assert by_name["bug_report_de.yml"].language == "de"


def test_complete_report_passes(forms: list[issue_guard.IssueForm]) -> None:
    """A complete report through the form has no violation."""
    check = issue_guard.check_issue_body(_body(), forms=forms)
    assert check is not None
    assert check.ok


def test_pasted_excerpt_is_not_raw_data(forms: list[issue_guard.IssueForm]) -> None:
    """A pasted log excerpt in a raw_ field is a no-raw-data violation naming that field."""
    check = issue_guard.check_issue_body(_body(log="```\nERROR timeout\n```"), forms=forms)
    assert check is not None
    assert check.violations == ("no-raw-data",)
    assert check.missing_raw_fields == ("Debug log",)


@pytest.mark.parametrize(
    "pasted",
    [
        '{"schema_version": "1.0", "health": {"ok": true}}',
        '```json\n{\n  "schema_version": "1.0",\n  "health": {}\n}\n```',
        '~~~\n{"last_seq": 2, "records": [{"seq": 1}]}\n~~~',
        '{"seq": 1, "msg": "a"}\n{"seq": 2, "msg": "b"}\n',
        '[{"seq": 1}, {"seq": 2}]',
        'The dump:\n\n```\n{"schema_version": "1.0"}\n```\n\nTaken after the restart.',
        '````json\n{"msg": "a ``` in a value"}\n````',
    ],
)
def test_file_pasted_whole_is_raw_data(forms: list[issue_guard.IssueForm], pasted: str) -> None:
    """A JSON or JSON lines file pasted whole counts like an upload."""
    check = issue_guard.check_issue_body(_body(log=pasted, values=pasted), forms=forms)
    assert check is not None
    assert check.ok


@pytest.mark.parametrize(
    "pasted",
    [
        '{"schema_version": "1.0", "health": {"ok": tr',
        '```json\n{"schema_version": "1.0",\n...\n}\n```',
        '"records": [{"seq": 1}]',
        '{"seq": 1}\nERROR timeout',
        "42",
        "[]",
        "{}",
        '["a", "b"]',
        "null",
    ],
)
def test_cut_or_empty_json_is_not_raw_data(forms: list[issue_guard.IssueForm], pasted: str) -> None:
    """Text that does not parse, or holds no record, is no file."""
    check = issue_guard.check_issue_body(_body(log=pasted), forms=forms)
    assert check is not None
    assert check.missing_raw_fields == ("Debug log",)


def test_missing_raw_data_alone_does_not_close(forms: list[issue_guard.IssueForm]) -> None:
    """Only the checklist and the form itself close an issue."""
    for body, closes in (
        (_body(log="_No response_"), False),
        (_body(log="_No response_", ticked=False), True),
        ("## Bug\n\nIt fails.", True),
        (_body(), False),
    ):
        check = issue_guard.check_issue_body(body, forms=forms)
        assert check is not None
        assert check.closes is closes


def test_analysis_scan_skips_pasted_files(forms: list[issue_guard.IssueForm]) -> None:
    """Words in a pasted log are not the reporter's; the same words around it are."""
    log = '{"msg": "root cause unknown, suggested fix: retry"}'
    body = _body(log=log)
    form = issue_guard.match_form(body, forms)
    assert issue_guard.detect_analysis(body)
    scanned = issue_guard.without_pasted_files(body, form)
    assert not issue_guard.detect_analysis(scanned)
    assert "### Device values" in scanned

    prose = _body(log=log, problem="The problem\n\nRoot cause: X. Suggested fix: Y.")
    assert issue_guard.detect_analysis(issue_guard.without_pasted_files(prose, form))
    excerpt = _body(log="root cause: X, suggested fix: Y")
    assert issue_guard.detect_analysis(issue_guard.without_pasted_files(excerpt, form))


class _FakeIssue:
    """The parts of a PyGithub issue the guard uses."""

    pull_request = None

    def __init__(self, body: str) -> None:
        self.body = body
        self.state = "open"
        self.state_reason: str | None = None
        self.labels: list[SimpleNamespace] = []
        self.comments: list[SimpleNamespace] = []

    def get_labels(self) -> list[SimpleNamespace]:
        return self.labels

    def get_comments(self) -> list[SimpleNamespace]:
        return self.comments

    def get_events(self) -> list[SimpleNamespace]:
        return []

    def add_to_labels(self, name: str) -> None:
        self.labels.append(SimpleNamespace(name=name))

    def remove_from_labels(self, name: str) -> None:
        self.labels = [label for label in self.labels if label.name != name]

    def create_comment(self, body: str) -> None:
        self.comments.append(SimpleNamespace(body=body, user=SimpleNamespace(login="github-actions[bot]")))

    def edit(self, *, state: str, state_reason: str | None = None) -> None:
        self.state, self.state_reason = state, state_reason


def test_main_leaves_an_issue_without_raw_data_open(
    forms: list[issue_guard.IssueForm], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing data gets label and comment, pasting the file clears the label, a free body still closes."""
    issue = _FakeIssue(_body(log="_No response_"))
    repo = SimpleNamespace(get_issue=lambda _number: issue, get_label=lambda name: name)
    github = SimpleNamespace(
        Auth=SimpleNamespace(Token=lambda token: token),
        Github=lambda auth: SimpleNamespace(get_repo=lambda _name: repo),
        GithubException=RuntimeError,
    )
    monkeypatch.setitem(sys.modules, "github", github)
    monkeypatch.setattr(issue_guard, "load_forms", lambda: forms)
    for name, value in {"GITHUB_TOKEN": "t", "REPO_NAME": "o/r", "ISSUE_NUMBER": "1", "AUTO_CLOSE": "true"}.items():
        monkeypatch.setenv(name, value)

    issue_guard.main()
    assert issue.state == "open"
    assert [label.name for label in issue.labels] == ["invalid-template"]
    assert len(issue.comments) == 1
    assert "Closed" not in issue.comments[0].body
    assert "reopened" not in issue.comments[0].body

    issue.body = _body(log='{"records": [{"msg": "root cause unknown, suggested fix: retry"}]}')
    issue_guard.main()
    assert issue.state == "open"
    assert issue.labels == []

    issue = _FakeIssue("## Bug\n\nIt fails.")
    issue_guard.main()
    assert issue.state == "closed"
    assert "Closed" in issue.comments[0].body


def test_upload_in_another_field_does_not_count(forms: list[issue_guard.IssueForm]) -> None:
    """Each raw_ field needs its own upload; one file elsewhere does not satisfy the other."""
    check = issue_guard.check_issue_body(_body(values="_No response_"), forms=forms)
    assert check is not None
    assert check.missing_raw_fields == ("Device values",)


def test_unchecked_boxes(forms: list[issue_guard.IssueForm]) -> None:
    """Unticked required boxes are reported."""
    check = issue_guard.check_issue_body(_body(ticked=False), forms=forms)
    assert check is not None
    assert "unchecked" in check.violations
    assert len(check.unchecked_labels) == 4


def test_free_body_is_bypassed(forms: list[issue_guard.IssueForm]) -> None:
    """A body with none of the form's headings was composed outside the form."""
    check = issue_guard.check_issue_body("## Bug\n\nThe likely cause is X.", forms=forms)
    assert check is not None
    assert check.violations == ("bypassed",)


def test_rewritten_checklist(forms: list[issue_guard.IssueForm]) -> None:
    """A checklist with reworded items is flagged even when the headings match."""
    body = (
        _body()
        .replace("I am running the latest release", "latest-ish")
        .replace("I have attached the raw data", "data on request")
    )
    check = issue_guard.check_issue_body(body, forms=forms)
    assert check is not None
    assert "rewritten" in check.violations


def test_german_form_is_matched(forms: list[issue_guard.IssueForm]) -> None:
    """A body with the German headings is answered in German."""
    body = _body(problem="Das Problem").replace("Additional information", "Weitere Angaben")
    check = issue_guard.check_issue_body(body, forms=forms)
    assert check is not None
    assert check.language == "de"


def test_feature_request_is_not_checked(forms: list[issue_guard.IssueForm]) -> None:
    """A body matching a form without checkboxes and raw fields is left alone."""
    assert issue_guard.check_issue_body("### Your idea\n\nA dark mode.", forms=forms) is None


def test_no_forms_no_check(tmp_path: Path) -> None:
    """A repository without issue forms is not checked."""
    assert issue_guard.check_issue_body("anything", forms=issue_guard.load_forms(tmp_path)) is None


def test_detect_analysis_needs_two_markers() -> None:
    """One phrase is ordinary prose; two mark an analysis."""
    assert issue_guard.detect_analysis("It seems that the wallbox resets.") == []
    assert issue_guard.detect_analysis("The likely cause is a timeout. A minimal fix would be a retry.") != []
    assert issue_guard.detect_analysis("Die wahrscheinliche Ursache ist X. Lösungsvorschlag: Y.") != []


def test_template_comment_lists_missing_fields_and_policy() -> None:
    """The comment names the missing raw fields and links the repository's own policy."""
    check = issue_guard.TemplateCheck(
        language="en", violations=("no-raw-data",), missing_raw_fields=("debug log",), raw_fields=("debug log",)
    )
    comment = issue_guard.format_template_comment(check, repo_name="SukramJ/go-keba2mqtt", auto_closed=True)
    assert issue_guard.TEMPLATE_COMMENT_MARKER in comment
    assert "  - debug log" in comment
    assert "SukramJ/go-keba2mqtt/blob/HEAD/AI_POLICY.md#stop--hard-precondition-for-bug-reports" in comment
    assert "reopened automatically" in comment


HELP_FORM = """
body:
  - type: checkboxes
    attributes:
      label: Ich bestätige
      options:
        - label: Ich habe die Rohdaten angehängt
          required: true
  - type: textarea
    id: report
    attributes:
      label: Diagnosebericht
      description: Unter Berichte erstellen.
  - type: textarea
    id: raw_dump
    attributes:
      label: Diagnose-Dump (`.json`)
      description: |
        1. **Diagnose** öffnen.
        2. Herunterladen.
  - type: textarea
    id: raw_log
    attributes:
      label: Protokoll
      description: Seite Protokoll öffnen.
"""


def test_comment_explains_how_to_add_what_is_missing(tmp_path: Path) -> None:
    """The steps come with the form's instructions, which GitHub hides once the form is sent."""
    (tmp_path / "bug_report_de.yml").write_text(HELP_FORM, encoding="utf-8")
    body = (
        "### Ich bestätige\n\n- [x] Ich habe die Rohdaten angehängt\n\n"
        "### Diagnosebericht\n\n_No response_\n\n"
        "### Diagnose-Dump (`.json`)\n\n_No response_\n\n"
        f"### Protokoll\n\n{UPLOAD}\n"
    )
    check = issue_guard.check_issue_body(body, forms=issue_guard.load_forms(tmp_path))
    assert check is not None
    assert check.violations == ("no-raw-data",)
    comment = issue_guard.format_template_comment(check, repo_name="SukramJ/x", auto_closed=False)
    assert "„Diagnose-Dump (`.json`)“" in comment
    assert "<summary>Anleitung: Diagnose-Dump (.json)</summary>\n\n1. **Diagnose** öffnen.\n2. Herunter" in comment
    assert "<summary>Anleitung: Diagnosebericht</summary>\n\nUnter Berichte erstellen." in comment
    assert "Seite Protokoll öffnen." not in comment, "the log is there, so its instructions are noise"
    assert "{" not in comment


def test_bypassed_comment_has_no_steps_for_editing(forms: list[issue_guard.IssueForm]) -> None:
    """A bypassed report starts over through the form, so steps for editing would contradict it."""
    check = issue_guard.check_issue_body("The wallbox stops.", forms=forms)
    assert check is not None
    assert check.missing_raw_fields
    comment = issue_guard.format_template_comment(check, repo_name="SukramJ/x", auto_closed=True)
    assert "How to add" not in comment


def test_bypassed_comment_asks_for_new_issue() -> None:
    """A bypassed report is asked to start over through the form, in German for a German form."""
    check = issue_guard.TemplateCheck(language="de", violations=("bypassed",))
    comment = issue_guard.format_template_comment(check, repo_name="SukramJ/x", auto_closed=False)
    assert "neues Issue" in comment
    assert "SukramJ/x/issues/new/choose" in comment


def test_ai_comment_languages() -> None:
    """The AI notice exists in both languages and carries its marker."""
    assert "not used" in issue_guard.format_ai_comment(language="en")
    assert "nicht verwendet" in issue_guard.format_ai_comment(language="de")
    assert issue_guard.AI_COMMENT_MARKER in issue_guard.format_ai_comment(language="de")


def test_exempt() -> None:
    """Owners, members, collaborators and the skip label are exempt."""
    assert issue_guard.is_exempt(author_association="OWNER", labels=[])
    assert issue_guard.is_exempt(author_association="NONE", labels=[issue_guard.SKIP_LABEL])
    assert not issue_guard.is_exempt(author_association="NONE", labels=["bug"])


REPORT_FORM = BUG_FORM.replace(
    """  - type: textarea
    id: extra""",
    """  - type: textarea
    id: report
    attributes:
      label: Diagnostic report
  - type: textarea
    id: extra""",
)

REPORT = (
    "## Diagnostic report: connection — `init-timeout`\n\n"
    "| Report | `go-bridgeui.diagreport/v1` · connection-1 · public |\n\n"
    "### Steps\n\n| # | Step | Result |\n| --- | --- | --- |\n| 1 | connect | failed |\n\n"
    "<details><summary>Diagnostic report (public, JSON)</summary>\n\n```json\n"
    '{"schema": "go-bridgeui.diagreport/v1", "summary": "The likely cause is X. A minimal fix would be Y."}\n'
    "```\n</details>\n"
)


@pytest.fixture
def report_forms(tmp_path: Path) -> list[issue_guard.IssueForm]:
    """Write a bug form with a report field and load it."""
    (tmp_path / "bug_report.yml").write_text(REPORT_FORM, encoding="utf-8")
    return issue_guard.load_forms(tmp_path)


def _report_body(*, report: str, log: str = "_No response_", values: str = "_No response_") -> str:
    return _body(log=log, values=values).replace(
        "### Additional information", f"### Diagnostic report\n\n{report}\n\n### Additional information"
    )


def test_load_form_reads_report_field(report_forms: list[issue_guard.IssueForm]) -> None:
    """The textarea with id report is the report field; it is no raw field."""
    form = report_forms[0]
    assert form.report_field == "diagnostic report"
    assert form.report_title == "Diagnostic report"
    assert form.raw_fields == ("debug log", "device values")


def test_report_replaces_raw_uploads(report_forms: list[issue_guard.IssueForm]) -> None:
    """A generated report in its field satisfies the raw data, also across its own headings."""
    check = issue_guard.check_issue_body(_report_body(report=REPORT), forms=report_forms)
    assert check is not None
    assert check.ok, check.violations


def test_report_field_needs_the_schema(report_forms: list[issue_guard.IssueForm]) -> None:
    """Text without the schema marker is no report: the uploads are still required."""
    check = issue_guard.check_issue_body(_report_body(report="ERROR timeout, see above"), forms=report_forms)
    assert check is not None
    assert check.violations == ("no-raw-data",)
    assert check.report_title == "Diagnostic report"
    comment = issue_guard.format_template_comment(check, repo_name="SukramJ/x", auto_closed=True)
    assert "diagnostic report" in comment


def test_schema_outside_the_report_field_counts_not(report_forms: list[issue_guard.IssueForm]) -> None:
    """The marker pasted into another field does not stand in for the report."""
    body = _report_body(report="_No response_").replace(
        "The wallbox stops charging", "go-bridgeui.diagreport/v1 The wallbox stops charging"
    )
    check = issue_guard.check_issue_body(body, forms=report_forms)
    assert check is not None
    assert "no-raw-data" in check.violations


def test_analysis_scan_skips_the_report(report_forms: list[issue_guard.IssueForm]) -> None:
    """The report's own text is not analysis prose; the reporter's text still is."""
    body = _report_body(report=REPORT)
    form = issue_guard.match_form(body, report_forms)
    assert issue_guard.detect_analysis(body) != []
    assert issue_guard.detect_analysis(issue_guard.without_report(body, form)) == []
    prose = body.replace("The wallbox stops charging", "The likely cause is X. A minimal fix would be Y.")
    assert issue_guard.detect_analysis(issue_guard.without_report(prose, form)) != []
    assert issue_guard.without_report(body, None) == body


@pytest.mark.parametrize("marker", ["go-fabric.diagreport/v1", "go-bridgeui.diagreport/v1", "openccu-loom.report/v1"])
def test_every_report_schema_replaces_raw_uploads(report_forms: list[issue_guard.IssueForm], marker: str) -> None:
    """A report of every generating family stands in for the raw uploads."""
    report = REPORT.replace("go-bridgeui.diagreport/v1", marker)
    check = issue_guard.check_issue_body(_report_body(report=report), forms=report_forms)
    assert check is not None
    assert check.ok, check.violations


@pytest.mark.parametrize("marker", ["go-fabric.diagreport", "other.diagreport/v1", "openccu-loom.reports/v1"])
def test_unknown_schema_is_no_report(report_forms: list[issue_guard.IssueForm], marker: str) -> None:
    """A marker of no known family, or one without a version, is no report."""
    report = REPORT.replace("go-bridgeui.diagreport/v1", marker)
    check = issue_guard.check_issue_body(_report_body(report=report), forms=report_forms)
    assert check is not None
    assert check.violations == ("no-raw-data",)


REPORT_UPLOAD = "https://github.com/user-attachments/files/456/ccu-1.public.json"


@pytest.mark.parametrize(
    ("content", "violations"),
    [
        (b'{"schema": "openccu-loom.report/v1"}', ()),
        (b'{"schema": "go-fabric.diagreport/v1"}', ()),
        (b'{"schema_version": "1.0"}', ("no-raw-data",)),
        (b'{"schema": "other.report/v1"}', ("no-raw-data",)),
        (b'{"note": "openccu-loom.report/v1"}', ("no-raw-data",)),
        (b'["openccu-loom.report/v1"]', ("no-raw-data",)),
        (b"openccu-loom.report/v1", ("no-raw-data",)),
        (b"\xff\xfe\x00", ("no-raw-data",)),
        (b"", ("no-raw-data",)),
    ],
)
def test_uploaded_report_is_judged_by_its_schema(
    report_forms: list[issue_guard.IssueForm], content: bytes, violations: tuple[str, ...]
) -> None:
    """A report dropped into its field as a file counts when the file is one."""
    urls: list[str] = []

    def download(url: str) -> bytes:
        urls.append(url)
        return content

    body = _report_body(report=f"[ccu-1.public.json]({REPORT_UPLOAD})")
    check = issue_guard.check_issue_body(body, forms=report_forms, download=download)
    assert check is not None
    assert check.violations == violations
    assert urls == [REPORT_UPLOAD]


@pytest.mark.parametrize("url", ["https://example.org/files/1/r.json", UPLOAD])
def test_only_json_uploads_are_downloaded(report_forms: list[issue_guard.IssueForm], url: str) -> None:
    """A foreign link or another file type in the report field is never fetched."""

    def download(url: str) -> bytes:
        raise AssertionError(url)

    check = issue_guard.check_issue_body(_report_body(report=url), forms=report_forms, download=download)
    assert check is not None
    assert check.violations == ("no-raw-data",)


def test_download_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    """A file that is gone is no report; a server error fails the run instead of closing the issue."""

    def fail_with(code: int) -> None:
        def urlopen(url: str, timeout: int) -> None:
            raise HTTPError(url, code, "failed", None, None)  # type: ignore[arg-type]

        monkeypatch.setattr(issue_guard, "urlopen", urlopen)

    fail_with(404)
    assert issue_guard.download_upload(REPORT_UPLOAD) == b""
    fail_with(503)
    with pytest.raises(HTTPError):
        issue_guard.download_upload(REPORT_UPLOAD)


def test_only_the_guards_own_comment_counts() -> None:
    """A marker in somebody else's comment does not stand in for the guard's comment."""
    marker = issue_guard.TEMPLATE_COMMENT_MARKER
    foreign = SimpleNamespace(body=marker, user=SimpleNamespace(login="reporter"))
    deleted_account = SimpleNamespace(body=marker, user=None)
    own = SimpleNamespace(body=marker, user=SimpleNamespace(login="github-actions[bot]"))

    issue = SimpleNamespace(get_comments=lambda: [foreign, deleted_account])
    assert not issue_guard.has_comment(issue, marker=marker)
    issue = SimpleNamespace(get_comments=lambda: [foreign, own])
    assert issue_guard.has_comment(issue, marker=marker)
