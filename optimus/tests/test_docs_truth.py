# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The docs say what the code does: the preset reference values equal the shipped presets, each
count equals the code, the form help never promises what the presets do not do, no doc describes
a feature that was removed (Safe report, baseline comparison, the old renderer module), and the
links and anchors in the docs resolve."""

import html
import json
import posixpath
import re
import shutil
import subprocess
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import unquote

import pytest

from optimus import hooks, settings
from optimus.tests.test_line_profiling_wording import DOCTYPE_NAME, PHASE_RE

_APP = Path(__file__).resolve().parents[2]
_SETTINGS_JSON = _APP / "optimus" / "optimus" / "doctype" / "optimus_settings" / "optimus_settings.json"
_TRIPLET = re.compile(
	r"Strict\s+(-?\d+(?:\.\d+)?)\s*·\s*Recommended\s+(-?\d+(?:\.\d+)?)\s*·\s*Relaxed\s+(-?\d+(?:\.\d+)?)"
)
_ROW = re.compile(r"^\| \*\*(?P<label>.+?)\*\* \| (?P<default>[^|]+) \|.*$", re.M)

# The page that holds each pinned sentence or table. A move of that text changes only this map.
_PIN_HOME = {
	"settings": "docs/configuration.md",
	"preset": "docs/configuration.md",
	"retention": "docs/configuration.md",
	"finding_types": "docs/findings.md",
	"analyzers": "docs/findings.md",
	"redaction": "docs/report.md",
	"pdf": "docs/report.md",
	"ai_types": "docs/ai-setup.md",
	"redaction_keys": "docs/configuration.md",
}

_README_OPENING = "Find what slows down a Frappe or ERPNext workflow."
_README_MAX_LINES = 200

_REMOVED_FEATURE_PATTERNS = {
	"Safe report or mode": r"(?<![-\w])safe[ -](report|mode)",
	"Safe/Raw pairing": r"\b(safe|raw) (and|or|vs\.?) (safe|raw)\b",
	"Raw report": r"\braw report\b",
	"customer-safe export": r"customer-safe",
	"baseline comparison": r"\bbaseline comparison\b|\bpin(ned)? .{0,25}baseline|unpin baseline",
	"safe_report_file field": r"(?<![\w])safe_report_file",
	"missing test file": r"test_safe_report_self_contained\.py",
	"removed modules": r"(?<!\w)(renderer|recorder)\.py",
	"personal path": r"/Users/navin",
	"partner-shop handoff": r"partner shop",
	"archived line-profile runs": r"moved to a private file|archived to a private",
}


def _doc_paths():
	docs = _APP / "docs"
	paths = [_APP / "README.md", _APP / "CONTRIBUTING.md", _APP / "SECURITY.md", docs / "llms.txt"]
	paths += sorted(p for p in docs.rglob("*.md") if p.relative_to(docs).parts[0] != "maintenance")
	for folder in ("optimus/renderer", "optimus/tests_integration"):
		paths += sorted((_APP / folder).glob("*.md"))
	return [p for p in paths if p.exists()]


def _playground_files():
	"""The committed text files of the Playground. The pill CSS is a copy that the build makes."""
	found = sorted((_APP / "docs" / "playground").glob("*"))
	return [p for p in found if p.suffix in (".html", ".js", ".css") and p.name != "floating_widget.css"]


def _rel(path):
	return path.relative_to(_APP).as_posix()


# Every published Markdown page. A new page is checked with no edit here.
_PUBLISHED_DOCS = [_rel(p) for p in _doc_paths() if p.suffix == ".md"]


def _fields():
	return {f["fieldname"]: f for f in json.loads(_SETTINGS_JSON.read_text())["fields"]}


def _pin_text(pin):
	return (_APP / _PIN_HOME[pin]).read_text()


def _match(page, pattern, flags=0, text=None):
	"""The match of a pinned pattern on a page. A failure names the page and the pattern."""
	found = re.search(pattern, (_APP / page).read_text() if text is None else text, flags)
	assert found, f"{page}: no text matches /{pattern}/. Correct the page, or move the pin in this test."
	return found


def _holds(page, sentence):
	found = sentence in (_APP / page).read_text()
	assert found, f"{page}: the sentence {sentence!r} is not there. Correct the page, or this pin."


def _section(page, title):
	"""The body of one ``## title`` section of a page."""
	return _match(page, rf"^## {title}\n(.*?)(?=^## |\Z)", re.M | re.S)[1]


def _setting_row(key):
	"""The one table row of a setting. All the docs together hold exactly one, on its home page."""
	label = _fields()[key]["label"].replace("`", "")
	found = [
		(_rel(path), m)
		for path in _doc_paths()
		for m in _ROW.finditer(path.read_text())
		if m["label"].replace("`", "") == label
	]
	pages = [page for page, _ in found]
	home = _PIN_HOME["settings"]
	assert pages == [home], f"{label!r} must have exactly one row, in {home}; found rows in {pages}"
	return label, found[0][1]


@pytest.mark.parametrize("key", settings._SENSITIVITY_KEYS)
def test_settings_reference_values_match_profiles(key):
	label, row = _setting_row(key)
	page = _PIN_HOME["settings"]
	triplet = _TRIPLET.search(row.group(0))
	assert triplet, f"{page}: row {label!r} has no /{_TRIPLET.pattern}/"
	shown = tuple(float(v) for v in triplet.groups())
	actual = tuple(float(settings._PROFILES[p][key]) for p in ("Strict", "Recommended", "Relaxed"))
	assert shown == actual, f"{page}: row {label!r} shows {shown}, the presets are {actual}"


@pytest.mark.parametrize("key", settings._SENSITIVITY_KEYS)
def test_settings_default_column_matches_defaults(key):
	label, row = _setting_row(key)
	shown = row["default"].replace("`", "").strip()
	wrong = f"{_PIN_HOME['settings']}: row {label!r} shows default {shown!r}, the code has {settings._DEFAULTS[key]}"
	assert re.fullmatch(r"-?\d+(\.\d+)?", shown), wrong
	assert float(shown) == float(settings._DEFAULTS[key]), wrong


@pytest.mark.parametrize("name", sorted(_REMOVED_FEATURE_PATTERNS))
def test_docs_do_not_describe_removed_features(name):
	pattern = re.compile(_REMOVED_FEATURE_PATTERNS[name], re.I)
	hits = []
	for path in _doc_paths() + _playground_files():
		for number, line in enumerate(path.read_text().splitlines(), 1):
			if pattern.search(line):
				hits.append(f"{path.relative_to(_APP)}:{number}")
	assert not hits, f"{name} still described at {hits}"


def test_settings_help_does_not_describe_removed_features():
	pattern = re.compile(_REMOVED_FEATURE_PATTERNS["archived line-profile runs"], re.I)
	stale = [
		k for k, f in _fields().items() if pattern.search(f.get("description", "") + f.get("options", ""))
	]
	assert not stale, f"help text still promises archiving: {stale}"


