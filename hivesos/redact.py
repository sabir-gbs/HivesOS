# SPDX-License-Identifier: AGPL-3.0-or-later
"""Find and remove secrets in text bound for a prompt, an event or a log: HIVESOS.md section 4 and RT-17.

Findings name where a secret came from (`env:NAME`, `private-key-block`) and never carry its value.

What counts as a secret here, and only this:
- The value of an environment variable whose name has a credential word (KEY, TOKEN, SECRET, PASSWORD, PASSWD, CREDENTIAL,
  CREDENTIALS) as one of its underscore-separated parts, when the value has at least 8 characters. Shorter values match
  ordinary words, so they would block and mangle harmless text.
- A PEM private key block. The boundary grammar is RFC 7468 section 3 (`-----BEGIN <label>-----`); the RFC's private key
  labels are `PRIVATE KEY` and `ENCRYPTED PRIVATE KEY` (read at https://www.rfc-editor.org/rfc/rfc7468.txt on 2026-12-04,
  SHA-256 0b2c3c2087cc0b099789c90e61c0208e87b25793f0ce40090979e8c734b3d989). Any label that ends in `PRIVATE KEY` is treated as one, which is broader than the RFC on purpose.

Known limit (shortcut): other token shapes are not recognised, because no document read for this project defines them.
Upgrade path: add a shape only together with its documented format and a record of where it was read.
"""
from __future__ import annotations

import re
from typing import Mapping

CREDENTIAL_WORDS = frozenset({"KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "CREDENTIALS"})
MIN_VALUE_LENGTH = 8
KEY_BLOCK = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.DOTALL)


def _credentials(env: Mapping[str, str]) -> list[tuple[str, str]]:
    """(name, value) for each variable that looks like a credential and has a usable value, in name order."""
    return sorted((n, v) for n, v in env.items()
                  if isinstance(v, str) and len(v) >= MIN_VALUE_LENGTH and CREDENTIAL_WORDS & set(n.upper().split("_")))


def find_secrets(text: str, env: Mapping[str, str]) -> list[str]:
    """Descriptors of the secrets present in text. The values themselves are never returned."""
    found = [f"env:{n}" for n, v in _credentials(env) if v in text]
    if KEY_BLOCK.search(text):
        found.append("private-key-block")
    return found


def redact(text: str, env: Mapping[str, str]) -> str:
    """text with every secret replaced by `[REDACTED:<descriptor>]`. The longest value goes first, so a value that contains another is removed whole."""
    out = KEY_BLOCK.sub("[REDACTED:private-key-block]", text)
    for name, value in sorted(_credentials(env), key=lambda nv: -len(nv[1])):
        out = out.replace(value, f"[REDACTED:env:{name}]")
    return out
