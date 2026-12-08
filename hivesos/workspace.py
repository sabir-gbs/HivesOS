# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workspace and integration: HIVESOS.md section 5.1, runtime eval RT-06. Plain files and hashes, no git, no provider, the same on every platform.

- `snapshot` freezes a tree as a hash per file. The base of a task is a snapshot, so every worker and every auditor sees the same bytes.
- `materialize` gives a worker its own copy of exactly that base, and refuses when the source has moved on.
- `diff` turns a finished worker copy into a `Patch`: what it changed, added and removed, each change tied to the hash it was made on. A change
  outside the work package's write scope refuses the whole patch.
- `write_scope`, `write_scopes` and `claim_writes` turn the declared files into resource scopes with a limit of one, so the broker's store queues
  a second writer of the same file until the first ends. Disjoint files never wait for each other.
- `integrate` merges patches in dependency order. It stops, and writes nothing, on a file the user changed since the base (dirty), a file the
  caller protects, a patch made on another base, two patches on one file that are not stacked, or a file that would have to be a folder. It builds
  the merged candidate in a scratch directory, runs the caller's regression checks there, refuses a check that edited the candidate, looks at the
  target again, and only then writes: each file through a temporary name and one rename, with a rollback on any failure.

Known limits (shortcuts), each with its upgrade path:
- A link, a special file or an unreadable entry anywhere in the tree (outside the skipped top-level names) refuses the snapshot, never followed.
  Upgrade: record links as their own entries and carry them in a patch.
- A patch carries bytes, not file modes. A replaced file keeps its own mode and a new file gets the platform default, so a worker's chmod is lost.
  Upgrade: carry the mode in `Change`.
- The candidate is a full copy of the target, and a patch is held in memory. Upgrade: a git worktree and a patch file, in the real adapters.
- Nothing locks the target between the second look and the write. The write scopes keep agents apart, not a person typing in the same tree.
  The window is one rescan wide, and a conflict found there is reported as a conflict.
- The caller's `protected` list is how a clean-versus-dirty answer from a version control system gets in. This module cannot tell a user's uncommitted
  edit from a committed one before the base was taken, so it treats any change since the base as dirty.
- File names compare case-insensitively when two paths could be the same file on another platform, so a case-only difference is refused as an overlap
  even on a case-sensitive disk. It refuses more, never less.
- A file read-only on Windows fails the rename and is rolled back as `apply-failed`.
- A folder emptied by a patch is left in place, so a later patch that makes a file of that name fails the write and is rolled back as `apply-failed`.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Callable, Collection, Iterable, Mapping, Sequence

from hivesos import isolation
from hivesos.isolation import IsolationError
from hivesos.proctree import WINDOWS
from hivesos.store import Store

SKIP = (".git",)  # top-level names a snapshot leaves out and a patch may not name
SHA256 = re.compile(r"^[0-9a-f]{64}$")


class WorkspaceError(Exception):
    """A refusal. `reason` is a fixed word. `items` are relative paths, or check names the caller supplied, and never a value read from a file."""

    def __init__(self, reason: str, items: Iterable[str] = ()) -> None:
        self.reason, self.items = reason, tuple(items)
        super().__init__(f"{reason}: {', '.join(self.items)}" if self.items else reason)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _name(name: object, skip: Collection[str]) -> str:
    try:
        isolation._check_name(name)
    except IsolationError as err:
        raise WorkspaceError("bad-name", [err.detail] if err.detail else []) from None
    assert isinstance(name, str)
    if name.split("/")[0] in skip:
        raise WorkspaceError("bad-name", [name])
    return name


def _directory(path: str | os.PathLike[str]) -> Path:
    try:
        return isolation._need_directory(path)
    except IsolationError:
        raise WorkspaceError("not-a-directory") from None


def _file(root: Path, name: str) -> Path:
    return root.joinpath(*name.split("/"))