def test_preset_intro_matches_retention_presets():
	profiles = settings._PROFILES
	strict, relaxed = (profiles[p]["session_retention_days"] for p in ("Strict", "Relaxed"))
	assert strict < relaxed, "settings._PROFILES: Strict must keep sessions for less time than Relaxed"
	where = f"{_rel(_SETTINGS_JSON)}, config_profile description"
	intro = _fields()["config_profile"]["description"]
	for pattern in (r"Strict</b>[^;]*keeps data longer", r"Relaxed</b>[^;]*prunes faster"):
		assert not re.search(pattern, intro), f"{where}: remove the text that matches /{pattern}/"
	for days in (strict, relaxed):
		assert re.search(rf"\b{days} days?\b", intro), f"{where}: state {days} day(s)"


_ONES = (
	"one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
	"seventeen eighteen nineteen"
).split()
_NUMBER_WORDS = {
	**{word: n for n, word in enumerate(_ONES, 1)},
	**{f"twenty-{word}": 20 + n for n, word in enumerate(_ONES[:9], 1)},
	"twenty": 20,
	"thirty": 30,
}


def _finding_types():
	path = _APP / "optimus" / "optimus" / "doctype" / "optimus_finding" / "optimus_finding.json"
	field = next(f for f in json.loads(path.read_text())["fields"] if f["fieldname"] == "finding_type")
	return field["options"].split("\n")


def test_analyzer_count_sentences_match_code():
	from optimus import analyze

	page = _PIN_HOME["analyzers"]
	count = len(analyze._BUILTIN_ANALYZERS)
	word = _match(page, r"\*\*([\w-]+) analyzers, all pure functions")[1]
	assert _NUMBER_WORDS.get(word.lower()) == count, f"{page}: {word!r} analyzers, the code has {count}"
	_holds(page, f"the {count} built-in analyzers")


def test_preset_field_count_sentence_matches_code():
	page = _PIN_HOME["preset"]
	count = int(_match(page, r"One-knob preset that sets (\d+) fields")[1])
	expected = len(settings._SENSITIVITY_KEYS)
	assert count == expected, f"{page}: the preset sets {expected} fields, not {count}"


def test_finding_type_tables_match_enum():
	page = _PIN_HOME["finding_types"]
	section = _section(page, "Finding types")
	enum = _finding_types()
	total = int(_match(page, r"emits (\d+) finding types", text=section)[1])
	assert total == len(enum), f"{page}: 'emits {total} finding types', the code has {len(enum)}"
	documented = 0
	for heading in re.finditer(r"^### [^\n]*\((\d+) types\)\n(.*?)(?=^### |\Z)", section, re.M | re.S):
		rows = len(re.findall(r"^\| \*\*", heading.group(2), re.M))
		title = heading.group(0).splitlines()[0]
		assert rows == int(heading.group(1)), f"{page}: '{title}' has {rows} table rows"
		documented += rows
	assert documented == total, f"{page}: the '### … (N types)' tables hold {documented} rows, not {total}"
	named = sorted(re.findall(r"^\| \*\*(.+?)\*\*", section, re.M))
	assert named == sorted(enum), (
		f"{page}: table rows '| **Type** |' must name the finding_type options; "
		f"missing {sorted(set(enum) - set(named))}, unknown or repeated {sorted(Counter(named) - Counter(enum))}"
	)


def test_the_ai_setup_page_lists_the_eligible_finding_types():
	from optimus import ai_fix

	page = _PIN_HOME["ai_types"]
	listed = sorted(re.findall(r"^- (.+?)\s*$", _section(page, "Eligible finding types"), re.M))
	expected = sorted(ai_fix.AI_ELIGIBLE_FINDING_TYPES)
	assert listed == expected, f"{page}, '## Eligible finding types' list: {listed} != the code {expected}"


def test_the_built_in_redaction_keys_match_code():
	from optimus.redaction import DEFAULT_SENSITIVE_KEYS

	page = _PIN_HOME["redaction_keys"]
	sentence = _match(page, r"built-in form and header keys are (.+?)\.\s", re.S)[1]
	listed = sorted(re.findall(r"`([^`]+)`", sentence))
	expected = sorted(DEFAULT_SENSITIVE_KEYS)
	assert listed == expected, f"{page}, 'The built-in form and header keys are …': {listed} != {expected}"


def test_retention_sentences_match_presets():
	page = _PIN_HOME["retention"]
	days = {
		p: int(settings._PROFILES[p]["session_retention_days"]) for p in ("Strict", "Recommended", "Relaxed")
	}
	_holds(page, f"**Strict keeps sessions for only {days['Strict']} day")
	_holds(page, f"**Strict deletes Ready/Failed sessions after {days['Strict']} day")
	_holds(page, f"(Recommended {days['Recommended']}, Relaxed {days['Relaxed']})")


def test_redaction_marker_row_matches_code():
	from optimus.redaction import redact_sensitive

	assert redact_sensitive({"password": "x"})["password"] == "<REDACTED:password>"
	page = _PIN_HOME["redaction"]
	row = next((l for l in _pin_text("redaction").splitlines() if l.startswith("| Headers + form data")), None)
	assert row, f"{page}: no table row starts with '| Headers + form data'"
	assert "`<REDACTED:keyname>`" in row, f"{page}: the row '{row}' must show `<REDACTED:keyname>`"


def test_no_pdf_button_claim_matches_code():
	page = _PIN_HOME["pdf"]
	_holds(page, "there is no PDF button")
	_holds(page, "download_pdf")
	js = "".join(p.read_text() for p in (_APP / "optimus" / "public" / "js").glob("*.js"))
	assert "download_pdf" not in js, f"optimus/public/js now calls download_pdf: correct {page}"


def _readme_lines():
	return (_APP / "README.md").read_text().splitlines()


def test_the_readme_stays_short():
	count = len(_readme_lines())
	assert count <= _README_MAX_LINES, f"README.md has {count} lines; move detail to docs/"


def test_the_readme_opens_with_the_required_sentence():
	opening = [line for line in _readme_lines() if line.strip()][:2]
	expected = ["# Optimus", _README_OPENING]
	assert opening == expected, f"README.md must open with the lines {expected}"


def test_the_readme_holds_no_settings_row():
	"""The settings reference is in docs/configuration.md, not in the README."""
	# A layout break has a label too ("Analysis"), but it is not a setting.
	settings_fields = [f for f in _fields().values() if not f["fieldtype"].endswith(" Break")]
	labels = {f["label"].replace("`", "") for f in settings_fields if f.get("label")}
	rows = _settings_rows(_readme_lines(), labels)
	assert not rows, f"README.md repeats settings rows: {rows}"


def _settings_rows(lines, labels):
	"""The first cell of each table row that is a setting label, with or without bold."""
	cells = (re.match(r"\s*\|([^|]+)\|", line) for line in lines)
	names = (re.sub(r"[*`]|__", "", cell[1]).strip() for cell in cells if cell)
	return [name for name in names if name in labels]


