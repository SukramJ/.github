#!/usr/bin/env python3
"""
Guard bug reports: the issue form must be used, the raw data attached, no AI analysis.

Runs as the reusable workflow ``.github/workflows/issue-guard.yml`` of SukramJ/.github,
called from each repository's own ``issue-guard.yml``. Everything repository-specific
is read from that repository's issue forms (``.github/ISSUE_TEMPLATE/*.yml``) at run
time, so this script carries no per-repository configuration:

- Every ``required: true`` checkbox of the matched form must be present and ticked.
- Every textarea whose ``id`` starts with ``raw_`` must contain an uploaded file, or the
  file's content pasted whole: text that parses as JSON or as JSON lines. A pasted
  excerpt does not count: it is a selection the reporter made, and the selection usually
  drops the context the analysis needs. Pasted raw data is not scanned for analysis prose.
- A textarea with ``id: report`` takes a diagnostic report the software generated
  (schema ``go-fabric.diagreport/v1``, its predecessor ``go-bridgeui.diagreport/v1``, or
  ``openccu-loom.report/v1``), as text or as an uploaded ``.json`` file, which is
  downloaded to read its schema. When it holds one, the ``raw_`` fields need no upload:
  the report is the raw data, recorded by the software itself, not a selection the
  reporter made. Its text is not scanned for analysis prose.
- A form whose file name ends in ``_de.yml`` is answered in German.

Violations - ``bypassed``, ``rewritten``, ``unchecked``, ``no-raw-data`` - label the
issue ``invalid-template`` and post one explanatory comment. All but ``no-raw-data`` also
close it as not planned (unless AUTO_CLOSE is not "true"); an issue that only lacks raw
data stays open. When a later edit fixes the report, the label goes and an issue this
guard closed is reopened.

Independently of that, a body with analysis prose (cause, diagnosis, proposed fix) gets
the label ``ai-analysis-not-used`` and one notice that such content is not used. AI use
alone (a translation, a disclosed writing aid) does not earn the label.

Issues filed by the owner, members or collaborators, issues transferred from another
repository and issues labelled ``skip-template-check`` are not touched.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
import html
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Final, cast
from urllib.error import HTTPError
from urllib.request import urlopen

import yaml

# =============================================================================
# Constants
# =============================================================================

TEMPLATE_DIR: Final = Path(".github/ISSUE_TEMPLATE")

EXEMPT_ASSOCIATIONS: Final[frozenset[str]] = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
SKIP_LABEL: Final = "skip-template-check"

INVALID_TEMPLATE_LABEL: Final = "invalid-template"
INVALID_TEMPLATE_LABEL_COLOR: Final = "b60205"
INVALID_TEMPLATE_LABEL_DESCRIPTION: Final = "Issue was not filed through the issue form, or the raw data is missing"

AI_ANALYSIS_LABEL: Final = "ai-analysis-not-used"
AI_ANALYSIS_LABEL_COLOR: Final = "fbca04"
AI_ANALYSIS_LABEL_DESCRIPTION: Final = "Contains an AI-generated analysis; not used, only the raw data counts"

TEMPLATE_COMMENT_MARKER: Final = "<!-- issue-guard:template -->"
AI_COMMENT_MARKER: Final = "<!-- issue-guard:ai-analysis -->"
# The account that writes with the GITHUB_TOKEN of a workflow run.
COMMENT_AUTHOR: Final = "github-actions[bot]"

# Prefix of the form field ids that must carry an uploaded file.
RAW_FIELD_PREFIX: Final = "raw_"

# Id of the form field that takes a generated diagnostic report, and the schema markers
# a report carries in its head: go-fabric's reports (all its hosts, through go-fabric-ui),
# their predecessor go-bridgeui's, and openccu-loom's own CCU reports.
REPORT_FIELD_ID: Final = "report"
_REPORT_SCHEMA_PATTERN: Final = re.compile(
    r"\b(?:go-fabric\.diagreport|go-bridgeui\.diagreport|openccu-loom\.report)/v\d+\b"
)

# A report uploaded as a file: the body carries only its link, the schema is in the file.
_REPORT_UPLOAD_PATTERN: Final = re.compile(
    r"https://github\.com/user-attachments/files/\d+/[\w.%-]+\.json\b", re.IGNORECASE
)
MAX_REPORT_UPLOADS: Final = 3
MAX_REPORT_BYTES: Final = 25 * 1024 * 1024
DOWNLOAD_TIMEOUT_SECONDS: Final = 30

# Share of required checkbox labels that must be present before a body counts as an
# edited form at all; below this it was composed freely.
MIN_STRUCTURE_RATIO: Final = 0.5

# Missing required labels still attributed to template drift (an item added to the
# form after the issue was opened) rather than to a rewritten checklist.
MAX_DRIFT_MISSING: Final = 1

# Value GitHub inserts for an empty form field.
FORM_NO_RESPONSE: Final = "_No response_"

# A file uploaded through the GitHub UI. Images (user-attachments/assets) are not raw data.
_UPLOAD_PATTERN: Final = re.compile(
    r"https://github\.com/(?:user-attachments/files|[^/\s]+/[^/\s]+/files)/\d+/", re.IGNORECASE
)
# A fenced code block; the closing fence is at least as long as the opening one.
_FENCE_PATTERN: Final = re.compile(r"^(`{3,}|~{3,})[^\n]*\n(.*?)^\1[`~]*[ \t]*$", re.MULTILINE | re.DOTALL)
_HEADING_PATTERN: Final = re.compile(r"^###\s+(.+?)\s*$", re.MULTILINE)
_CHECKBOX_LINE_PATTERN: Final = re.compile(r"^\s*[-*]\s*\[( |x|X)\]\s*(.+?)\s*$")
_MARKDOWN_LINK_PATTERN: Final = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MARKDOWN_EMPHASIS_PATTERN: Final = re.compile(r"[*`]+")
_WHITESPACE_PATTERN: Final = re.compile(r"\s+")

# Phrases typical of an analysis (cause, diagnosis, proposed fix). A body needs at least
# MIN_ANALYSIS_MARKERS distinct ones; a single phrase occurs in ordinary reports too.
ANALYSIS_MARKERS: Final[tuple[str, ...]] = (
    "based on the logs",
    "based on the provided",
    "based on the diagnostics",
    "it appears that",
    "it seems that",
    "here's a summary",
    "here is a summary",
    "here's a breakdown",
    "here is a breakdown",
    "here's an analysis",
    "here is an analysis",
    "root cause",
    "probable cause",
    "likely cause",
    "possible cause",
    "in summary,",
    "to summarize",
    "let me analyze",
    "i'll analyze",
    "recommended steps",
    "recommended actions",
    "step-by-step",
    "derivation from the source",
    "rather than a measurement",
    "a minimal fix would be",
    "suggested fix",
    "proposed fix",
    "ableitung aus dem quellcode",
    "ein minimaler fix",
    "auf grundlage der logs",
    "auf basis der logs",
    "es scheint, dass",
    "es sieht so aus",
    "wahrscheinliche ursache",
    "mögliche ursache",
    "wahrscheinliche ursachen",
    "mögliche ursachen",
    "ursachenanalyse",
    "zusammenfassend",
    "hier ist eine analyse",
    "hier ist eine zusammenfassung",
    "lösungsvorschlag",
    "empfohlene schritte",
    "schritt für schritt",
    "schritt-für-schritt",
)
MIN_ANALYSIS_MARKERS: Final = 2


# =============================================================================
# Text helpers
# =============================================================================


def normalize_label(text: str) -> str:
    """Normalize a label for comparison: link text only, no emphasis, collapsed space, casefolded."""
    without_links = _MARKDOWN_LINK_PATTERN.sub(r"\1", text or "")
    without_emphasis = _MARKDOWN_EMPHASIS_PATTERN.sub("", without_links)
    return _WHITESPACE_PATTERN.sub(" ", without_emphasis).strip().casefold()


def parse_sections(issue_body: str) -> dict[str, str]:
    """Return a mapping of normalized "### heading" to the section text below it."""
    sections: dict[str, str] = {}
    matches = list(_HEADING_PATTERN.finditer(issue_body or ""))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(issue_body)
        value = issue_body[match.end() : end].strip()
        sections[normalize_label(match.group(1))] = "" if value == FORM_NO_RESPONSE else value
    return sections


def parse_checkbox_lines(issue_body: str) -> dict[str, bool]:
    """Return a mapping of normalized checklist label to its ticked state."""
    states: dict[str, bool] = {}
    for line in (issue_body or "").splitlines():
        if match := _CHECKBOX_LINE_PATTERN.match(line):
            states[normalize_label(match.group(2))] = match.group(1) in ("x", "X")
    return states


def has_uploaded_file(text: str) -> bool:
    """Return True if the text links at least one file uploaded through the GitHub UI."""
    return bool(_UPLOAD_PATTERN.search(text or ""))


def is_complete_json(text: str) -> bool:
    """
    Return True when the text is one JSON document, or JSON lines, and nothing else.

    A document cut off anywhere does not parse. Only objects and lists of objects count: a
    number or a word is valid JSON too, but no diagnostics file.
    """

    def holds_records(value: Any) -> bool:
        records = value if isinstance(value, list) else [value]
        return bool(records) and all(isinstance(record, dict) and record for record in records)

    try:
        return holds_records(json.loads(text))
    except ValueError, RecursionError:
        pass
    try:
        return holds_records([json.loads(line) for line in text.splitlines() if line.strip()])
    except ValueError, RecursionError:
        return False


def has_pasted_file(text: str) -> bool:
    """Return True if the text, or a code block in it, is a JSON file pasted whole."""
    candidates = [text or "", *(match.group(2) for match in _FENCE_PATTERN.finditer(text or ""))]
    return any(is_complete_json(candidate) for candidate in candidates)


def has_raw_data(text: str) -> bool:
    """Return True if a raw_ field holds its file, uploaded or pasted whole."""
    return has_uploaded_file(text) or has_pasted_file(text)


def detect_analysis(issue_body: str) -> list[str]:
    """Return the analysis markers found, or an empty list below MIN_ANALYSIS_MARKERS."""
    lowered = (issue_body or "").casefold()
    hits = [marker for marker in ANALYSIS_MARKERS if marker in lowered]
    return hits if len(hits) >= MIN_ANALYSIS_MARKERS else []


# =============================================================================
# Issue forms
# =============================================================================


@dataclass(frozen=True)
class IssueForm:
    """The parts of one issue form the guard checks against."""

    path: Path
    language: str
    field_labels: tuple[str, ...]
    required_checkboxes: tuple[str, ...]
    raw_fields: tuple[str, ...]
    raw_titles: tuple[str, ...] = ()
    raw_helps: tuple[str, ...] = ()
    report_field: str = ""
    report_title: str = ""
    report_help: str = ""


def load_form(path: Path) -> IssueForm | None:
    """Parse one issue form; return None for files that are not issue forms."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("body"), list):
        return None

    field_labels: list[str] = []
    required_checkboxes: list[str] = []
    raw_fields: list[str] = []
    raw_titles: list[str] = []
    raw_helps: list[str] = []
    report_field = ""
    report_title = ""
    report_help = ""
    for block in cast(list[Any], data["body"]):
        if not isinstance(block, dict) or block.get("type") == "markdown":
            continue
        attributes = block.get("attributes") or {}
        label = normalize_label(str(attributes.get("label", "")))
        if label:
            field_labels.append(label)
        if block.get("type") == "checkboxes":
            required_checkboxes.extend(
                normalize_label(str(option.get("label", "")))
                for option in attributes.get("options", [])
                if isinstance(option, dict) and option.get("required") is True
            )
        if block.get("type") == "textarea" and str(block.get("id", "")).startswith(RAW_FIELD_PREFIX) and label:
            raw_fields.append(label)
            raw_titles.append(str(attributes.get("label", "")).strip())
            raw_helps.append(str(attributes.get("description") or "").strip())
        if block.get("type") == "textarea" and block.get("id") == REPORT_FIELD_ID and label:
            report_field = label
            report_title = str(attributes.get("label", "")).strip()
            report_help = str(attributes.get("description") or "").strip()

    return IssueForm(
        path=path,
        language="de" if path.stem.endswith("_de") else "en",
        field_labels=tuple(field_labels),
        required_checkboxes=tuple(label for label in required_checkboxes if label),
        raw_fields=tuple(raw_fields),
        raw_titles=tuple(raw_titles),
        raw_helps=tuple(raw_helps),
        report_field=report_field,
        report_title=report_title,
        report_help=report_help,
    )


