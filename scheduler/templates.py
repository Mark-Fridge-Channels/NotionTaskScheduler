from __future__ import annotations

import re
from typing import Any

_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def render_template(template: str, context: dict[str, Any]) -> str:
    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        val = context.get(key, "")
        return "" if val is None else str(val)

    return _PLACEHOLDER.sub(repl, template)


def touch_templates(raw: dict | None, total_touches: int) -> dict[int, dict[str, str]]:
    """Build {touch_number: {subject, body}} from config."""
    if not raw:
        defaults = {}
        for n in range(1, total_touches + 1):
            defaults[n] = {
                "subject": "Touch {touch_number}/{total_touches} - {company_name}",
                "body": (
                    "Hello,\n\n"
                    "This is email {touch_number} of {total_touches} to {company_name}.\n\n"
                    "Best,\n{sender_email}"
                ),
            }
        return defaults

    out: dict[int, dict[str, str]] = {}
    for key, val in raw.items():
        touch = int(key) if not isinstance(key, int) else key
        if isinstance(val, str):
            out[touch] = {"subject": val, "body": val}
        else:
            out[touch] = {
                "subject": str(val.get("subject", "")),
                "body": str(val.get("body", "")),
            }
    for n in range(1, total_touches + 1):
        if n not in out:
            out[n] = {
                "subject": "Touch {touch_number}/{total_touches} - {company_name}",
                "body": "Email {touch_number} of {total_touches} for {company_name}.",
            }
    return out
