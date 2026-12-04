# SPDX-License-Identifier: AGPL-3.0-or-later
"""Typed access to the generated role registry (registry/roles.json)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "registry" / "roles.json"


@dataclass(frozen=True)
class Role:
    id: str
    provider: str
    family: str
    effort: str
    scope: str


def load_roles(path: Path | None = None) -> list[Role]:
    doc = json.loads((path or DEFAULT_PATH).read_text(encoding="utf-8"))
    return [Role(**r) for r in doc["roles"]]