@pytest.mark.parametrize(
	"line,found",
	[
		("| **Profiler Enabled** | on |", ["Profiler Enabled"]),
		("| Profiler Enabled | on |", ["Profiler Enabled"]),
		("|`Profiler Enabled`| on |", ["Profiler Enabled"]),
		("| __Profiler Enabled__ | on |", ["Profiler Enabled"]),
		("| Profiler | on |", []),
		("Profiler Enabled is on.", []),
	],
)
def test_the_readme_row_check_reads_each_row_form(line, found):
	assert _settings_rows([line], {"Profiler Enabled"}) == found


_STATE_PAGE = "docs/using-optimus.md"
_SESSION_JSON = _APP / "optimus" / "optimus" / "doctype" / "optimus_session" / "optimus_session.json"


def _diagram_states(diagram):
	"""The state names of a Mermaid state diagram, with each alias read as its label.

	A state that the diagram declares but no arrow uses also counts.
	"""
	labels = {alias: label for label, alias in re.findall(r'^\s*state\s+"([^"]+)"\s+as\s+(\w+)', diagram, re.M)}
	arrows = re.findall(r"^\s*(\[\*\]|\w+)\s*-->\s*(\[\*\]|\w+)", diagram, re.M)
	used = {labels.get(name, name) for arrow in arrows for name in arrow if name != "[*]"}
	return used | set(labels.values())


def _status_options():
	field = next(f for f in json.loads(_SESSION_JSON.read_text())["fields"] if f.get("fieldname") == "status")
	return set(field["options"].split("\n"))


def test_the_session_state_diagram_shows_each_status():
	section = _section(_STATE_PAGE, "Session statuses")
	diagram = _match(_STATE_PAGE, r"^```mermaid\n(stateDiagram.*?)^```$", re.M | re.S, text=section)[1]
	shown, options = _diagram_states(diagram), _status_options()
	assert shown == options, (
		f"{_STATE_PAGE}, '## Session statuses' diagram: missing {sorted(options - shown)}, "
		f"unknown {sorted(shown - options)}"
	)


def test_the_state_diagram_reader_counts_a_state_with_no_arrow():
	diagram = 'state "Not Real" as NR\n[*] --> Ready\n'
	assert _diagram_states(diagram) == {"Ready", "Not Real"}


# A count in a doc equals the code. CHANGELOG.md and docs/maintenance/ record the past, and
# _doc_paths() does not hold them. The number can be digits or a word, plain or bold.
_NUMBER = rf"(?<![\w+-])(\d+|{'|'.join(_NUMBER_WORDS)})\**\s+"
_COUNT_PATTERNS = {
	"analyzers": re.compile(rf"{_NUMBER}(?:built-in\s+)?analyzers\b", re.I),
	"finding types": re.compile(rf"{_NUMBER}finding\s+types\b", re.I),
	"preset fields": re.compile(r"\bsets\s+\**(\d+)\**\s+fields\b", re.I),
}


def _subset_counts():
	"""True counts of a part of a set, keyed on (file, phrase). Never add a count of a whole set.

	Take the value from the code when the code holds that part.
	"""
	from optimus import ai_fix

	# AI-FIXING section 5: only the types for which Optimus builds an AI payload.
	eligible = len(ai_fix.AI_ELIGIBLE_FINDING_TYPES)
	return {
		("docs/AI-FIXING.md", "five finding types"): eligible,
		# "between two analyzers": any pair of them, not the number of analyzers
		("docs/operations.md", "two analyzers"): 2,
	}


def _wrong_counts(document, text, expected):
	wrong = []
	subsets = _subset_counts()
	for name, pattern in _COUNT_PATTERNS.items():
		for m in pattern.finditer(text):
			phrase = " ".join(m[0].lower().split())
			number = m[1].lower()
			value = int(number) if number.isdigit() else _NUMBER_WORDS[number]
			if value != expected[name] and subsets.get((document, phrase)) != value:
				line = text.count("\n", 0, m.start()) + 1
				wrong.append(f"{document}:{line}: {phrase!r}, the code has {expected[name]}")
	return wrong


def test_every_count_in_the_docs_equals_the_code():
	from optimus import analyze

	expected = {
		"analyzers": len(analyze._BUILTIN_ANALYZERS),
		"finding types": len(_finding_types()),
		"preset fields": len(settings._SENSITIVITY_KEYS),
	}
	wrong = [hit for p in _doc_paths() for hit in _wrong_counts(_rel(p), p.read_text(), expected)]
	assert not wrong, wrong


def test_the_count_patterns_read_counts_and_not_names():
	expected = {"analyzers": 11, "finding types": 23, "preset fields": 19}
	assert not _wrong_counts("a.md", "The N+1 analyzers. **Twenty-three** finding types.", expected)
	text = "Ten\nbuilt-in analyzers, 22 finding types; it sets 18 fields."
	assert len(_wrong_counts("a.md", text, expected)) == 3
	for wrong in ("Eight analyzers", "Fifteen analyzers", "**12** analyzers", "**twelve analyzers"):
		assert _wrong_counts("a.md", wrong, expected), wrong


def test_the_subset_count_is_tied_to_the_code(monkeypatch):
	from optimus import ai_fix

	expected = {"analyzers": 11, "finding types": 23, "preset fields": 19}
	assert not _wrong_counts("docs/AI-FIXING.md", "the five finding types", expected)
	assert _wrong_counts("docs/findings.md", "the five finding types", expected)
	six = ai_fix.AI_ELIGIBLE_FINDING_TYPES | {"A New Type"}
	monkeypatch.setattr(ai_fix, "AI_ELIGIBLE_FINDING_TYPES", six)
	assert _wrong_counts("docs/AI-FIXING.md", "the five finding types", expected)


_FENCE = re.compile(r"^\s*(`{3,}(?=[^`]*$)|~{3,})")


def _prose_lines(text):
	"""(line number, line) for each line that is not in a fenced code block."""
	fence = ""
	for number, line in enumerate(text.splitlines(), 1):
		mark = _FENCE.match(line)
		if fence:
			if mark and mark[1].startswith(fence) and not line[mark.end() :].strip():
				fence = ""
		elif mark:
			fence = mark[1]
		else:
			yield number, line
	assert not fence, "a code fence is not closed"


_ATX_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")


def _heading_text(raw):
	"""The text of a heading as a reader sees it: no link target, HTML tag or emphasis mark."""
	text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", raw)
	text = re.sub(r"\[((?:`[^`]*`|[^\]])*)\](?:\([^)]*\)|\[[^\]]*\])", r"\1", text)
	# The split gives [prose, ticks, code, prose, ...]. Markup inside a code span is text.
	parts = re.split(r"(`+)(.+?)\1", text)
	for i in range(0, len(parts), 3):
		prose = re.sub(r"</?[A-Za-z][^>]*>", "", parts[i])
		prose = re.sub(r"(?<!\w)(_{1,2})(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", prose)
		parts[i] = html.unescape(prose)
	return "".join(part for i, part in enumerate(parts) if i % 3 != 1)


def _headings(text):
	return [(n, _heading_text(m[1])) for n, line in _prose_lines(text) if (m := _ATX_HEADING.match(line))]


