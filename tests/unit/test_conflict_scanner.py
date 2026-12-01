from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from kcd_mod_manager.infrastructure import conflict_scanner as cs
from kcd_mod_manager.infrastructure.conflict_scanner import ConflictScanner, ScanTarget


def _pak(path: Path, entries: dict[str, bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def test_parallel_scan_preserves_load_order(tmp_path: Path) -> None:
    a = tmp_path / "a"
    b = tmp_path / "b"
    _pak(a / "data.pak", {"Libs/Shared.xml": b"1", "only_a.xml": b"a"})
    _pak(b / "data.pak", {"Libs/Shared.xml": b"2", "only_b.xml": b"b"})
    targets = [ScanTarget("a", a), ScanTarget("b", b)]

    sequential = ConflictScanner(workers=1).scan(targets)
    parallel = ConflictScanner(workers=4).scan(targets)
    expected = [("Libs/Shared.xml", ("a", "b"))]
    assert [(g.file_path, g.mod_ids) for g in sequential] == expected
    assert [(g.file_path, g.mod_ids) for g in parallel] == expected


def test_disk_cache_avoids_reopening_zip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "pak_entries.json"
    mod = tmp_path / "mod"
    _pak(mod / "data.pak", {"Libs/Shared.xml": b"1"})
    other = tmp_path / "other"
    _pak(other / "data.pak", {"Libs/Shared.xml": b"2"})

    ConflictScanner(cache).scan([ScanTarget("mod", mod), ScanTarget("other", other)])
    assert cache.is_file()

    warmed = ConflictScanner(cache)
    assert warmed._cache

    def boom(*_a: object, **_k: object) -> None:
        raise AssertionError("ZipFile must not open on cache hit")

    monkeypatch.setattr(cs.zipfile, "ZipFile", boom)
    groups = warmed.scan([ScanTarget("mod", mod), ScanTarget("other", other)])
    assert [(g.file_path, sorted(g.mod_ids)) for g in groups] == [("Libs/Shared.xml", ["mod", "other"])]
