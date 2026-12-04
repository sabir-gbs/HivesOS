# SPDX-License-Identifier: AGPL-3.0-or-later
"""Isolation in the product's own code: HIVESOS.md section 4.1 items 4 and 5, runtime evals RT-17 and RT-26 (d).

No platform tool such as `grep`, `find` or `realpath` is called, so every check behaves the same on macOS, Linux and Windows.

- `judge` says whether a path is inside a root by the platform's own rules, comparing whole path components and never a string prefix. Case
  matters on POSIX and not on Windows, separators on Windows are interchangeable, a drive or UNC path on POSIX (and a rooted path with no drive
  on Windows) is another platform's form and is not trusted, and a Windows name that ends in a dot or a space is refused. The platform is an
  argument, so both sets of rules are tested on any host.
- `resolve_inside` applies `judge` to real paths after symlinks are resolved, so a link that leads outside the root is refused.
- `scan_directory` finds secrets in a tree with the product's own scanner (`hivesos.redact`), by file name and kind and never by value. A
  symlink, a Windows reparse point, a file that cannot be read and a special file such as a named pipe are findings, never followed or opened.
- `stage` builds a sanitized directory from named files: whole files copied byte for byte, nothing with a secret, no symlink, a destination
  that is empty, outside any git repository and with no instruction file that a provider client would load above it. `Staged.verify` later
  reports what changed, so a read-only auditor can be proven not to have written.

Known limits (shortcuts), each with its upgrade path:
- The instruction file names default to the three the owner's global rules name (CLAUDE.md, AGENTS.md, AGENTS.override.md). The real adapters
  (H1) must pass the names their clients document, read live (section 7.4).
- Windows reserved device names (such as CON) are not judged. Upgrade: add them from Microsoft's naming documentation, read live.
- A Windows name that ends in a dot or a space is refused as a precaution, not on a verified reading of the platform's rule. It can only refuse more.
- A `.git` entry of any kind above the destination counts as a repository, including an empty folder that git itself would not treat as one. That
  refuses more, never less. The marker names are a parameter, so a test can be independent of what sits above the system temp folder.
- A whole file is read into memory to scan it. The staged files are chosen by the product and are small. Upgrade: scan in chunks that overlap.
- Windows case folding treats two names that differ only by case as one, which is wrong on a case-sensitive NTFS folder. It is the platform's default rule.
"""
from __future__ import annotations

import hashlib
import ntpath
import os
import posixpath
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Collection, Iterator, Mapping, Sequence

from hivesos import redact
from hivesos.proctree import WINDOWS

INSIDE, OUTSIDE, OTHER_FORM = "inside", "outside", "other-platform-form"
INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md", "AGENTS.override.md")
REPO_MARKERS = (".git",)  # any entry of this name above a destination makes it part of a repository, an empty folder included (fail closed)
REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: a symlink, a junction or any other redirect on Windows
DRIVE_FORM = re.compile(r"^[A-Za-z]:")


