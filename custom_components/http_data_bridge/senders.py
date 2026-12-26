"""Render the native flow's examples from the same templates as the panel."""

from __future__ import annotations

from functools import cache
import json
from pathlib import Path
import re


@cache
def _templates() -> dict[str, list[str]]:
    path = Path(__file__).parent / "frontend" / "sender-templates.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _shell_quote(value: str) -> str:
    return "'" + value.replace("'", """'"'"'""") + "'"


def sender_examples(url: str, payload: str, *, capture: bool = False) -> dict[str, str]:
    """Build scripts on an executor thread. Substitute each token exactly once."""
    quotes = {
        "curl": (_shell_quote(url), _shell_quote(payload), str(capture)),
        "javascript": (
            json.dumps(url, ensure_ascii=False),
            json.dumps(payload, ensure_ascii=False),
            str(capture).lower(),
        ),
        "powershell": ("'" + url.replace("'", "''") + "'", payload, "$" + str(capture).lower()),
        "php": (
            "'" + url.replace("\\", "\\\\").replace("'", "\\'") + "'",
            payload,
            str(capture).lower(),
        ),
    }
    examples = {}
    for language, lines in _templates().items():
        endpoint, body, expected = quotes[language]
        values = {
            "url": endpoint,
            "payload": body,
            "capture": expected,
            "operation": "capture" if capture else "acceptance",
        }
        examples[f"{language}_example"] = re.sub(
            r"\{\{(\w+)\}\}", lambda match, values=values: values[match[1]], "\n".join(lines)
        )
    return examples
