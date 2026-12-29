"""Reading JSON that someone else wrote.

Inside a Worker, Python's parser runs out of stack at about 5,000 levels of nesting, and that stops the whole
runtime instead of raising RecursionError. So the depth is counted first.
"""

from __future__ import annotations

import json
import re

MAX_DEPTH = 50  # nothing we read comes close
_PART = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+(?:"|\\?\Z)|[\[{]|[\]}]', re.S)  # a string, even one that never ends, or a bracket


def read_json(text: str):
    """Raises ValueError for anything that isn't JSON or is nested too deeply."""
    depth = 0
    for part in _PART.finditer(text):
        first = part[0][0]
        if first in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise ValueError("nested too deeply")
        elif first in "]}":
            depth -= 1
    return json.loads(text)