class IsolationError(Exception):
    """A refusal. `reason` is a fixed word, `detail` is a relative name or empty, and neither ever carries a value from a file."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason, self.detail = reason, detail


# ---- path rules ---------------------------------------------------------------------------------


def _absolute(path: str, windows: bool) -> bool:
    if not windows:
        return path.startswith("/")
    drive, rest = ntpath.splitdrive(path)
    return bool(drive) and rest[:1] in ("\\", "/")


def _parts(path: str, windows: bool) -> tuple[str, ...]:
    if not windows:
        return tuple(p for p in path.split("/") if p)
    drive, rest = ntpath.splitdrive(path)
    return (ntpath.normcase(drive), *(ntpath.normcase(p) for p in rest.split("\\") if p))  # the path was normalised: every separator is a backslash


def judge(root: str, path: str, *, windows: bool = WINDOWS) -> str:
    """INSIDE, OUTSIDE or OTHER_FORM for `path` against an absolute `root`, by the rules of the platform. A relative path is taken from the root."""
    for value in (root, path):
        if not isinstance(value, str) or "\0" in value:
            raise IsolationError("bad-path")
    flavor = ntpath if windows else posixpath
    if not _absolute(root, windows):
        raise IsolationError("root-not-absolute")
    if (not windows and (DRIVE_FORM.match(path) or path.startswith("\\\\"))) or (windows and not ntpath.splitdrive(path)[0] and path[:1] in ("/", "\\")):
        return OTHER_FORM
    if windows and ntpath.splitdrive(path)[0] and not _absolute(path, windows):
        return OUTSIDE  # drive-relative (C:x) means relative to a directory that is not known here, so it cannot be shown inside
    if windows and any(p not in (".", "..") and p != p.rstrip(". ") for p in path.replace("/", "\\").split("\\")):
        return OUTSIDE  # a name ending in a dot or a space can mean another name on Windows: refused as a precaution
    base = flavor.normpath(root)
    target = flavor.normpath(flavor.join(base, path))  # join keeps an absolute path as it is
    want, got = _parts(base, windows), _parts(target, windows)
    return INSIDE if got[:len(want)] == want else OUTSIDE


def contains(root: str, path: str, *, windows: bool = WINDOWS) -> bool:
    return judge(root, path, windows=windows) == INSIDE


def resolve_inside(root: str | os.PathLike[str], path: str | os.PathLike[str]) -> Path:
    """The real path of `path` under `root` with every symlink resolved, or IsolationError when it leaves the root. The path need not exist yet."""
    base = os.path.realpath(root)
    if not os.path.isdir(base):
        raise IsolationError("root-not-a-directory")
    given = os.fspath(path)
    real = os.path.realpath(given if os.path.isabs(given) else os.path.join(base, given))
    verdict = judge(base, real)
    if verdict != INSIDE:
        raise IsolationError(verdict)
    return Path(real)


# ---- scanning -----------------------------------------------------------------------------------


@dataclass(frozen=True, order=True)
class Finding:
    path: str  # relative to the scanned directory, with forward slashes
    kind: str  # env:NAME, private-key-block, symlink, special-file or unreadable


def _is_link(entry: "os.DirEntry[str]") -> bool:
    """A symlink, or on Windows any reparse point (a junction is one), which a walk must not follow."""
    if entry.is_symlink():
        return True
    try:
        return bool(getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & REPARSE_POINT)
    except OSError:
        return True  # what cannot be examined is not followed


def _walk(root: Path, rel: str = "", skip: Collection[str] = ()) -> Iterator[tuple[str, str, Path]]:
    """(relative path, kind, real path) of everything under root, in the order the platform lists it. kind: file, symlink, special or unreadable. Nothing is followed.
    `skip` names entries to leave out at the top level only, and are not entered."""
    here = root / rel if rel else root
    try:
        with os.scandir(here) as it:
            entries = list(it)
    except OSError:
        yield rel, "unreadable", here
        return
    for entry in entries:
        if entry.name in skip:  # the recursion below passes no skip, so this only ever applies at the top
            continue
        name = f"{rel}/{entry.name}" if rel else entry.name
        if _is_link(entry):
            yield name, "symlink", Path(entry.path)
        elif entry.is_dir(follow_symlinks=False):
            yield from _walk(root, name)
        elif entry.is_file(follow_symlinks=False):
            yield name, "file", Path(entry.path)
        else:
            yield name, "special", Path(entry.path)


def _need_directory(directory: str | os.PathLike[str]) -> Path:
    d = Path(directory)
    if d.is_symlink() or not d.is_dir():
        raise IsolationError("not-a-directory")
    return d


def scan_directory(directory: str | os.PathLike[str], env: Mapping[str, str]) -> list[Finding]:
    """Secrets and unsafe entries under a directory, by relative name and kind. The values are never returned. Empty means nothing was found."""
    root = _need_directory(directory)
    found: list[Finding] = []
    for name, kind, real in _walk(root):
        if kind == "file":
            try:
                data = real.read_bytes()
            except OSError:
                found.append(Finding(name, "unreadable"))
                continue
            found += [Finding(name, d) for d in redact.find_secrets(data.decode("utf-8", errors="replace"), env)]
        else:
            found.append(Finding(name, "special-file" if kind == "special" else kind))
    return sorted(found)


# ---- staging ------------------------------------------------------------------------------------


def _digests(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, kind, real in _walk(root):
        if kind == "file":
            try:
                out[name] = hashlib.sha256(real.read_bytes()).hexdigest()
            except OSError:
                out[name] = "<unreadable>"  # never a hex digest, so it differs from the manifest whether the file is old or added (M-15)
        else:
            out[name] = f"<{kind}>"
    return out


@dataclass(frozen=True)
class Staged:
    root: Path
    manifest: Mapping[str, str]  # relative name -> SHA-256 of the bytes staged

    def verify(self) -> list[str]:
        """Names that differ from what was staged: edited, added, removed, or replaced by a link. Empty means untouched."""
        now = _digests(self.root)
        return sorted({n for n in now.keys() | self.manifest.keys() if now.get(n) != self.manifest.get(n)})


def _check_name(name: object) -> str:
    if (not isinstance(name, str) or "\0" in name or "\\" in name or DRIVE_FORM.match(name)
            or any(p == "" or p != p.rstrip(". ") for p in name.split("/"))):  # an empty part covers "", "/x" and "a//"; a dot part covers "." and ".."
        raise IsolationError("bad-name", name if isinstance(name, str) and "\0" not in name else "")
    return name


def _check_destination(dest: Path, forbidden_above: Sequence[str], repo_markers: Sequence[str]) -> None:
    if dest.is_symlink() or (dest.exists() and (not dest.is_dir() or any(dest.iterdir()))):
        raise IsolationError("dest-not-empty")
    for ancestor in Path(os.path.realpath(dest)).parents:
        if any((ancestor / marker).exists() for marker in repo_markers):
            raise IsolationError("dest-in-repo")
        for name in forbidden_above:
            if (ancestor / name).exists():
                raise IsolationError(f"instruction-file-above:{name}")


def stage(entries: Sequence[tuple[str | os.PathLike[str], str]], dest: str | os.PathLike[str], env: Mapping[str, str], *,
          forbidden_above: Sequence[str] = INSTRUCTION_FILES, repo_markers: Sequence[str] = REPO_MARKERS) -> Staged:
    """Copy named files into a fresh private directory, byte for byte. `entries` is (source path, name inside the directory).
    Refuses, and leaves nothing behind, for a bad or duplicate name, a source that is a symlink or not a file, a secret in a source,
    a destination that is not empty, is inside a git repository, or has an instruction file above it."""
    if not entries:
        raise IsolationError("no-entries")
    seen: set[str] = set()
    for _, name in entries:
        if isinstance(name, str) and (leaked := redact.find_secrets(name, env)):
            raise IsolationError(f"secret:{leaked[0]}")  # no detail: the name is the secret
        key = _check_name(name).casefold()
        if key in seen:
            raise IsolationError("duplicate-name", name)
        seen.add(key)
    target = Path(dest)
    _check_destination(target, forbidden_above, repo_markers)
    loaded: list[tuple[str, bytes]] = []
    for source, name in entries:
        src = Path(source)
        if src.is_symlink():
            raise IsolationError("source-symlink", name)
        if not src.is_file():
            raise IsolationError("source-not-a-file", name)
        data = src.read_bytes()
        found = redact.find_secrets(data.decode("utf-8", errors="replace"), env)
        if found:
            raise IsolationError(f"secret:{found[0]}", name)
        loaded.append((name, data))
    existed = target.exists()
    created: list[Path] = []
    try:
        if not existed:
            target.mkdir(parents=True)
            created.append(target)
        _private(target)
        for name, data in loaded:
            path = target.joinpath(*name.split("/"))
            for folder in reversed([p for p in path.parents if target in p.parents and not p.exists()]):
                folder.mkdir()
                _private(folder)
                created.append(folder)
            path.write_bytes(data)
            _private(path, file=True)
            created.append(path)
        left = scan_directory(target, env)
        if left:
            raise IsolationError(f"secret:{left[0].kind}" if left[0].kind.startswith(("env:", "private-")) else left[0].kind, left[0].path)
    except BaseException:
        for path in reversed(created):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        raise
    return Staged(target, MappingProxyType({name: hashlib.sha256(data).hexdigest() for name, data in loaded}))


def _private(path: Path, *, file: bool = False) -> None:
    if not WINDOWS:  # modes do not bind on Windows; the staging folder's own ACLs apply there
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR | (0 if file else stat.S_IXUSR))
