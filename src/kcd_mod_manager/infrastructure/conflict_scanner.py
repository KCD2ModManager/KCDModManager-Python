"""Detects files provided by more than one mod. ``.pak`` files are zip archives."""

from __future__ import annotations

import json
import logging
import threading
import zipfile
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from kcd_mod_manager.domain.models import ConflictGroup
from kcd_mod_manager.infrastructure.fs import files_with_suffix

log = logging.getLogger(__name__)

CACHE_VERSION = 1
MAX_DISK_CACHE_ENTRIES = 4000
DEFAULT_WORKERS = 4


class ScanCancelled(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ScanTarget:
    mod_id: str
    path: Path


ProgressCallback = Callable[[int], None]


class ConflictScanner:
    def __init__(self, cache_path: Path | None = None, *, workers: int = DEFAULT_WORKERS) -> None:
        self._cache: dict[tuple[str, int, int], frozenset[str]] = {}
        self._lock = threading.Lock()
        self._cache_path = cache_path
        self._workers = max(1, workers)
        self._dirty = False
        if cache_path is not None:
            self._load_disk_cache()

    def _cache_key(self, pak: Path) -> tuple[str, int, int] | None:
        try:
            stat = pak.stat()
        except OSError:
            return None
        return (str(pak), stat.st_mtime_ns, stat.st_size)

    def _pak_entries(self, pak: Path) -> frozenset[str]:
        key = self._cache_key(pak)
        if key is None:
            return frozenset()
        with self._lock:
            cached = self._cache.get(key)
        if cached is not None:
            return cached
        try:
            with zipfile.ZipFile(pak) as zf:
                entries = frozenset(
                    name.replace("\\", "/") for name in zf.namelist() if not name.endswith(("/", "\\"))
                )
        except (zipfile.BadZipFile, OSError) as exc:
            log.warning("Cannot read pak %s: %s", pak, exc)
            entries = frozenset()
        with self._lock:
            self._cache[key] = entries
            self._dirty = True
        return entries

    def _scan_target(self, target: ScanTarget) -> tuple[str, dict[str, str]]:
        """Return ``(mod_id, {casefold_path: display_path})`` for files in the mod."""
        found: dict[str, str] = {}
        if not target.path.is_dir():
            return target.mod_id, found
        for pak in files_with_suffix(target.path, ".pak"):
            for entry in self._pak_entries(pak):
                key = entry.casefold()
                found.setdefault(key, entry)
        return target.mod_id, found

    def scan(
        self,
        targets: Sequence[ScanTarget],
        progress: ProgressCallback | None = None,
        cancelled: threading.Event | None = None,
    ) -> list[ConflictGroup]:
        owners: dict[str, list[str]] = {}
        display: dict[str, str] = {}
        total = max(len(targets), 1)
        done = 0
        # Collect per-mod first, then merge in target order so winners follow load order
        # even when workers finish out of sequence.
        by_mod: dict[str, dict[str, str]] = {}

        def tick() -> None:
            nonlocal done
            done += 1
            if progress is not None:
                progress(int(done * 100 / total))

        if len(targets) <= 1 or self._workers == 1:
            for target in targets:
                if cancelled is not None and cancelled.is_set():
                    raise ScanCancelled
                mod_id, files = self._scan_target(target)
                by_mod[mod_id] = files
                tick()
        else:
            with ThreadPoolExecutor(max_workers=min(self._workers, len(targets))) as pool:
                futures = {pool.submit(self._scan_target, target): target for target in targets}
                for future in as_completed(futures):
                    if cancelled is not None and cancelled.is_set():
                        for pending in futures:
                            pending.cancel()
                        raise ScanCancelled
                    try:
                        mod_id, files = future.result()
                    except Exception:
                        log.exception("Conflict scan failed for %s", futures[future].mod_id)
                        tick()
                        continue
                    by_mod[mod_id] = files
                    tick()

        for target in targets:
            files = by_mod.get(target.mod_id)
            if not files:
                continue
            for key, name in files.items():
                display.setdefault(key, name)
                owners.setdefault(key, []).append(target.mod_id)

        if self._dirty:
            self._save_disk_cache()
        groups = [ConflictGroup(display[key], tuple(mods)) for key, mods in owners.items() if len(mods) > 1]
        return sorted(groups, key=lambda g: g.file_path.casefold())

    def _load_disk_cache(self) -> None:
        path = self._cache_path
        if path is None or not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            log.warning("Could not read pak cache %s: %s", path, exc)
            return
        if not isinstance(raw, dict) or raw.get("version") != CACHE_VERSION:
            return
        entries = raw.get("entries")
        if not isinstance(entries, dict):
            return
        loaded: dict[tuple[str, int, int], frozenset[str]] = {}
        for key, value in entries.items():
            parts = str(key).rsplit("|", 2)
            if len(parts) != 3 or not isinstance(value, list):
                continue
            pak_path, mtime_s, size_s = parts
            try:
                loaded[(pak_path, int(mtime_s), int(size_s))] = frozenset(str(v) for v in value)
            except (TypeError, ValueError):
                continue
        with self._lock:
            self._cache.update(loaded)
        log.debug("Loaded %s pak cache entries from %s", len(loaded), path)

    def _save_disk_cache(self) -> None:
        path = self._cache_path
        if path is None:
            return
        with self._lock:
            items = list(self._cache.items())
            self._dirty = False
        if len(items) > MAX_DISK_CACHE_ENTRIES:
            # Prefer keeping recently written entries (dict insertion order).
            items = items[-MAX_DISK_CACHE_ENTRIES:]
        payload = {
            "version": CACHE_VERSION,
            "entries": {
                f"{pak}|{mtime}|{size}": sorted(entries) for (pak, mtime, size), entries in items
            },
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            log.warning("Could not write pak cache %s: %s", path, exc)