def _copy(src: Path, dst: Path) -> None:
    shutil.copyfile(src, dst)
    if not WINDOWS:  # a read-only flag copied on Windows would stop the scratch copy from being deleted
        shutil.copymode(src, dst)


# ---- snapshots ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Snapshot:
    files: Mapping[str, str]  # relative name (forward slashes) -> SHA-256 of the bytes
    skip: tuple[str, ...] = SKIP

    def __post_init__(self) -> None:
        for name, digest in self.files.items():
            if not (isinstance(name, str) and name and "\0" not in name and isinstance(digest, str) and SHA256.fullmatch(digest)):
                raise ValueError("a snapshot maps names without a NUL to lowercase SHA-256 hex digests")
        object.__setattr__(self, "files", MappingProxyType(dict(self.files)))
        object.__setattr__(self, "skip", tuple(self.skip))

    @property
    def digest(self) -> str:
        """One hash for the whole tree. Each record is a name with no NUL, a NUL and a fixed-length hash, so two different trees never frame to the same bytes."""
        h = hashlib.sha256()
        for name in sorted(self.files):
            h.update(name.encode("utf-8") + b"\0" + self.files[name].encode("ascii"))
        return h.hexdigest()


def snapshot(root: str | os.PathLike[str], *, skip: Sequence[str] = SKIP) -> Snapshot:
    base = _directory(root)
    files: dict[str, str] = {}
    unsafe: list[str] = []
    for name, kind, real in isolation._walk(base, skip=skip):
        if kind != "file":
            unsafe.append(name or ".")
            continue
        try:
            with open(real, "rb") as handle:
                files[name] = hashlib.file_digest(handle, "sha256").hexdigest()
        except OSError:
            unsafe.append(name)
    if unsafe:
        raise WorkspaceError("unsafe-entry", sorted(unsafe))
    return Snapshot(files, tuple(skip))


def _fresh(path: Path, outside: Path, busy: str, inside: str) -> bool:
    """Make `path` an empty directory that is not inside `outside`. True when it already existed, so it is emptied and kept rather than removed."""
    if path.is_symlink() or (path.exists() and (not path.is_dir() or any(path.iterdir()))):
        raise WorkspaceError(busy)
    if isolation.contains(os.path.realpath(outside), os.path.realpath(path)):
        raise WorkspaceError(inside)
    existed = path.exists()
    path.mkdir(parents=True, exist_ok=True)
    return existed


def _discard(path: Path, existed: bool) -> None:
    if not existed:
        shutil.rmtree(path, ignore_errors=True)
        return
    for child in path.iterdir():
        shutil.rmtree(child, ignore_errors=True) if child.is_dir() and not child.is_symlink() else child.unlink(missing_ok=True)


