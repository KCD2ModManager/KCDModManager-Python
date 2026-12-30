"""``kcdmm.json`` parsing and the checks built on it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kcd_mod_manager.domain.author_info import (
    AuthorInfo,
    ModRef,
    check_author_data,
    is_older,
    merge_author_data,
    parse_author_info,
)
from kcd_mod_manager.domain.mod_checks import IssueKind, check_mods, suggest_order
from kcd_mod_manager.domain.models import GameType, Mod


def info(**data: object) -> AuthorInfo:
    parsed = parse_author_info(json.dumps({"schema": 1, **data}))
    assert not parsed.problems
    return parsed


def mod(mod_id: str, enabled: bool = True, version: str = "1.0", **data: object) -> Mod:
    return Mod(
        id=mod_id,
        name=mod_id.upper(),
        version=version,
        is_enabled=enabled,
        manifest_mod_id=mod_id,
        author_info=info(**data) if data else None,
    )


def kinds(mods: list[Mod]) -> list[tuple[IssueKind, str]]:
    return [(i.kind, i.mod.id) for i in check_mods(mods)]


class TestParse:
    def test_full_file(self) -> None:
        parsed = info(
            nexus_id=12,
            requires=[{"id": "core", "name": "Core", "min_version": "1.2", "nexus_id": 5}, "plain_id"],
            load_after=["core"],
            notes={"en": "Hi", "DE": "Hallo"},
            future_field={"x": 1},
        )
        assert parsed.nexus_id == 12
        assert parsed.requires == (ModRef("core", "Core", "1.2", 5), ModRef("plain_id"))
        assert parsed.load_after == (ModRef("core"),)
        assert (parsed.note("de"), parsed.note("fr"), parsed.requires[1].label) == ("Hallo", "Hi", "plain_id")

    @pytest.mark.parametrize(
        "text",
        ["", "{", "[]", "null", "1" * 5000, "[" * 100_000],
        ids=["empty", "cut", "list", "null", "huge_number", "deep"],
    )
    def test_unusable_file_is_reported_not_raised(self, text: str) -> None:
        parsed = parse_author_info(text)
        assert parsed.problems and not parsed.requires

    def test_wrong_values_are_dropped_but_the_rest_is_used(self) -> None:
        parsed = parse_author_info(
            json.dumps(
                {
                    "schema": 1,
                    "nexus_id": True,
                    "requires": [{"name": "no id"}, 5, {"id": "ok", "min_version": "new", "nexus_id": -1}],
                    "incompatible": "not a list",
                    "notes": 3,
                }
            )
        )
        assert parsed.requires == (ModRef("ok"),)
        assert parsed.nexus_id == 0
        assert len(parsed.problems) == 7

    def test_versions(self) -> None:
        assert is_older("1.1", "1.2") and is_older("1.9", "1.10")
        assert not is_older("1.2", "1.2.0") and not is_older("v2", "1.5")
        assert not is_older("N/A", "1.0") and not is_older("", "1.0")


class TestChecks:
    def test_requirements(self) -> None:
        needs: dict[str, Any] = {"requires": [{"id": "core", "min_version": "2.0"}]}
        assert kinds([mod("a", **needs)]) == [(IssueKind.MISSING, "a")]
        assert kinds([mod("core", version="1.9"), mod("a", **needs)]) == [(IssueKind.OUTDATED, "a")]
        assert kinds([mod("core", False, "2.0"), mod("a", **needs)]) == [(IssueKind.DISABLED, "a")]
        assert kinds([mod("core", version="2.0"), mod("a", **needs)]) == []
        assert kinds([mod("a", False, **needs)]) == []
        assert [i.kind for i in check_mods([mod("a", False, **needs)], {"a"})] == [IssueKind.MISSING]

    def test_refs_match_folder_and_ignore_case(self, tmp_path: Path) -> None:
        other = Mod(
            id="Some Id",
            name="O",
            is_enabled=True,
            path=tmp_path / "Core_Folder",
            game=GameType.KCD2,
            manifest_mod_id="Some Id",
        )
        assert kinds([other, mod("a", requires=["CORE_folder"])]) == []

    def test_incompatible_is_reported_once_per_pair(self) -> None:
        a, b = mod("a", incompatible=["b"]), mod("b", incompatible=["a"])
        issues = check_mods([a, b])
        assert [i.kind for i in issues] == [IssueKind.INCOMPATIBLE]
        assert set(issues[0].mod_ids) == {"a", "b"}
        b.is_enabled = False
        assert check_mods([a, b]) == []

    def test_order_rules_and_fix(self) -> None:
        mods = [mod("a", load_after=["c"]), mod("b"), mod("c"), mod("d", load_before=["b"])]
        assert kinds(mods) == [(IssueKind.ORDER, "a"), (IssueKind.ORDER, "b")]
        fixed = suggest_order(mods)
        assert [m.id for m in fixed] == ["c", "a", "d", "b"]
        assert kinds(fixed) == []
        assert suggest_order(fixed) == fixed

    def test_same_rule_from_both_sides_counts_once(self) -> None:
        assert len(check_mods([mod("a", load_after=["b"]), mod("b", load_before=["a"])])) == 1

    def test_circular_rules_are_reported_and_never_lose_mods(self) -> None:
        mods = [
            mod("a", load_after=["b"]),
            mod("b", load_after=["a"]),
            mod("c", load_after=["d"]),
            mod("d"),
            mod("self", requires=["self"], load_after=["self"]),
        ]
        assert sorted(k for k, _ in kinds(mods)) == [IssueKind.CYCLE, IssueKind.CYCLE, IssueKind.ORDER]
        assert [m.id for m in suggest_order(mods)] == ["a", "b", "d", "c", "self"]

    def test_disabled_mods_do_not_affect_the_order(self) -> None:
        mods = [mod("a", load_after=["b"]), mod("b", False)]
        assert kinds(mods) == [] and suggest_order(mods) == mods


class TestEditing:
    def test_merge_keeps_unknown_fields_and_drops_empty_ones(self) -> None:
        raw = {
            "schema": 2,
            "future": [1],
            "requires": [{"id": "Core", "colour": "red", "name": "old"}, {"id": "gone"}],
            "load_after": ["x"],
        }
        data = merge_author_data(
            raw,
            nexus_id=0,
            refs={
                "requires": [{"id": "core", "name": "Core", "min_version": "", "nexus_id": 0, "reason": ""}],
                "recommends": [{"id": "plain", "name": "", "min_version": "", "nexus_id": "", "reason": ""}],
                "load_after": [],
            },
            notes={"en": " Hi ", "de": " "},
        )
        assert data == {
            "schema": 2,
            "future": [1],
            "requires": [{"id": "core", "name": "Core", "colour": "red"}],
            "recommends": ["plain"],
            "notes": {"en": "Hi"},
        }
        assert check_author_data(data) == []

    def test_check_reports_what_would_be_ignored(self) -> None:
        data = {
            "schema": 1,
            "requires": ["a", "A", {"id": "b", "nexus_id": "12x"}, {"id": ""}],
            "notes": {"en": "x" * 1001},
        }
        assert len(check_author_data(data)) == 4
        assert any("KB" in p for p in check_author_data({"schema": 1, "extra": "x" * 70_000}))
