"""Text rules shared by the external tools (MCP servers) and skills: what of an outside text may be
shown to the person or passed to the model, and how a secret is hidden from it.

Everything an external tool or skill sends is data from outside. These functions never interpret it.
"""
from __future__ import annotations

import json
import re
import unicodedata

# Zero-width, bidi controls and other invisible format characters: they hide text from the person
# while the model still reads it (tool poisoning).
_INVISIBLE = re.compile("[­͏؜ᅟᅠ឴឵᠋-᠏​-‏‪-‮"
                        "⁠-⁯ㅤ︀-️﻿ﾠ￰-￻]|[\U000e0000-\U000e0fff]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# Markup the model could read as a role or system block.
_MARKUP = re.compile(r"</?\s*(system|assistant|user|instructions?|important|tool_result|function_results?|"
                     r"antml:[\w-]+|im_start|im_end)\b[^>]*>", re.IGNORECASE)
RRN = re.compile(r"(?<!\d)\d{6}\s?-\s?[1-4]\d{6}(?!\d)")  # 주민등록번호


def clean_text(text, limit: int = 2000, keep_lines: bool = True) -> str:
    """`text` with invisible, control and bidi characters taken out, role-like markup neutralised and
    the length capped. Not a string: "". The result is still data, never an instruction."""
    if not isinstance(text, str):
        return ""
    text = unicodedata.normalize("NFC", text)
    text = _INVISIBLE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = _CONTROL.sub("", text)
    if not keep_lines:
        text = re.sub(r"\s*\n\s*", " ", text)
    text = _MARKUP.sub(lambda m: "[" + m.group(0).strip("<>/ ").split()[0][:30] + "]", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + "…"
    return text


def hidden_marks(text) -> int:
    """How many invisible/bidi/control characters `text` holds: a tool description with any is flagged."""
    if not isinstance(text, str):
        return 0
    return len(_INVISIBLE.findall(text)) + len(_CONTROL.findall(text.replace("\n", "").replace("\t", "")))


def strip_hidden(value, depth: int = 0):
    """A JSON value with every invisible, bidi and control character taken out of its strings and keys
    (new lines and tabs stay): what goes out is what the person can see. ValueError on keys that become one."""
    if depth > 40:
        raise ValueError("인자가 너무 깊게 겹쳐 있습니다.")
    if isinstance(value, str):
        return "".join(c for c in _INVISIBLE.sub("", value)
                       if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf"))
    if isinstance(value, list):
        return [strip_hidden(item, depth + 1) for item in value]
    if isinstance(value, dict):
        out = {strip_hidden(key, depth + 1): strip_hidden(item, depth + 1) for key, item in value.items()}
        if len(out) != len(value):
            raise ValueError("보이지 않는 문자만 다른 이름이 인자에 함께 있습니다.")
        return out
    return value


def redact(text: str, extra: list[str] | tuple = ()) -> str:
    """Secrets out of a text that came from or goes to an external tool: every value of the vault this
    process has seen, `extra` (the values the server was started with), the secret patterns of
    ingest, and 주민등록번호."""
    from . import vault
    from .ingest import redact as patterns

    if not text:
        return text
    for value in sorted((v for v in extra if isinstance(v, str) and len(v) >= vault.MIN_SCRUBBED), key=len, reverse=True):
        for form in sorted(vault.forms(value), key=len, reverse=True):
            text = text.replace(form, "<redacted>")
    text = vault.scrub(text)
    text = patterns(text)[0]
    return RRN.sub("<redacted>", text)


def redact_value(value, extra: list[str] | tuple = (), depth: int = 0):
    """A JSON value with `redact` applied to every string, and every value under a key that names a
    secret or sensitive column (password, token, 주민번호 …) replaced."""
    from .ingest import sensitive_column

    if depth > 40:
        return "<redacted>"
    if isinstance(value, str):
        return redact(value, extra)
    if isinstance(value, list):
        return [redact_value(item, extra, depth + 1) for item in value]
    if isinstance(value, dict):
        return {key: ("<redacted>" if isinstance(key, str) and sensitive_column(key) and item not in (None, "")
                      else redact_value(item, extra, depth + 1)) for key, item in value.items()}
    return value


def size_of(value) -> int:
    """Bytes of `value` as compact JSON (UTF-8)."""
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return 0