def _github_slug(heading):
	return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


def _python_markdown_slug(heading):
	"""A copy of Python-Markdown 3.x ``toc.slugify`` (MkDocs uses it), to add no dependency."""
	value = unicodedata.normalize("NFKD", heading).encode("ascii", "ignore").decode("ascii")
	value = re.sub(r"[^\w\s-]", "", value).strip().lower()
	return re.sub(r"[-\s]+", "-", value)


def _github_anchors(text):
	seen = Counter()
	anchors = set()
	for _, heading in _headings(text):
		slug = _github_slug(heading)
		anchors.add(f"{slug}-{seen[slug]}" if seen[slug] else slug)
		seen[slug] += 1
	return anchors


def _heading_problems(text):
	problems = []
	seen = set()
	for number, heading in _headings(text):
		github, site = _github_slug(heading), _python_markdown_slug(heading)
		if github != site:
			problems.append(f"line {number}: GitHub #{github} != site #{site}")
		if github in seen:
			problems.append(f"line {number}: #{github} is on the page twice")
		seen.add(github)
	return problems


def test_doc_headings_get_one_anchor_on_github_and_on_the_site():
	# A loop, not parametrize: an empty parameter set is a skip, and CI refuses an unlisted skip.
	found = {d: _heading_problems((_APP / d).read_text()) for d in _PUBLISHED_DOCS}
	assert not any(found.values()), found


@pytest.mark.parametrize(
	"heading,github,site",
	[
		("Visible Frappe safety checks (v0.12.80)", *["visible-frappe-safety-checks-v01280"] * 2),
		("6.4b Subscription mode (local Claude CLI)", *["64b-subscription-mode-local-claude-cli"] * 2),
		("The `optimus_claude_cli_model` key", *["the-optimus_claude_cli_model-key"] * 2),
		("Retry & re-analyze", "retry--re-analyze", "retry-re-analyze"),
		("4. Capture → analyze", "4-capture--analyze", "4-capture-analyze"),
	],
)
def test_the_two_slug_rules(heading, github, site):
	assert (_github_slug(heading), _python_markdown_slug(heading)) == (github, site)


def test_the_heading_check_reports_two_anchors_and_a_repeat():
	text = "# A / B\n## [Twice](x.md)\n### __Twice__\n```\n# a / comment\n```\n"
	assert _heading_problems(text) == [
		"line 1: GitHub #a--b != site #a-b",
		"line 3: #twice is on the page twice",
	]


# A URL of a file of this repository, on the main or the develop branch.
_REPO_PREFIX = (
	r"https://(?:github\.com/aerele/optimus/(?:blob|tree|raw)|raw\.githubusercontent\.com/aerele/optimus)"
	r"(?:/refs/heads)?/(?:main|develop)"
)
_REPO_URL = re.compile(_REPO_PREFIX + "/")
_SITE_URL = re.compile(r"https://aerele\.github\.io/optimus(?=[/?]|$)")
_LINK_PATTERNS = (
	# [text](target) and ![alt](target)
	re.compile(r"""\]\(\s*<?((?:[^()<>\s]|\([^()\s]*\))*)>?(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)"""),
	# [name]: target
	re.compile(r"^ {0,3}\[(?!\^)[^\]]+\]:\s*<?([^\s>]+)"),
	# href="target" and src="target"
	re.compile(r"""\b(?:href|src)\s*=\s*["']([^"']*)["']"""),
	# a bare or <...> URL of this repository or of the docs site, without the final punctuation
	re.compile(
		rf"""((?:{_REPO_PREFIX}|https://aerele\.github\.io/optimus)"""
		r"""(?:[^\s<>()"'\]]*[^\s<>()"'\].,;:*])?)"""
	),
)
_HTML_ID = re.compile(r"""(?:(?<![-\w])id|<a\s[^>]*?(?<![-\w])name)\s*=\s*["']([^"']+)["']""")
_LINE_ANCHOR = re.compile(r"L\d+(-L\d+)?")
# A newline before a blank line, heading, list item or table row ends a block.
_BLOCK_END = r"\n(?=[ \t]*(?:\n|#{1,6}[ \t]|[-*+][ \t]|\d+[.)][ \t]|\|))"
# An HTML comment, or a code span. A code span can go over lines, but not over two blocks.
_NOT_LINK_TEXT = re.compile(rf"<!--.*?-->|(`+)(?:(?!{_BLOCK_END}).)+?\1", re.S)

# Each mkdocs.yml ``exclude_docs`` pattern and the paths under docs/ that it matches.
_SITE_EXCLUDES = {
	"optimus_raw_report_*.html": r"(.*/)?optimus_raw_report_[^/]*\.html",
	"maintenance/": r"(.*/)?maintenance(/.*)?",
	"/requirements.txt": r"requirements\.txt",
}


def _links(text):
	"""(line number, target) for each link outside fenced blocks, code spans and HTML comments."""
	prose = dict(_prose_lines(text))
	# A fenced line stays as an empty line: it ends a block, and the line numbers do not move.
	joined = "\n".join(prose.get(n, "") for n in range(1, len(text.splitlines()) + 1))
	visible = _NOT_LINK_TEXT.sub(lambda m: ("`code`" if m[1] else "") + "\n" * m[0].count("\n"), joined)
	for number, line in enumerate(visible.split("\n"), 1):
		for target in sorted({m[1] for pattern in _LINK_PATTERNS for m in pattern.finditer(line)}):
			yield number, target


def _site_file(page):
	"""The file under docs/ that the docs site serves at ``page``. None: the site has no such URL."""
	docs = _APP / "docs"
	page = page.strip("/")
	if page.endswith(".md"):
		return None  # the site serves a page made from the .md file, not the file
	if Path(page).suffix:
		return docs / page
	ends = ("index.md", "README.md", "index.html")
	names = [f"{page}.md", *(f"{page}/{end}" for end in ends)] if page else list(ends)
	return next((docs / name for name in names if (docs / name).is_file()), docs / names[0])


def _link_target(source, target):
	"""(file, anchor) that a link names in the working tree. A file of None is a broken link.

	None in place of the pair: the test does not check the link.
	"""
	address, _, anchor = target.partition("#")
	address, _, query = address.partition("?")
	address = unquote(address)
	if repo := _REPO_URL.match(address):
		# With ?plain=1 GitHub shows the source of a .md file, so a line anchor works there.
		if query == "plain=1" and _LINE_ANCHOR.fullmatch(anchor):
			anchor = ""
		return _APP / address[repo.end() :], anchor
	if site := _SITE_URL.match(address):
		return _site_file(address[site.end() :]), anchor
	if re.match(r"[a-z][a-z0-9+.-]*:|//", address, re.I):
		return None  # tel:, mailto:, vscode: and other hosts
	if not address:
		return source, anchor
	base = _APP if address.startswith("/") else source.parent
	return base / address.lstrip("/"), anchor