def load_forms(template_dir: Path = TEMPLATE_DIR) -> list[IssueForm]:
    """Return every issue form of the repository, config.yml excluded."""
    if not template_dir.is_dir():
        return []
    forms = []
    for path in sorted([*template_dir.glob("*.yml"), *template_dir.glob("*.yaml")]):
        if path.stem == "config":
            continue
        if (form := load_form(path)) is not None:
            forms.append(form)
    return forms


def match_form(issue_body: str, forms: Sequence[IssueForm]) -> IssueForm | None:
    """Return the form whose field headings the body carries most, or None without any overlap."""
    headings = set(parse_sections(issue_body))
    best: IssueForm | None = None
    best_score = 0
    for form in forms:
        score = len(headings.intersection(form.field_labels))
        if score > best_score:
            best, best_score = form, score
    return best


def report_span(issue_body: str, form: IssueForm | None) -> tuple[int, int] | None:
    """Return where the form's report field sits in the body, or None without one.

    The report renders headings of its own, so the field runs from its heading to the next
    heading that is one of the form's field labels, not to the next heading.
    """
    if form is None or not form.report_field:
        return None
    body = issue_body or ""
    matches = list(_HEADING_PATTERN.finditer(body))
    for index, match in enumerate(matches):
        if normalize_label(match.group(1)) != form.report_field:
            continue
        end = len(body)
        for later in matches[index + 1 :]:
            if normalize_label(later.group(1)) in form.field_labels:
                end = later.start()
                break
        return match.end(), end
    return None