def materialize(base: Snapshot, source: str | os.PathLike[str], dest: str | os.PathLike[str]) -> None:
    """Copy the source into a new or empty `dest` for a worker, after proving the source still equals the audited base."""
    src = _directory(source)
    now = snapshot(src, skip=base.skip)
    moved = sorted(n for n in now.files.keys() | base.files.keys() if now.files.get(n) != base.files.get(n))
    if moved:
        raise WorkspaceError("source-changed", moved)
    target = Path(dest)
    existed = _fresh(target, src, "dest-not-empty", "dest-in-source")
    try:
        for name in sorted(base.files):
            path = _file(target, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            _copy(_file(src, name), path)
        if snapshot(target, skip=()).digest != base.digest:
            raise WorkspaceError("copy-mismatch")  # the source moved while it was copied
    except BaseException:
        _discard(target, existed)
        raise


# ---- patches ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    base: str | None  # SHA-256 of the file this change was made on; None means the change creates the file
    content: bytes | None  # the new bytes; None means the change deletes the file

    def __post_init__(self) -> None:
        if self.base is not None and not (isinstance(self.base, str) and SHA256.fullmatch(self.base)):
            raise ValueError("base must be a lowercase SHA-256 hex digest or None")
        if self.content is not None and type(self.content) is not bytes:
            raise ValueError("content must be bytes or None")
        if self.base is None and self.content is None:
            raise ValueError("a change must have a base or content")


@dataclass(frozen=True)
class Patch:
    changes: Mapping[str, Change]  # relative name -> change
    skip: tuple[str, ...] = SKIP

    def __post_init__(self) -> None:
        if not self.changes:
            raise WorkspaceError("empty-patch")
        for name, change in self.changes.items():
            _name(name, self.skip)
            if not isinstance(change, Change):
                raise ValueError("every change must be a Change")
        object.__setattr__(self, "changes", MappingProxyType(dict(self.changes)))


def diff(base: Snapshot, root: str | os.PathLike[str], *, scope: Iterable[str]) -> Patch:
    """What a worker's copy at `root` changed, added and removed against the base. A change outside `scope` (file names) refuses the whole patch."""
    allowed = {_name(s, base.skip).casefold() for s in scope}
    now = snapshot(root, skip=base.skip)
    changes: dict[str, Change] = {}
    for name in sorted(now.files.keys() | base.files.keys()):
        before, after = base.files.get(name), now.files.get(name)
        if before != after:
            changes[name] = Change(before, None if after is None else _file(Path(root), name).read_bytes())
    outside = [n for n in changes if n.casefold() not in allowed]
    if outside:
        raise WorkspaceError("out-of-scope", outside)
    return Patch(changes, base.skip)


# ---- serialized writers -------------------------------------------------------------------------


def write_scope(path: str) -> str:
    """The resource scope one file is written under. The name is hashed because a store scope cannot hold a slash or a capital letter."""
    return "write:" + hashlib.sha256(_name(path, ()).casefold().encode("utf-8")).hexdigest()[:32]


def write_scopes(paths: Iterable[str]) -> tuple[str, ...]:
    scopes = tuple(sorted({write_scope(p) for p in paths}))
    if not scopes:
        raise ValueError("a work package that writes needs at least one file")
    return scopes


def claim_writes(store: Store, paths: Iterable[str]) -> tuple[str, ...]:
    """Limit each file's scope to one live writer in the store, and return the scopes to put in `LaunchRequest.resources`."""
    scopes = write_scopes(paths)
    for scope in scopes:
        store.set_limit(scope, 1)
    return scopes


# ---- integration --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Integration:
    applied: tuple[str, ...]  # files written or removed in the target, sorted
    candidate: str  # digest of the merged candidate the regression checks ran on


def _plan(root: Path, base: Snapshot, patches: Sequence[Patch], protected: Collection[str]) -> dict[str, bytes | None]:
    """The final bytes per file (None removes it) if every patch applies, in order, to what is on disk now. Raises `conflict` otherwise."""
    state = dict(snapshot(root, skip=base.skip).files)  # name -> hash, as the patches so far would leave it
    on_disk = dict(state)
    twins = {n.casefold(): n for n in on_disk}
    final: dict[str, bytes | None] = {}
    last: dict[str, tuple[str, str | None]] = {}  # case-folded name -> (name, hash after the patches so far)
    conflicts: list[str] = []
    for patch in patches:
        for name, change in sorted(patch.changes.items()):
            key = name.casefold()
            if key in protected:
                conflicts.append(f"protected:{name}")
            elif key in last:
                earlier, digest = last[key]
                if earlier != name or change.base != digest:
                    conflicts.append(f"overlap:{name}")
                    continue
            elif change.base != base.files.get(name):
                conflicts.append(f"stale:{name}")
                continue
            elif on_disk.get(name) != base.files.get(name) or twins.get(key, name) != name:
                conflicts.append(f"dirty:{name}")
                continue
            if any(p in state for p in _parents(name)) or any(n.startswith(name + "/") for n in state):
                conflicts.append(f"blocked:{name}")
                continue
            last[key] = (name, None if change.content is None else _sha(change.content))
            final[name] = change.content
            if change.content is None:
                state.pop(name, None)
            else:
                state[name] = _sha(change.content)
    if conflicts:
        raise WorkspaceError("conflict", sorted(set(conflicts)))
    return {n: d for n, d in final.items() if not (d is None and n not in on_disk)}  # created and removed again by later patches: nothing to do


def _parents(name: str) -> list[str]:
    parts = name.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _apply(root: Path, final: Mapping[str, bytes | None]) -> None:
    """Write each file through a temporary name and one rename. Any failure puts every file and folder back as it was."""
    undo: list[tuple[Path, bytes | None, int | None]] = []  # path, what it held (None: absent), its mode
    made: list[Path] = []
    temp: Path | None = None
    try:
        for name, data in sorted(final.items()):
            path = _file(root, name)
            held = path.read_bytes() if path.exists() else None
            mode = stat.S_IMODE(path.stat().st_mode) if held is not None else None
            if data is None:
                path.unlink()
                undo.append((path, held, mode))
                continue
            for folder in reversed([p for p in path.parents if not p.exists()]):
                folder.mkdir()
                made.append(folder)
            fresh = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
            with open(fresh, "xb") as handle:  # "x" never replaces a file that is already there, and a name that was taken is not ours to clean up
                temp = fresh
                handle.write(data)
            if held is not None:
                shutil.copymode(path, temp)
            os.replace(temp, path)
            temp = None
            undo.append((path, held, mode))
    except BaseException as exc:
        if temp is not None:
            temp.unlink(missing_ok=True)
        for path, held, mode in reversed(undo):
            if held is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(held)
                if mode is not None:
                    os.chmod(path, mode)
        for folder in reversed(made):
            try:
                folder.rmdir()
            except OSError:
                pass
        if isinstance(exc, OSError):
            raise WorkspaceError("apply-failed") from exc
        raise


def integrate(
    target: str | os.PathLike[str], base: Snapshot, patches: Sequence[Patch], *, scratch: str | os.PathLike[str],
    checks: Callable[[Path], Sequence[str]], protected: Iterable[str] = (),
) -> Integration:
    """Merge `patches`, in the order given (dependency order), into `target`, or write nothing.

    `checks` runs the full regression suite on the merged candidate (a path) and returns the names of the checks that failed, an empty list for a
    pass. Anything but a list or tuple of non-empty strings is refused, so a bare True, None or a string can never read as a pass. `scratch` must be
    a new or empty directory outside the target."""
    root = _directory(target)
    patches = list(patches)
    if not patches:
        raise WorkspaceError("no-patches")
    if not all(isinstance(p, Patch) for p in patches):
        raise TypeError("patches must be Patch objects")
    guarded = {_name(p, base.skip).casefold() for p in protected}
    final = _plan(root, base, patches, guarded)
    work = Path(scratch)
    existed = _fresh(work, root, "scratch-not-empty", "scratch-in-target")
    try:
        for name in snapshot(root, skip=base.skip).files:
            _file(work, name).parent.mkdir(parents=True, exist_ok=True)
            _copy(_file(root, name), _file(work, name))
        for name, data in final.items():
            path = _file(work, name)
            if data is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        before = snapshot(work, skip=())
        failed = checks(work)
        if type(failed) not in (list, tuple) or not all(isinstance(f, str) and f for f in failed):
            raise WorkspaceError("bad-check-result")
        if snapshot(work, skip=()).digest != before.digest:
            raise WorkspaceError("candidate-modified")
        if failed:
            raise WorkspaceError("checks-failed", failed)
        _plan(root, base, patches, guarded)  # the target is looked at again: a person may have edited it while the checks ran
        _apply(root, final)
        return Integration(tuple(sorted(final)), before.digest)
    finally:
        _discard(work, existed)