def _has_anchor(path, anchor):
	if path.is_dir():
		path = path / "README.md"
	if not path.is_file():
		return False
	if path.suffix == ".md":
		text = path.read_text()
		prose = "\n".join(line for _, line in _prose_lines(text))
		return anchor in _github_anchors(text) or anchor in _HTML_ID.findall(prose)
	if path.suffix == ".html":
		return anchor in _HTML_ID.findall(path.read_text())
	return _LINE_ANCHOR.fullmatch(anchor) is not None


def _is_excluded_from_site(path):
	docs = _APP / "docs"
	if not path.is_relative_to(docs):
		return False
	relative = path.relative_to(docs).as_posix()
	return any(re.fullmatch(pattern, relative) for pattern in _SITE_EXCLUDES.values())


def _is_broken(source, target):
	found = _link_target(source, target)
	if found is None:
		return False
	path, anchor = found
	if path is None:
		return True
	resolved = path.resolve()
	if not resolved.is_relative_to(_APP) or not path.exists() or _is_excluded_from_site(resolved):
		return True
	if _is_broken_on_the_site(source, target, resolved):
		return True
	return bool(anchor) and not _has_anchor(path, unquote(anchor))


def _is_broken_on_the_site(source, target, resolved):
	"""A path link that works on GitHub but not on the site, which holds only the files of docs/.

	A page of the site must use a full URL to name a file out of docs/, and cannot name a folder.
	"""
	docs = _APP / "docs"
	if source.suffix != ".md" or not source.is_relative_to(docs):
		return False
	address = target.partition("#")[0].partition("?")[0]
	if not address or re.match(r"[a-z][a-z0-9+.-]*:|//", address, re.I):
		return False
	return address.startswith("/") or not resolved.is_relative_to(docs) or resolved.is_dir()


@pytest.mark.parametrize("path", _doc_paths(), ids=_rel)
def test_doc_links_resolve(path):
	broken = [
		f"{_rel(path)}:{number}: {target}"
		for number, target in _links(path.read_text())
		if _is_broken(path, target)
	]
	assert not broken, broken


def test_the_link_scan_finds_each_link_form():
	text = (
		'[a](one.md "t") [![b](two.png)](<three.md>) <img src="four.png">\n'
		"[c]: five.md\n"
		"See https://aerele.github.io/optimus/six/. `[no](code.md)`\n"
		"```\n[no](fenced.md)\n```\n"
	)
	bare = "https://raw.githubusercontent.com/aerele/optimus/develop/a.png."
	assert [target for _, target in _links(bare)] == [bare[:-1]]
	assert [target for _, target in _links(text)] == [
		"four.png",
		"one.md",
		"three.md",
		"two.png",
		"five.md",
		"https://aerele.github.io/optimus/six/",
	]


@pytest.mark.parametrize(
	"text,found",
	[
		("A `long\ncode` span, then [x](nope.md) and `y`.", [(2, "nope.md")]),
		("A span `[no](code.md)\nover two lines` here.", []),
		("- a ` stray\n- [x](nope.md) `y`", [(2, "nope.md")]),
		("a ` stray\n\n[x](nope.md) `y`", [(3, "nope.md")]),
		("| a ` |\n| [x](nope.md) `y` |", [(2, "nope.md")]),
		("<!-- [no](a.md) --> [x](b.md)", [(1, "b.md")]),
		("<!--\n[no](a.md)\n\n```\n```\n[no](b.md)\n-->\n[x](c.md)", [(8, "c.md")]),
		("`<!--` [x](a.md) -->", [(1, "a.md")]),
	],
)
def test_the_link_scan_reads_code_spans_and_comments(text, found):
	assert list(_links(text)) == found


@pytest.mark.parametrize(
	"target,broken",
	[
		("AI-FIXING.md#visible-frappe-safety-checks-v01280", False),
		("AI-FIXING.md#no-such-heading", True),
		("no-such-file.md", True),
		("../..", True),  # exists, but is outside the repository
		("../optimus/analyze.py#L1-L9", True),  # out of docs/: broken on the site
		("../SECURITY.md", True),
		("../README.md#install", True),
		("assets/", True),  # the site cannot link a folder
		("/docs/AI-FIXING.md", True),
		("https://github.com/aerele/optimus/blob/develop/SECURITY.md", False),
		("https://github.com/aerele/optimus/blob/develop/no-such-file.md", True),
		("https://github.com/aerele/optimus/raw/main/no-such-file.md", True),
		("https://raw.githubusercontent.com/aerele/optimus/main/SECURITY.md", False),
		("https://raw.githubusercontent.com/aerele/optimus/develop/no-such-file.md", True),
		("https://raw.githubusercontent.com/aerele/optimus/refs/heads/main/no-such-file.md", True),
		("https://github.com/aerele/optimus/blob/main/SECURITY.md", False),
		("https://github.com/aerele/optimus/blob/main/no-such-file.md", True),
		("https://aerele.github.io/optimus/AI-FIXING/#5-eligible-finding-types", False),
		("https://aerele.github.io/optimus/no-such-page/", True),
		("https://aerele.github.io/optimus/playground/", False),
		("https://example.com/no-such-page", False),
		("mailto:someone@example.com", False),
		("https://aerele.github.io/optimus/AI-FIXING.md", True),
		("https://github.com/aerele/optimus/blob/main/SECURITY.md?plain=1#L1", False),
		("https://github.com/aerele/optimus/blob/main/SECURITY.md?plain=1#L1-L9", False),
		("https://github.com/aerele/optimus/blob/main/SECURITY.md?plain=1#no-such-heading", True),
		("https://github.com/aerele/optimus/blob/main/SECURITY.md#L1", True),
		("maintenance/test-prune-2026-11.md", True),
		("maintenance/", True),
		("requirements.txt", True),
		("optimus_raw_report_eb7d4af777c13a4e821529.html", True),
		("https://aerele.github.io/optimus/maintenance/test-prune-2026-11/", True),
		("https://github.com/aerele/optimus/blob/main/docs/requirements.txt", True),
	],
)
def test_the_link_check_maps_each_target(target, broken):
	assert _is_broken(_APP / "docs" / "AI-REFRESH.md", target) is broken


@pytest.mark.parametrize("target", ["docs/AI-FIXING.md", "optimus/analyze.py#L1-L9", "docs/assets/"])
def test_a_page_that_is_not_on_the_site_can_link_by_path(target):
	assert not _is_broken(_APP / "README.md", target)


def test_the_site_excludes_are_those_of_mkdocs():
	# Read as text: yaml.safe_load cannot read the !!python/name tag in mkdocs.yml.
	found = _exclude_patterns((_APP / "mkdocs.yml").read_text())
	assert list(_SITE_EXCLUDES) == found, (
		f"mkdocs.yml exclude_docs holds {found}. Make _SITE_EXCLUDES in this test equal to it."
	)


def _exclude_patterns(config):
	"""The lines of the ``exclude_docs: |`` block. A blank line does not end the block."""
	block = _match("mkdocs.yml", r"(?m)^exclude_docs: \|\n((?:[ \t]+\S.*\n|[ \t]*\n)+)", text=config)
	return block[1].split()


