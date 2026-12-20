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
