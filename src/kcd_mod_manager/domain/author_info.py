"""``kcdmm.json``: optional hints from the mod author, stored next to ``mod.manifest``.

The game ignores the file. Everything in it is untrusted advice: unknown fields are skipped, wrong
values are dropped and reported in ``problems``, and nothing in here may run code or open links.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

AUTHOR_FILE_NAME = "kcdmm.json"
SCHEMA_VERSION = 1
MAX_FILE_BYTES = 64 * 1024
_MAX_ENTRIES = 100
_MAX_TEXT = 200
MAX_NOTE = 1000
MAX_NEXUS_ID = 2**31 - 1


_REF_FIELDS = frozenset({"id", "name", "min_version", "nexus_id", "reason"})
_KNOWN_FIELDS = frozenset(
    {
        "schema",
        "nexus_id",
        "requires",
        "recommends",
        "incompatible",
        "load_after",
        "load_before",
        "notes",
    }
)


@dataclass(frozen=True, slots=True)
class ModRef:
    """Another mod, identified by its manifest ``modid`` (or folder name if it has none)."""

    id: str
    name: str = ""
    min_version: str = ""
    nexus_id: int = 0
    reason: str = ""

    @property
    def label(self) -> str:
        return self.name or self.id


@dataclass(frozen=True, slots=True)
class AuthorInfo:
    nexus_id: int = 0
    requires: tuple[ModRef, ...] = ()
    recommends: tuple[ModRef, ...] = ()
    incompatible: tuple[ModRef, ...] = ()
    load_after: tuple[ModRef, ...] = ()
    load_before: tuple[ModRef, ...] = ()
    notes: dict[str, str] = field(default_factory=dict)
    """Language code -> text."""
    problems: tuple[str, ...] = ()
    """What was ignored and why (English, for the mod author)."""

    def note(self, language: str) -> str:
        return self.notes.get(language) or self.notes.get("en") or next(iter(self.notes.values()), "")


def _text(value: Any, limit: int = _MAX_TEXT) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _nexus_id(data: dict[str, Any], where: str, problems: list[str]) -> int:
    value = data.get("nexus_id")
    if value is None:
        return 0
    if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_NEXUS_ID:
        return value
    problems.append(f"{where}nexus_id must be a positive number")
    return 0


def _refs(data: dict[str, Any], key: str, problems: list[str]) -> tuple[ModRef, ...]:
    raw = data.get(key)
    if raw is None:
        return ()
    if not isinstance(raw, list):
        problems.append(f"{key} must be a list")
        return ()
    if len(raw) > _MAX_ENTRIES:
        problems.append(f"{key} has more than {_MAX_ENTRIES} entries")
    refs: dict[str, ModRef] = {}
    for index, item in enumerate(raw[:_MAX_ENTRIES]):
        entry = {"id": item} if isinstance(item, str) else item
        mod_id = _text(entry.get("id")) if isinstance(entry, dict) else ""
        if not mod_id:
            problems.append(f"{key}[{index}] needs an id")
            continue
        where = f"{key}[{index}]."
        if mod_id.casefold() in refs:
            problems.append(f"{key} lists {mod_id} twice")
        min_version = _text(entry.get("min_version"))
        if min_version and version_key(min_version) is None:
            problems.append(f"{where}min_version must look like 1.2.3")
            min_version = ""
        refs.setdefault(
            mod_id.casefold(),
            ModRef(
                id=mod_id,
                name=_text(entry.get("name")),
                min_version=min_version,
                nexus_id=_nexus_id(entry, where, problems),
                reason=_text(entry.get("reason")),
            ),
        )
    return tuple(refs.values())


def _notes(data: dict[str, Any], problems: list[str]) -> dict[str, str]:
    raw = data.get("notes")
    if raw is None:
        return {}
    if isinstance(raw, str):
        raw = {"en": raw}
    if not isinstance(raw, dict):
        problems.append("notes must be a text or an object of language: text")
        return {}
    notes = {str(lang).strip().lower(): _text(text, MAX_NOTE) for lang, text in raw.items()}
    return {lang: text for lang, text in notes.items() if text}


def parse_author_info(text: str) -> AuthorInfo:
    """Never raises: an unusable file yields an empty ``AuthorInfo`` with ``problems``."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as exc:
        return AuthorInfo(problems=(f"not valid JSON: {exc}",))
    return _from_data(data)


def _from_data(data: Any) -> AuthorInfo:
    if not isinstance(data, dict):
        return AuthorInfo(problems=("the file must contain a JSON object",))
    problems: list[str] = []
    schema = data.get("schema")
    if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1:
        problems.append(f'"schema": {SCHEMA_VERSION} is missing')
    return AuthorInfo(
        nexus_id=_nexus_id(data, "", problems),
        requires=_refs(data, "requires", problems),
        recommends=_refs(data, "recommends", problems),
        incompatible=_refs(data, "incompatible", problems),
        load_after=_refs(data, "load_after", problems),
        load_before=_refs(data, "load_before", problems),
        notes=_notes(data, problems),
        problems=tuple(problems),
    )


def check_author_data(data: dict[str, Any]) -> list[str]:
    """Problems that would keep parts of ``data`` from being used; for the editor before saving."""
    problems = list(_from_data(data).problems)
    notes = data.get("notes")
    if isinstance(notes, dict):
        problems += [
            f"notes.{lang} is longer than {MAX_NOTE} characters"
            for lang, text in notes.items()
            if isinstance(text, str) and len(text.strip()) > MAX_NOTE
        ]
    if len(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")) > MAX_FILE_BYTES:
        problems.append(f"larger than {MAX_FILE_BYTES // 1024} KB")
    return problems


def merge_author_data(
    raw: Mapping[str, Any],
    *,
    nexus_id: int,
    refs: Mapping[str, Sequence[dict[str, Any]]],
    notes: Mapping[str, str],
) -> dict[str, Any]:
    """New file content from edited values. Fields this version does not know stay as they are."""
    schema = raw.get("schema")
    known = isinstance(schema, int) and not isinstance(schema, bool) and schema >= 1
    data: dict[str, Any] = {"schema": schema if known else SCHEMA_VERSION}
    if nexus_id:
        data["nexus_id"] = nexus_id
    for key, entries in refs.items():
        old = raw.get(key)
        extras = {
            _text(item.get("id")).casefold(): {k: v for k, v in item.items() if k not in _REF_FIELDS}
            for item in (old if isinstance(old, list) else ())
            if isinstance(item, dict)
        }
        items: list[Any] = []
        for entry in entries:
            item = {k: v for k, v in entry.items() if k == "id" or v not in ("", 0)}
            item.update(extras.get(str(entry.get("id", "")).casefold(), {}))
            items.append(item["id"] if set(item) == {"id"} and item["id"] else item)
        if items:
            data[key] = items
    texts = {lang: text.strip() for lang, text in notes.items() if text.strip()}
    if texts:
        data["notes"] = texts
    data.update({k: v for k, v in raw.items() if k not in _KNOWN_FIELDS})
    return data


def version_key(text: str) -> tuple[int, ...] | None:
    """``1.2.0`` -> ``(1, 2)``: trailing zeros do not matter. None if it is not a dotted number."""
    parts = text.strip().lstrip("vV").split(".")
    if not all(p.isascii() and p.isdigit() and len(p) <= 10 for p in parts):
        return None
    numbers = [int(p) for p in parts]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers)


def is_older(installed: str, required: str) -> bool:
    """True only if both versions are comparable; unusual version texts never cause a warning."""
    have, need = version_key(installed), version_key(required)
    return have is not None and need is not None and have < need