def test_the_exclude_reader_reads_past_a_blank_line():
	assert _exclude_patterns("exclude_docs: |\n  a/\n\n  b.html\n\nvalidation:\n  links: 1\n") == ["a/", "b.html"]


@pytest.mark.parametrize(
	"path,excluded",
	[
		("docs/maintenance", True),
		("docs/a/maintenance/b.md", True),
		("docs/a/optimus_raw_report_1.html", True),
		("docs/requirements.txt", True),
		("docs/a/requirements.txt", False),
		("docs/AI-FIXING.md", False),
		("optimus/maintenance.py", False),
		("requirements.txt", False),
	],
)
def test_each_exclude_pattern_matches_like_mkdocs(path, excluded):
	assert _is_excluded_from_site(_APP / path) is excluded


@pytest.mark.parametrize("document", ["CHANGELOG.md", "SECURITY.md"])
def test_documented_hook_check_command_matches_the_registered_hook(document):
	text = (_APP / document).read_text()
	checks = re.findall(r"bench --site <site> execute frappe\.get_\w+[^`\n]*", text)
	assert checks, f"{document}: no 'bench --site <site> execute frappe.get_…' hook check command"
	command = 'bench --site <site> execute frappe.get_doc_hooks | grep -o \'"Error Log": {[^}]*}\''
	wrong = [check for check in checks if check != command]
	assert not wrong, f"{document}: the hook check command must be {command!r}, not {wrong}"
	registered = hooks.doc_events["Error Log"]["before_insert"]
	assert registered == "optimus.error_log_mask.mask_error_log", f"hooks.py now registers {registered}: correct {document}"


@pytest.mark.parametrize("path", _doc_paths() + _playground_files(), ids=_rel)
def test_docs_have_no_phase_wording(path):
	"""The docs say "line profiling", not "Phase 1/2" (the doctype name is the one exception)."""
	text = path.read_text()
	lines = _prose_lines(text) if path.suffix == ".md" else enumerate(text.splitlines(), 1)
	hits = [f"{_rel(path)}:{n}: {line}" for n, line in lines if PHASE_RE.search(line.replace(DOCTYPE_NAME, ""))]
	assert not hits, f"/{PHASE_RE.pattern}/ is not permitted; say 'line profiling': {hits}"


# APP-1: the sample report and the capture notes come from a real machine and site. The site
# publishes them.
_PRIVATE_MARKERS = {
	"home folder": r"/home/(?!frappe(?![\w.-]))[\w.-]+",
	"macOS home folder": r"/Users/[\w.-]+",
	"Claude folder": r"(?<![\w-])\.claude(?![\w-])",
	"worktree path": r"worktrees",
	"local port": r"localhost:\d+",
	"IPv4 address": r"(?<![\w.])(?!(?:127\.0\.0\.1|0\.0\.0\.0)(?!\d))(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d)",
	"session id": r"\bsid=",
	"bearer token": r"\bBearer\b",
	"e-mail address": (
		r"[\w.+-]+@(?!(?:[\w-]+\.)*(?:example\.com|aerele\.in)(?![\w-]|\.\w))(?:[\w-]+\.)+[A-Za-z]{2,}"
	),
}


def _private_files():
	docs = _APP / "docs"
	return sorted(
		p for pattern in ("samples/*.html", "samples/*.md", "assets/*.md") for p in docs.glob(pattern)
	)


def _private_hits(text):
	"""(line number, marker name) for each private marker, also in escaped and URL-encoded text."""
	hits = set()
	for number, line in enumerate(text.splitlines(), 1):
		for form in (line, unquote(html.unescape(line))):
			hits |= {(number, name) for name, pattern in _PRIVATE_MARKERS.items() if re.search(pattern, form)}
	return sorted(hits)


def test_the_published_sample_and_capture_notes_hold_no_private_marker():
	files = _private_files()
	assert _APP / "docs" / "samples" / "sample-report.html" in files
	# the value is not printed: a CI log is public
	hits = [f"{_rel(p)}:{n}: {name}" for p in files for n, name in _private_hits(p.read_text())]
	assert not hits, f"remove the private text (see _PRIVATE_MARKERS): {hits}"


@pytest.mark.parametrize(
	"text,marker",
	[
		("/home/dev/bench/apps/x.py", "home folder"),
		("/home/frappe-dev/x", "home folder"),
		("vscode://file%2Fhome%2Fdev%2Fx.py", "home folder"),
		("/Users/dev/bench", "macOS home folder"),
		("&#47;Users&#47;dev&#47;bench", "macOS home folder"),
		("~/.claude/plans/a.md", "Claude folder"),
		("/srv/app/worktrees/a", "worktree path"),
		("http://localhost:8000/app", "local port"),
		("host 10.0.0.5.", "IPv4 address"),
		("127.0.0.10", "IPv4 address"),
		("/api/method/x?sid=abc123", "session id"),
		("Authorization: Bearer abc", "bearer token"),
		("dev@realcompany.com", "e-mail address"),
		("a@example.com.evil.io", "e-mail address"),
	],
)
def test_the_private_scan_finds_each_marker(text, marker):
	assert (1, marker) in _private_hits(text)


@pytest.mark.parametrize(
	"text",
	[
		"/home/frappe/frappe-bench/apps/erpnext",
		"127.0.0.1 0.0.0.0 version 0.12.197",
		"a@example.com b@mail.example.com hello@aerele.in.",
		"@frappe.whitelist() and https://docs.claude.com/en",
		"the /home/<user> and /Users/ folders",
	],
)
def test_the_private_scan_permits_synthetic_text(text):
	assert not _private_hits(text)


def test_the_changelog_has_an_entry_for_the_current_version():
	"""A user-visible change bumps ``__version__``; the changelog then needs its entry."""
	import optimus

	changelog = " ".join((_APP / "CHANGELOG.md").read_text(encoding="utf-8").split())
	heading = f"## [{optimus.__version__}]"
	assert heading in changelog, f"CHANGELOG.md: add the entry '{heading}'"


def _index_advice_text(key):
	from optimus.renderer import index_recipes, recipe_enrichment

	return {
		"NO_INDEX_TITLE": recipe_enrichment.NO_INDEX_TITLE.format(table="<table>", column="<column>"),
		"NO_INDEX_UNKNOWN_TITLE": recipe_enrichment.NO_INDEX_UNKNOWN_TITLE.format(table="<table>", column="<column>"),
		"NO_VERDICT": index_recipes.NO_VERDICT,
		"_NARROWS": index_recipes._NARROWS.strip(),
		"NO_INDEX_ACTION_TITLE": recipe_enrichment.NO_INDEX_ACTION_TITLE,
		"SORT_STAYS_NOTES[Filesort]": recipe_enrichment.SORT_STAYS_NOTES["Filesort"],
		"failed-advice log line": '"optimus: index advice failed"',
	}[key]


