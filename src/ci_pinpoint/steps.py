"""What to call the steps that failed.

The CI API names them when a run is fetched by URL. For a log file they come from the
log itself: the titles of the sections that report an error. Two things need care.

* **A title can say nothing.** Travis prints ``The command "npm install" failed and
  exited with 1`` after the fold of that command has closed, so the error belongs to
  no step of its own. The line quotes the command, which is the name to use.
* **A title can say too much.** It stands in front of the fenced log in the prompt, and
  it is text the build printed: anyone who can open a pull request can print a
  ``$ command`` line. So a name that addresses a model is withheld, a long command is
  cut, and only the first few names are listed.

The same names also label the excerpt (``step_labels``): each block is preceded by
the step it belongs to and whether that step reported an error, so an error printed
by a step that then succeeded can be told from the one that failed the build.
"""

from __future__ import annotations

from collections.abc import Sequence

from ci_pinpoint.injection import defuse, instruction_like
from ci_pinpoint.models import LineKind, NormalizedLog
from ci_pinpoint.normalize import PREAMBLE_TITLE, TOP_LEVEL_TITLE, TRAVIS_EXIT_RE, UNTITLED

MAX_NAME_CHARS = 200
MAX_NAMES = 5
WITHHELD = "(name withheld: it contains text addressed to an AI model)"
_PLACEHOLDERS = frozenset({PREAMBLE_TITLE, TOP_LEVEL_TITLE, UNTITLED})


def failed_steps(log: NormalizedLog) -> list[str]:
    """The steps that reported an error, named from the log, in log order."""
    quoted: dict[int, list[str]] = {}
    for line in log.lines:
        if line.kind is LineKind.ERROR_ANNOTATION:
            match = TRAVIS_EXIT_RE.match(line.text)
            if match:
                quoted.setdefault(line.section, []).append(match.group(1))
    names: list[str] = []
    for section in log.sections:
        if not section.has_error:
            continue
        if section.title in _PLACEHOLDERS:
            names += quoted.get(section.index, [])
        else:
            names.append(section.title)
    return list(dict.fromkeys(name for name in names if name.strip()))


def prompt_name(name: str) -> str:
    """A job or step name that is safe to put in front of the fenced log."""
    if instruction_like(name):
        return WITHHELD
    text = " ".join(name.split())
    if len(text) > MAX_NAME_CHARS:
        text = text[: MAX_NAME_CHARS - 3].rstrip() + "..."
    return defuse(text)


def prompt_names(names: Sequence[str]) -> str:
    listed = ", ".join(prompt_name(name) for name in names[:MAX_NAMES])
    more = len(names) - MAX_NAMES
    return f"{listed} and {more} more" if more > 0 else listed


# Bump when the wording of the step labels or the rule that explains them changes.
STEP_LABELS_VERSION = "1"
_LABEL_PREFIX = "## step"
_OUTSIDE = "## outside any step"


def failed_sections(log: NormalizedLog) -> set[int]:
    """The sections whose step reported an error.

    A section with an error annotation reported one. Travis also prints
    ``The command "X" failed and exited with N`` after the fold that ran ``X`` has
    closed, so that line sits in a section of its own; the fold whose ``$ X`` line
    it quotes is the step that failed.
    """
    return _outcomes(log)[0]


def _outcomes(log: NormalizedLog) -> tuple[set[int], set[int]]:
    """The failed sections, and the sections whose error was traced to another one."""
    failed = {section.index for section in log.sections if section.has_error}
    traced: set[int] = set()
    commands: dict[str, int] = {}  # the latest section each "$ command" ran in, so far
    for line in log.lines:
        if line.text.startswith("$ "):
            commands[line.text[2:].strip()] = line.section
        if line.kind is LineKind.ERROR_ANNOTATION:
            match = TRAVIS_EXIT_RE.match(line.text)
            ran_in = commands.get(match.group(1).strip()) if match else None
            if ran_in is not None and ran_in != line.section:
                failed.add(ran_in)
                traced.add(line.section)
    return failed, traced


def step_labels(log: NormalizedLog) -> dict[int, str] | None:
    """A label per section, saying which step its lines belong to and whether that step
    reported an error; ``None`` when the log does not say.

    Labels are only worth showing when they tell steps apart: a log needs two or more
    titled steps and at least one that reported an error, or every block would be
    labelled "no error reported", which is not known for a log without sections.
    """
    titled = [s for s in log.sections if s.title not in _PLACEHOLDERS]
    failed, traced = _outcomes(log)
    if len(titled) < 2 or not failed:
        return None
    first_command: dict[int, str] = {}
    for line in log.lines:
        if line.text.startswith("$ ") and line.section not in first_command:
            first_command[line.section] = line.text
    labels: dict[int, str] = {}
    for section in log.sections:
        outcome = "reported an error" if section.index in failed else "no error reported"
        if section.title in _PLACEHOLDERS:
            # Its own error only: Travis's exit line for a fold names the fold instead.
            own = section.index in failed and section.index not in traced
            labels[section.index] = f"{_OUTSIDE} ({outcome})" if own else _OUTSIDE
            continue
        name = section.title
        command = first_command.get(section.index)
        if command and command[2:].strip() != name.strip():
            name = f"{name}: {command}"
        labels[section.index] = f"{_LABEL_PREFIX} {prompt_name(name)} ({outcome})"
    return labels