def download_upload(url: str) -> bytes:
    """
    Download an uploaded file; empty when GitHub does not serve it or it is too large.

    Any other failure (network, server error) is raised: the run then fails visibly
    instead of closing an issue whose report could not be read.
    """
    try:
        with urlopen(url, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            content = cast(bytes, response.read(MAX_REPORT_BYTES + 1))
    except HTTPError as e:
        if e.code not in {403, 404, 410}:
            raise
        print(f"Warning: could not download {url}: {e}")
        return b""
    return content if len(content) <= MAX_REPORT_BYTES else b""


def is_report_file(content: bytes) -> bool:
    """Return True when the content is a JSON report with a known top-level schema."""
    try:
        report = json.loads(content)
    except ValueError, RecursionError:
        return False
    schema = report.get("schema") if isinstance(report, dict) else None
    return isinstance(schema, str) and _REPORT_SCHEMA_PATTERN.fullmatch(schema) is not None


def has_report(issue_body: str, form: IssueForm | None, *, download: Callable[[str], bytes] = download_upload) -> bool:
    """Return True when the form's report field holds a generated report, as text or as an uploaded file."""
    span = report_span(issue_body, form)
    if span is None:
        return False
    text = issue_body[span[0] : span[1]]
    if _REPORT_SCHEMA_PATTERN.search(text):
        return True
    urls = list(dict.fromkeys(_REPORT_UPLOAD_PATTERN.findall(text)))[:MAX_REPORT_UPLOADS]
    return any(is_report_file(download(url)) for url in urls)


def without_report(issue_body: str, form: IssueForm | None) -> str:
    """Return the body without the report field's text, for the analysis scan."""
    span = report_span(issue_body, form)
    if span is None:
        return issue_body
    return issue_body[: span[0]] + issue_body[span[1] :]


def without_pasted_files(issue_body: str, form: IssueForm | None) -> str:
    """Return the body without the raw_ fields that hold a pasted file, for the analysis scan."""
    body = issue_body or ""
    if form is None:
        return body
    kept = []
    position = 0
    matches = list(_HEADING_PATTERN.finditer(body))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        if normalize_label(match.group(1)) in form.raw_fields and has_pasted_file(body[match.end() : end].strip()):
            kept.append(body[position : match.end()] + "\n")
            position = end
    return "".join([*kept, body[position:]])


def guarded_forms(forms: Sequence[IssueForm]) -> list[IssueForm]:
    """Return the forms the guard enforces: those with required checkboxes or raw-data fields."""
    return [form for form in forms if form.required_checkboxes or form.raw_fields]


# =============================================================================
# Check
# =============================================================================


@dataclass(frozen=True)
class TemplateCheck:
    """Result of checking one issue body."""

    language: str
    violations: tuple[str, ...] = ()
    unchecked_labels: tuple[str, ...] = ()
    missing_raw_fields: tuple[str, ...] = ()
    raw_fields: tuple[str, ...] = ()
    report_title: str = ""
    # What the form says about a field, by its title. GitHub shows it only while the form
    # is filled in, not when the issue is edited.
    helps: Mapping[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """Return True when the issue honored the form."""
        return not self.violations

    @property
    def closes(self) -> bool:
        """Return True when the violations close the issue; missing raw data alone does not."""
        return any(violation != "no-raw-data" for violation in self.violations)


def check_issue_body(
    issue_body: str, *, forms: Sequence[IssueForm], download: Callable[[str], bytes] = download_upload
) -> TemplateCheck | None:
    """
    Check an issue body against the repository's forms.

    Returns None when the repository has no enforced form, or when the body matches a
    form without required checkboxes and raw-data fields (a feature request, a question).
    A body that matches no form at all is "bypassed", judged against the first enforced
    form - the bug report, by the file order GitHub also shows.
    """
    enforced = guarded_forms(forms)
    if not enforced:
        return None

    form = match_form(issue_body, forms)
    if form is not None and form not in enforced:
        return None
    if form is None:
        return TemplateCheck(
            language=enforced[0].language,
            violations=("bypassed",),
            missing_raw_fields=enforced[0].raw_titles,
            raw_fields=enforced[0].raw_titles,
        )

    states = parse_checkbox_lines(issue_body)
    present = [label for label in form.required_checkboxes if label in states]
    missing = [label for label in form.required_checkboxes if label not in states]
    unchecked = tuple(label for label in present if not states[label])

    violations: list[str] = []
    if form.required_checkboxes and len(present) < MIN_STRUCTURE_RATIO * len(form.required_checkboxes):
        violations.append("bypassed")
    elif len(missing) > MAX_DRIFT_MISSING:
        violations.append("rewritten")
    if unchecked:
        violations.append("unchecked")

    sections = parse_sections(issue_body)
    missing_raw = (
        ()
        if has_report(issue_body, form, download=download)
        else tuple(
            title
            for label, title in zip(form.raw_fields, form.raw_titles, strict=True)
            if not has_raw_data(sections.get(label, ""))
        )
    )
    if missing_raw:
        violations.append("no-raw-data")

    return TemplateCheck(
        language=form.language,
        violations=tuple(violations),
        unchecked_labels=unchecked,
        missing_raw_fields=missing_raw,
        raw_fields=form.raw_titles,
        report_title=form.report_title,
        helps={
            title: text
            for title, text in (
                (form.report_title, form.report_help),
                *zip(form.raw_titles, form.raw_helps, strict=False),
            )
            if title and text
        },
    )


# =============================================================================
# Comments
# =============================================================================

_VIOLATION_TEXT: Final[Mapping[str, Mapping[str, str]]] = {
    "en": {
        "bypassed": (
            "The issue body does not match the issue form. It looks like it was composed directly "
            "(REST/GraphQL API, `gh issue create`, an MCP server or an agent) instead of being submitted "
            "through the form, which skips the form's required-field validation."
        ),
        "rewritten": "Items of the mandatory checklist are missing or were reworded.",
        "unchecked": "Items of the mandatory checklist are not ticked.",
        "no-raw-data": (
            "Required raw data is missing. Please upload the file, or paste the whole JSON file "
            "(an excerpt is not enough):"
        ),
    },
    "de": {
        "bypassed": (
            "Der Issue-Text entspricht nicht dem Formular. Er wurde offenbar direkt verfasst "
            "(REST/GraphQL-API, `gh issue create`, ein MCP-Server oder ein Agent), statt über das Formular "
            "abgeschickt zu werden — dabei wird die Pflichtfeld-Prüfung des Formulars übergangen."
        ),
        "rewritten": "Punkte der Pflicht-Checkliste fehlen oder wurden umformuliert.",
        "unchecked": "Punkte der Pflicht-Checkliste sind nicht angehakt.",
        "no-raw-data": (
            "Pflicht-Rohdaten fehlen. Bitte die Datei hochladen oder die ganze JSON-Datei einfügen "
            "(ein Auszug reicht nicht):"
        ),
    },
}


_HOW_TO_ADD: Final[Mapping[str, str]] = {
    "en": (
        "**How to add the files** (easiest in a browser on a computer):\n\n"
        "1. Get the file. The instructions are below; click a line to open it.\n"
        "2. At the top right of your report, click **⋯** and then **Edit**.\n"
        "3. Find the heading “{example}” in the text. Delete `_No response_` below it and drag the file "
        "to exactly that place. Every file goes below its own heading.\n"
        "4. Wait until a link to the file has replaced “Uploading …”, then save.\n\n"
        "Please do not open a second issue. A screenshot does not replace a file. Saving starts this check "
        "again; once everything is there, the label `{label}` goes away by itself.\n\n"
    ),
    "de": (
        "**So lieferst Du die Dateien nach** (am einfachsten im Browser am Computer):\n\n"
        "1. Besorge die Datei. Die Anleitung steht unten; ein Klick auf die Zeile klappt sie auf.\n"
        "2. Klicke oben rechts an Deiner Meldung auf **⋯** und dann auf **Edit**.\n"
        "3. Suche im Text die Überschrift „{example}“. Lösche darunter `_No response_` und ziehe die Datei "
        "genau an diese Stelle. Jede Datei gehört unter ihre eigene Überschrift.\n"
        "4. Warte, bis statt „Uploading …“ ein Link zur Datei dasteht, und speichere dann.\n\n"
        "Bitte kein zweites Issue anlegen. Ein Screenshot ersetzt keine Datei. Nach dem Speichern wird "
        "automatisch neu geprüft; ist alles da, verschwindet das Label `{label}` von selbst.\n\n"
    ),
}


def format_how_to_add(check: TemplateCheck) -> str:
    """Explain how to add the missing files, with the form's own instructions per field."""
    german = check.language == "de"
    text = _HOW_TO_ADD["de" if german else "en"].format(
        example=check.missing_raw_fields[0], label=INVALID_TEMPLATE_LABEL
    )
    titles = [*check.missing_raw_fields]
    if check.report_title:
        titles.append(check.report_title)
    for title in titles:
        if help_text := check.helps.get(title):
            # <summary> is HTML, where Markdown's code spans do not render.
            summary = html.escape(title.replace("`", ""), quote=False)
            lead = "Anleitung" if german else "Instructions"
            text += f"<details><summary>{lead}: {summary}</summary>\n\n{help_text}\n\n</details>\n\n"
    return text


def format_template_comment(check: TemplateCheck, *, repo_name: str, auto_closed: bool) -> str:
    """Format the explanatory comment posted on a template violation."""
    german = check.language == "de"
    texts = _VIOLATION_TEXT["de" if german else "en"]
    new_issue_url = f"https://github.com/{repo_name}/issues/new/choose"
    policy_url = f"https://github.com/{repo_name}/blob/HEAD/AI_POLICY.md#stop--hard-precondition-for-bug-reports"

    if german:
        title = "🔒 Geschlossen: Fehlerbericht unvollständig" if auto_closed else "⚠️ Fehlerbericht unvollständig"
    else:
        title = "🔒 Closed: bug report incomplete" if auto_closed else "⚠️ Bug report incomplete"
    comment = f"{TEMPLATE_COMMENT_MARKER}\n## {title}\n\n"
    comment += "Festgestellt:\n\n" if german else "Found:\n\n"

    for violation in check.violations:
        comment += f"- ❌ {texts[violation]}\n"
        if violation == "no-raw-data":
            comment += "".join(f"  - {label}\n" for label in check.missing_raw_fields)
            if check.report_title:
                comment += (
                    f"  - oder statt dieser Dateien: der Diagnosebericht der Bridge im Feld „{check.report_title}“\n"
                    if german
                    else f"  - or instead of these files: the bridge's diagnostic report in “{check.report_title}”\n"
                )
    comment += "\n"

    if check.unchecked_labels:
        comment += "Nicht angehakt:\n\n" if german else "Not ticked:\n\n"
        comment += "".join(f"- `{label}`\n" for label in check.unchecked_labels)
        comment += "\n"

    if "bypassed" in check.violations:
        comment += (
            f"**So geht es weiter:** Bitte ein neues Issue über das [Formular]({new_issue_url}) im Browser anlegen.\n\n"
            if german
            else f"**Next step:** please open a new issue through the [issue form]({new_issue_url}) in the browser.\n\n"
        )
    else:
        comment += (
            "**So geht es weiter:** Bitte dieses Issue bearbeiten und das Fehlende ergänzen"
            if german
            else "**Next step:** please edit this issue and add what is missing"
        )
        if auto_closed:
            comment += (
                "; danach wird es automatisch wieder geöffnet" if german else "; it is then reopened automatically"
            )
        comment += ".\n\n"
        if check.missing_raw_fields:
            comment += format_how_to_add(check)

    comment += (
        f"**Falls dieser Bericht von einem KI-Werkzeug erstellt wurde:** Die verbindliche Vorbedingung steht in "
        f"[AI_POLICY.md]({policy_url}). Ohne die Rohdaten darf das Issue nicht angelegt werden, das Formular "
        f"darf nicht umgangen werden, und eine Analyse wird nicht verwendet.\n"
        if german
        else f"**If this report was produced by an AI tool:** [AI_POLICY.md]({policy_url}) states the binding "
        f"precondition. Without the raw data the issue must not be opened, the form must not be bypassed, and "
        f"an analysis is not used.\n"
    )
    return comment


def format_ai_comment(*, language: str) -> str:
    """Format the one-time notice that a pasted AI analysis is not used."""
    if language == "de":
        return (
            f"{AI_COMMENT_MARKER}\n## 🤖 KI-Analyse wird nicht verwendet\n\n"
            "Diese Meldung scheint eine KI-generierte Analyse, Diagnose oder einen Lösungsvorschlag zu enthalten. "
            "Solche Inhalte werden nicht gelesen und nicht verwendet; entschieden wird ausschließlich anhand der "
            "Rohdaten und Deiner eigenen Beobachtungen. Bitte lass sie bei Rückfragen und künftigen Meldungen weg.\n"
        )
    return (
        f"{AI_COMMENT_MARKER}\n## 🤖 AI analysis is not used\n\n"
        "This report appears to contain an AI-generated analysis, diagnosis or proposed fix. Such content is "
        "not read and not used; decisions are based on the raw data and your own observations only. Please "
        "leave it out of follow-up comments and future reports.\n"
    )


# =============================================================================
# GitHub side effects
# =============================================================================


@dataclass
class Settings:
    """Runtime configuration read from the workflow environment."""

    github_token: str = ""
    repo_name: str = ""
    issue_number: int = 0
    author_association: str = ""
    auto_close: bool = True


def read_settings() -> Settings:
    """Read the runtime configuration from the workflow environment."""
    return Settings(
        github_token=os.getenv("GITHUB_TOKEN") or "",
        repo_name=os.getenv("REPO_NAME") or "",
        issue_number=int(os.getenv("ISSUE_NUMBER") or "0"),
        author_association=(os.getenv("AUTHOR_ASSOCIATION") or "").upper(),
        auto_close=(os.getenv("AUTO_CLOSE") or "true").strip().casefold() == "true",
    )


def label_names(issue: Any) -> set[str]:
    """Return the label names currently attached to an issue."""
    return {label.name for label in issue.labels}


def has_comment(issue: Any, *, marker: str) -> bool:
    """Return True if the guard already posted a comment carrying the marker."""
    return any(
        comment.user is not None and comment.user.login == COMMENT_AUTHOR and marker in (comment.body or "")
        for comment in issue.get_comments()
    )


def set_label(issue: Any, repo: Any, *, name: str, color: str, description: str, present: bool) -> None:
    """Add or remove a label idempotently, creating it in the repository on demand."""
    from github import GithubException  # noqa: PLC0415 - imported lazily so tests need no PyGithub

    current = label_names(issue)
    try:
        if present and name not in current:
            try:
                repo.get_label(name)
            except GithubException:
                repo.create_label(name=name, color=color, description=description)
            issue.add_to_labels(name)
            print(f"Added label '{name}'")
        elif not present and name in current:
            issue.remove_from_labels(name)
            print(f"Removed label '{name}'")
    except GithubException as e:
        print(f"Warning: could not update label '{name}': {e}")


def was_transferred(issue: Any) -> bool:
    """Return True when the issue was moved here from another repository."""
    return any(event.event == "transferred" for event in issue.get_events())


def is_exempt(*, author_association: str, labels: Iterable[str]) -> bool:
    """Return True when the guard must not act on this issue."""
    return author_association in EXEMPT_ASSOCIATIONS or SKIP_LABEL in set(labels)


def main() -> None:
    """Check the issue and act on the result."""
    from github import Auth, Github  # noqa: PLC0415 - imported lazily so tests need no PyGithub

    settings = read_settings()
    if not all([settings.github_token, settings.repo_name, settings.issue_number]):
        print("Error: missing required environment variables")
        sys.exit(1)

    repo = Github(auth=Auth.Token(settings.github_token)).get_repo(settings.repo_name)
    issue = repo.get_issue(settings.issue_number)
    if issue.pull_request is not None:
        return
    issue_body = issue.body or ""

    if was_transferred(issue):
        print(f"Skipping #{settings.issue_number}: transferred from another repository")
        return
    if is_exempt(author_association=settings.author_association, labels=label_names(issue)):
        print(f"Skipping #{settings.issue_number}: exempt (association={settings.author_association!r})")
        return

    forms = load_forms()
    check = check_issue_body(issue_body, forms=forms)
    matched = match_form(issue_body, forms)
    language = check.language if check else (matched.language if matched else "en")

    analysis = detect_analysis(without_pasted_files(without_report(issue_body, matched), matched))
    set_label(
        issue,
        repo,
        name=AI_ANALYSIS_LABEL,
        color=AI_ANALYSIS_LABEL_COLOR,
        description=AI_ANALYSIS_LABEL_DESCRIPTION,
        present=bool(analysis),
    )
    if analysis:
        print(f"Analysis markers: {analysis}")
        if not has_comment(issue, marker=AI_COMMENT_MARKER):
            issue.create_comment(format_ai_comment(language=language))

    if check is None:
        print("No enforced form matched - nothing to check")
        return

    print(f"Template check for #{settings.issue_number}: violations={check.violations}")
    labels_before = label_names(issue)
    set_label(
        issue,
        repo,
        name=INVALID_TEMPLATE_LABEL,
        color=INVALID_TEMPLATE_LABEL_COLOR,
        description=INVALID_TEMPLATE_LABEL_DESCRIPTION,
        present=not check.ok,
    )

    if check.ok:
        # Reopen only what this guard closed: the label was set and the issue is closed as not planned.
        if (
            INVALID_TEMPLATE_LABEL in labels_before
            and issue.state == "closed"
            and getattr(issue, "state_reason", None) == "not_planned"
        ):
            issue.edit(state="open")
            print("Issue reopened: the report is complete now")
        return

    if has_comment(issue, marker=TEMPLATE_COMMENT_MARKER):
        print("Guard already commented on this issue")
        return

    auto_closed = settings.auto_close and check.closes and issue.state == "open"
    issue.create_comment(format_template_comment(check, repo_name=settings.repo_name, auto_closed=auto_closed))
    if auto_closed:
        issue.edit(state="closed", state_reason="not_planned")
        print("Issue closed (AUTO_CLOSE=true)")


if __name__ == "__main__":
    main()