@pytest.mark.parametrize("document,key", [
	*((document, key) for document in ("docs/AI-FIXING.md", "CHANGELOG.md") for key in (
		"NO_INDEX_TITLE", "NO_INDEX_UNKNOWN_TITLE", "NO_VERDICT", "_NARROWS", "failed-advice log line",
	)),
	# the CHANGELOG never quoted these two
	("docs/AI-FIXING.md", "NO_INDEX_ACTION_TITLE"),
	("docs/AI-FIXING.md", "SORT_STAYS_NOTES[Filesort]"),
])
def test_the_doc_quotes_the_index_advice_text_the_code_shows(document, key):
	"""The docs quote the index-advice texts the report shows, so they stay in step with the code."""
	text = " ".join((_APP / document).read_text(encoding="utf-8").split())
	quote = _index_advice_text(key)
	found = quote in text
	assert found, f"{document}: quote the {key} text of the code: {quote!r}"


# ----------------------------------------------------------------------------------------
# Playground
# The Playground (docs/playground/): a static tour of Optimus with sample data.
# ----------------------------------------------------------------------------------------

_PLAYGROUND = _APP / "docs" / "playground"
_PILL_CSS = _APP / "optimus" / "public" / "css" / "floating_widget.css"
_LABEL_SOURCES = (
	"optimus/public/js/floating_widget.js",
	"optimus/public/js/optimus_pill_state.js",
	"optimus/optimus/doctype/optimus_session/optimus_session.js",
)
# The literal of a __(), ui() or setting() call. Group 2 is the source text, escapes included.
_LITERAL = r"""\(\s*(["'])((?:\\.|(?!\1).)*)\1"""
_PLAYGROUND_CSP = (
	"default-src 'self'; img-src 'self' data:; style-src 'self'; base-uri 'none'; form-action 'none'"
)
_SAMPLE_SECTIONS = ["findings", "line-drilldown", "per-action", "top-queries"]


def _calls(name, text):
	return {m[1] for m in re.findall(rf"\b{name}{_LITERAL}", text)}


def _field_labels(path):
	return {field["label"] for field in json.loads(path.read_text())["fields"] if field.get("label")}


def _code_labels():
	"""Each label that the widget, the pill, the session form and the session fields show."""
	labels = _field_labels(_SESSION_JSON)
	for source in _LABEL_SOURCES:
		labels |= _calls("__", (_APP / source).read_text(encoding="utf-8"))
	return labels


def _playground(name):
	return (_PLAYGROUND / name).read_text(encoding="utf-8")


def test_the_playground_labels_are_those_of_the_code():
	script = _playground("playground.js")
	page = "docs/playground/playground.js"
	used = _calls("ui", script)
	assert len(used) > 40, f"{page}: only {len(used)} ui() labels"
	assert not used - _code_labels(), f"{page}: no code shows these ui() labels: {used - _code_labels()}"
	settings_used = _calls("setting", script)
	unknown = settings_used - _field_labels(_SETTINGS_JSON)
	assert settings_used and not unknown, f"{page}: setting() names no field of Optimus Settings: {unknown}"
	states_used = _calls("status", script)
	unknown = states_used - _status_options()
	assert states_used and not unknown, f"{page}: status() names no session status: {unknown}"


def test_the_playground_page_holds_no_label():
	page = _playground("index.html")
	values = re.findall(r"""\b(?:aria-label|title|alt|value|placeholder)="([^"]*)\"""", page)
	assert values
	texts = [re.sub(r"<!--.*?-->|<[^>]*>", " ", page, flags=re.S), *values]
	texts = [html.unescape(text) for text in texts]
	held = sorted(
		label
		for label in _code_labels()
		if len(label) >= 4 and any(re.search(rf"(?<!\w){re.escape(label)}(?!\w)", text) for text in texts)
	)
	assert not held, f"docs/playground/index.html holds labels of the code; move them to playground.js: {held}"


def test_the_playground_says_that_it_is_simulated():
	page = _playground("index.html")
	sentence = "A simulated tour. Optimus does not run on this page."
	name = "docs/playground/index.html"
	assert page.count(sentence) == 3, f"{name}: {sentence!r} must be in the title, banner and footer"
	assert re.search(rf"<title>[^<]*{re.escape(sentence)}</title>", page), f"{name}: <title> lacks {sentence!r}"
	assert f"<footer>{sentence}</footer>" in page, f"{name}: <footer> must be {sentence!r}"
	assert 'type="password"' not in page + _playground("playground.js"), "the Playground has a password field"


def test_the_playground_blocks_outside_requests_and_inline_styles():
	page = _playground("index.html")
	first = re.search(r"<head>\s*(<[^>]*>)", page)[1]
	assert first == f'<meta http-equiv="Content-Security-Policy" content="{_PLAYGROUND_CSP}">'
	assert "<style" not in page
	script = _playground("playground.js")
	assert not re.search(r"""\sstyle\s*=|setAttribute\(\s*["']style""", page + script)
	# h() passes each attribute to setAttribute, and the CSP blocks a style attribute
	assert not re.search(r"""\bstyle["']?\s*:""", script), "playground.js: h() gets a style attribute"


def test_the_playground_report_frame_is_boxed():
	frames = re.findall(r"<iframe\b[^>]*>", _playground("index.html"))
	assert len(frames) == 1
	assert 'sandbox="allow-same-origin"' in frames[0] and 'title="Sample Optimus report"' in frames[0]
	assert "src=" not in frames[0]  # the script sets it on the first report step


def test_the_playground_uses_the_classes_of_the_pill():
	script, css = _playground("playground.js"), _PILL_CSS.read_text(encoding="utf-8")
	used = set(re.findall(r"\bfp-[\w-]+", script))
	assert {"fp-label", "fp-elapsed", "fp-state-inactive"} <= used
	assert not used - set(re.findall(r"\.(fp-[\w-]+)", css))
	assert "frappe-profiler-widget" in script and "#frappe-profiler-widget" in css


def test_the_playground_has_18_steps():
	numbers = re.findall(r"^\tstep\((\d+),", _playground("playground.js"), re.M)
	assert [int(n) for n in numbers] == list(range(1, 19)), (
		f"docs/playground/playground.js: the '\\tstep(N,' lines must be 1 to 18, found {numbers}"
	)


def _playground_targets():
	"""Each href and src of the page, and each file name that the script holds."""
	targets = re.findall(r"""\b(?:href|src)\s*=\s*"([^"]*)\"""", _playground("index.html"))
	targets += re.findall(r"""["']([\w./-]+\.(?:html|png|gif|css|js)(?:#[\w-]*)?)["']""", _playground("playground.js"))
	return [t for t in targets if not t.startswith("data:")]


def _playground_link_is_broken(target):
	"""The page is served at <site>/playground/, so a relative link is a site address."""
	if re.match(r"[a-z][a-z0-9+.-]*:|//", target, re.I):
		return _is_broken(_PLAYGROUND / "index.html", target)
	address, _, anchor = target.partition("#")
	page = posixpath.normpath(posixpath.join("playground", address))
	if page.startswith(("..", "/")):
		return True
	if page == "playground/floating_widget.css":  # the build copies it, git does not hold it
		path = _PILL_CSS
	else:
		path = _site_file("" if page == "." else page)
	if path is None or not path.is_file():
		return True
	return bool(anchor) and not _has_anchor(path, anchor)


