"""Checks the installed mods against the authors' hints (``author_info``) and suggests an order."""

from __future__ import annotations

import heapq
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from kcd_mod_manager.domain.author_info import AuthorInfo, ModRef, is_older
from kcd_mod_manager.domain.mod_order import order_key
from kcd_mod_manager.domain.models import Mod


class IssueKind(StrEnum):
    MISSING = "missing"
    DISABLED = "disabled"
    OUTDATED = "outdated"
    INCOMPATIBLE = "incompatible"
    ORDER = "order"
    CYCLE = "cycle"


@dataclass(frozen=True, slots=True)
class ModIssue:
    kind: IssueKind
    mod: Mod
    """The mod that has the problem. For ``ORDER``: the one that must load later."""
    ref: ModRef
    other: Mod | None = None
    """The installed counterpart, if there is one. For ``ORDER``: the one that must load earlier."""

    @property
    def key(self) -> str:
        """Stable identity, used to remember hidden issues."""
        other = self.other.id if self.other is not None else self.ref.id
        return f"{self.kind}:{self.mod.id}:{other}".casefold()

    @property
    def mod_ids(self) -> tuple[str, ...]:
        """Mods whose rows should be marked."""
        if self.kind is IssueKind.INCOMPATIBLE and self.other is not None:
            return self.mod.id, self.other.id
        return (self.mod.id,)


class ModIndex:
    """Finds mods by modid, the name the game uses, or folder name (case-insensitive)."""

    def __init__(self, mods: Iterable[Mod]) -> None:
        items = list(mods)
        self._by_key: dict[str, Mod] = {}
        for names in (
            lambda m: m.manifest_mod_id.strip(),
            lambda m: m.id,
            order_key,
            lambda m: m.path.name if m.path is not None else "",
        ):
            for mod in items:
                name = names(mod)
                if name:
                    self._by_key.setdefault(name.casefold(), mod)

    def find(self, ref: ModRef) -> Mod | None:
        return self._by_key.get(ref.id.casefold())


@dataclass(frozen=True, slots=True)
class _Rule:
    first: int
    """Position (in the checked list) of the mod that must load earlier."""
    second: int
    ref: ModRef


def _order_rules(mods: Sequence[Mod], active: Sequence[bool], index: ModIndex) -> list[_Rule]:
    position = {id(m): i for i, m in enumerate(mods)}
    rules: dict[tuple[int, int], _Rule] = {}
    for i, mod in enumerate(mods):
        info = mod.author_info
        if info is None or not active[i]:
            continue
        for refs, after in ((info.load_after, True), (info.load_before, False)):
            for ref in refs:
                other = index.find(ref)
                if other is None or other is mod or not active[position[id(other)]]:
                    continue
                j = position[id(other)]
                first, second = (j, i) if after else (i, j)
                rules.setdefault((first, second), _Rule(first, second, ref))
    return list(rules.values())


def _split_cycles(rules: Sequence[_Rule]) -> tuple[list[_Rule], list[_Rule]]:
    """``(usable, circular)``: a rule is circular if its target leads back to its start."""
    following: dict[int, list[int]] = {}
    for rule in rules:
        following.setdefault(rule.first, []).append(rule.second)
    reachable: dict[int, set[int]] = {}

    def reach(start: int) -> set[int]:
        if start not in reachable:
            seen: set[int] = set()
            stack = [start]
            while stack:
                for node in following.get(stack.pop(), ()):
                    if node not in seen:
                        seen.add(node)
                        stack.append(node)
            reachable[start] = seen
        return reachable[start]

    usable: list[_Rule] = []
    circular: list[_Rule] = []
    for rule in rules:
        (circular if rule.first in reach(rule.second) else usable).append(rule)
    return usable, circular


def check_mods(mods: Sequence[Mod], assume_enabled: Collection[str] = ()) -> list[ModIssue]:
    """Issues of all enabled mods. ``mods`` is in load order (later mods win)."""
    if not any(m.author_info for m in mods):
        return []
    index = ModIndex(mods)
    active = [m.is_enabled or m.id in assume_enabled for m in mods]
    enabled_ids = {id(m) for m, on in zip(mods, active, strict=True) if on}
    issues: list[ModIssue] = []
    clashes: set[frozenset[int]] = set()
    for mod in mods:
        info: AuthorInfo | None = mod.author_info
        if info is None or id(mod) not in enabled_ids:
            continue
        for ref in info.requires:
            other = index.find(ref)
            if other is mod:
                continue
            if other is None:
                issues.append(ModIssue(IssueKind.MISSING, mod, ref))
            elif ref.min_version and is_older(other.version, ref.min_version):
                issues.append(ModIssue(IssueKind.OUTDATED, mod, ref, other))
            elif id(other) not in enabled_ids:
                issues.append(ModIssue(IssueKind.DISABLED, mod, ref, other))
        for ref in info.incompatible:
            other = index.find(ref)
            if other is None or other is mod or id(other) not in enabled_ids:
                continue
            pair = frozenset((id(mod), id(other)))
            if pair not in clashes:
                clashes.add(pair)
                issues.append(ModIssue(IssueKind.INCOMPATIBLE, mod, ref, other))
    usable, circular = _split_cycles(_order_rules(mods, active, index))
    issues += [
        ModIssue(IssueKind.ORDER, mods[r.second], r.ref, mods[r.first]) for r in usable if r.first > r.second
    ]
    issues += [ModIssue(IssueKind.CYCLE, mods[r.second], r.ref, mods[r.first]) for r in circular]
    return issues


def suggest_order(mods: Sequence[Mod]) -> list[Mod]:
    """Order that follows all non-circular rules and otherwise keeps the current sequence."""
    rules, _ = _split_cycles(_order_rules(mods, [m.is_enabled for m in mods], ModIndex(mods)))
    waiting = [0] * len(mods)
    following: dict[int, list[int]] = {}
    for rule in rules:
        waiting[rule.second] += 1
        following.setdefault(rule.first, []).append(rule.second)
    ready = [i for i, count in enumerate(waiting) if count == 0]
    ordered: list[Mod] = []
    while ready:
        position = heapq.heappop(ready)
        ordered.append(mods[position])
        for node in following.get(position, ()):
            waiting[node] -= 1
            if waiting[node] == 0:
                heapq.heappush(ready, node)
    return ordered
