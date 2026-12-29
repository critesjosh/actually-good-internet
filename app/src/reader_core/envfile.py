"""Load KEY=value lines from the Worker's local .dev.vars file into os.environ (no extra dependency).

Existing environment variables win, so `KEY=... uv run ...` still overrides the file.
Supports blank lines, `# comments`, `export KEY=...`, quoted values, and inline
`# comments` after unquoted values. Malformed lines are reported and skipped.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class MalformedValue(ValueError):
    pass


def parse_value(raw: str) -> str:
    raw = raw.strip()
    if raw[:1] in ("'", '"'):
        quote = raw[0]
        end = raw.find(quote, 1)
        if end == -1:
            raise MalformedValue("unterminated quote")
        rest = raw[end + 1 :].strip()
        if rest and not rest.startswith("#"):
            raise MalformedValue("unexpected text after closing quote")
        return raw[1:end]
    # Unquoted: an inline comment starts at whitespace followed by '#'.
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def parse_env(text: str) -> tuple[dict[str, str], list[str]]:
    values: dict[str, str] = {}
    problems: list[str] = []
    for n, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, raw = line.partition("=")
        key = key.strip()
        if not sep or not _NAME.match(key):
            problems.append(f"line {n}: expected NAME=value")
            continue
        try:
            value = parse_value(raw)
        except MalformedValue as exc:
            problems.append(f"line {n}: {exc}")
            continue
        if value:
            values[key] = value
    return values, problems


def load_env(path: Path | None = None) -> None:
    path = path or Path(__file__).resolve().parents[2] / ".dev.vars"
    if not path.is_file():
        return
    values, problems = parse_env(path.read_text())
    for p in problems:
        print(f"warning: {path}: {p} (skipped)", file=sys.stderr)
    for key, value in values.items():
        os.environ.setdefault(key, value)