def test_the_playground_links_resolve():
	targets = _playground_targets()
	sections = sorted(t.split("#")[1] for t in targets if "sample-report.html#" in t)
	assert sections == _SAMPLE_SECTIONS, (
		f"docs/playground: the sample-report.html# links are {sections}, expected {_SAMPLE_SECTIONS}"
	)
	for needed in ("sales-invoice.png", "../playground/floating_widget.css"):
		assert needed in targets, f"docs/playground: no reference to {needed!r}"
	broken = [t for t in targets if _playground_link_is_broken(t)]
	assert not broken, f"docs/playground: broken links {broken}"


@pytest.mark.parametrize(
	"target,broken",
	[
		("../getting-started/", False),
		("../", False),
		("../samples/sample-report.html#findings", False),
		("../samples/sample-report.html#no-such-section", True),
		("../no-such-page/", True),
		("../../README.md", True),
		("no-such-frame.png", True),
		("../playground/floating_widget.css", False),
	],
)
def test_the_playground_link_check_maps_each_target(target, broken):
	assert _playground_link_is_broken(target) is broken


def test_the_playground_script_parses():
	if not shutil.which("node"):
		pytest.skip("node not installed")
	path = str(_PLAYGROUND / "playground.js")
	result = subprocess.run(["node", "--check", path], capture_output=True, text=True)
	assert result.returncode == 0, result.stderr


# Playground: the tour types figures and finding titles of the sample report by hand. A new
# sample fails these tests until the tour agrees. Two forms are not the same on the two sides:
# the session form shows a time in milliseconds ("19,370"), and the report shows seconds
# ("19.37s"). The picker shows one decimal ("891.0ms"), and the call tree of the report shows
# none ("891ms").


def _sample_text():
	"""The text that a reader of the sample report sees, with single spaces."""
	page = (_APP / "docs" / "samples" / "sample-report.html").read_text(encoding="utf-8")
	page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S)
	return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", page)).split())


def _mock_field(label):
	"""The value that the mock session form shows for a field."""
	pattern = rf'field\(ui\("{re.escape(label)}"\), "([^"]*)"\)'
	return re.search(pattern, _playground("playground.js"))[1]


def _mock_finding_rows():
	pattern = r'findingRow\("(\w+)", findingType\("([^"]+)"\), "([^"]*)"\)'
	return re.findall(pattern, _playground("playground.js"))


def test_the_playground_findings_are_in_the_sample():
	rows, sample = _mock_finding_rows(), _sample_text()
	calls = len(re.findall(r"(?<!function )\bfindingRow\(", _playground("playground.js")))
	assert len(rows) == calls == 6
	missing = [f"{severity} {title}" for severity, _, title in rows if f"{severity} {title}" not in sample]
	assert not missing, missing


def test_the_playground_finding_types_are_those_of_the_doctype():
	used = {finding_type for _, finding_type, _ in _mock_finding_rows()}
	unknown = used - set(_finding_types())
	assert used and not unknown, unknown


def test_the_playground_severity_counts_are_those_of_the_sample():
	script = _playground("playground.js")
	counts = {name: number for number, name in re.findall(r'"(\d+) (High|Medium|Low)"', script)}
	assert f"{counts['High']} high · {counts['Medium']} medium · {counts['Low']} low" in _sample_text()


def test_the_playground_totals_are_those_of_the_sample():
	def number(label):
		return int(_mock_field(label).replace(",", ""))

	# the total row of the per-action table: actions, duration, queries, query time
	row = "Total / {} actions {:.2f}s {} {:.2f}s".format(
		number("Total Requests"),
		number("Total Duration (ms)") / 1000,
		number("Total Queries"),
		number("Total Query Time (ms)") / 1000,
	)
	assert row in _sample_text(), row


def test_the_playground_picker_functions_are_in_the_sample():
	rows = re.findall(r'row\("([\w.]+)", " \(([\d.]+m?s) ·', _playground("playground.js"))
	assert len(rows) == 3
	sample = _sample_text()
	for dotted, time in rows:
		module, function = dotted.rsplit(".", 1)
		path = re.escape(module.replace(".", "/") + ".py")
		frame = rf"(?<![\w.]){function} {path}:\d+ · {re.escape(time.replace('.0ms', 'ms'))}"
		assert re.search(frame, sample), (dotted, time)


def test_the_playground_session_and_query_floor_are_those_of_the_sample():
	script, sample = _playground("playground.js"), _sample_text()
	assert re.search(r'var SESSION = "([^"]+)"', script)[1] in sample
	assert "more than 10 ms" in script and "No queries cleared the 10ms display floor" in sample


@pytest.mark.parametrize("helper", ["ui", "setting", "status", "desk", "findingType"])
def test_each_label_helper_takes_a_literal(helper):
	"""A label from a variable would pass the label checks without a look."""
	script = _playground("playground.js")
	calls = len(re.findall(rf"(?<!function )\b{helper}\(", script))
	literal = len(re.findall(rf"\b{helper}{_LITERAL}", script))
	assert calls and calls == literal, (
		f"docs/playground/playground.js: give each {helper}( call a literal text: "
		f"{calls} calls, {literal} literal"
	)


def test_no_name_in_the_script_hides_a_label_helper():
	script = _playground("playground.js")
	parameters = ",".join(re.findall(r"function\s*\w*\(([^)]*)\)", script))
	hidden = {"ui", "setting", "status", "desk", "findingType"}
	declared = {name.strip() for name in parameters.split(",")}
	assert not declared & hidden, declared & hidden


def test_the_playground_picker_ticks_no_function_for_the_user():
	"""As the real dialog: it ticks no framework function (line_profile/picker.py, "recommended")."""
	script = _playground("playground.js")
	assert 'h("input", { type: "checkbox", class: "pick" })' in script
	assert "☑" not in script
	assert 'ui("Pick at least one function to line-profile.")' in script


def test_the_playground_report_loses_its_outside_links():
	"""The CSP blocks such a link, and the frame then shows an error page for the rest of the tour."""
	script = _playground("playground.js")
	assert """querySelectorAll('a[href]:not([href^="#"])')""" in script
	assert 'removeAttribute("href")' in script
	# a frame that left the sample gets a new frame
	assert "reloadReport" in script and "frame.cloneNode(false)" in script


def test_the_playground_has_links_that_need_no_script():
	page = _playground("index.html")
	noscript = re.search(r"<noscript>(.*?)</noscript>", page, re.S)[1]
	assert 'href="../samples/sample-report.html"' in noscript and 'href="../"' in noscript
	assert re.search(r'<p class="banner">[^\n]*<a href="\.\./">', page)
	fallback = re.search(r'<p class="fallback">(.*?)</p>', page, re.S)[1]
	assert 'href="../samples/sample-report.html"' in fallback
