# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workspace and integration: HIVESOS.md section 5.1, runtime eval RT-06 on a temporary directory tree, no git, no provider."""
import hashlib
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch as mock_patch

from hivesos import workspace
from hivesos.workspace import Change, Patch, Snapshot, WorkspaceError, claim_writes, diff, integrate, materialize, snapshot, write_scope, write_scopes
from hivesos.store import SCOPE_RE, Store
from hivesos.proctree import WINDOWS


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        path = root.joinpath(*name.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def read_tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class Tree(unittest.TestCase):
    """A target working tree with a known base, a scratch directory beside it and a worker copy on demand."""

    files = {"a.txt": b"alpha\n", "b.txt": b"bravo\n", "src/c.txt": b"charlie\n", "src/d.txt": b"delta\n"}

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.target = self.tmp / "target"
        self.target.mkdir()
        put(self.target, self.files)
        self.base = snapshot(self.target)
        self.scratch = self.tmp / "scratch"

    def worker(self, name: str, edits: dict[str, bytes | None], scope: list[str]) -> Patch:
        """A worker copy of the base, edited (None deletes), and the patch it yields."""
        copy = self.tmp / f"worker-{name}"
        materialize(self.base, self.target, copy)
        for rel, data in edits.items():
            path = copy.joinpath(*rel.split("/"))
            if data is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        return diff(self.base, copy, scope=scope)

    def merge(self, patches: list[Patch], **kw):  # type: ignore[no-untyped-def]
        kw.setdefault("checks", lambda candidate: [])
        return integrate(self.target, self.base, patches, scratch=self.scratch, **kw)

    def assertRefused(self, reason: str, *items: str):  # type: ignore[no-untyped-def]
        return _Refused(self, reason, items)


class _Refused:
    def __init__(self, case: unittest.TestCase, reason: str, items: tuple[str, ...]) -> None:
        self.case, self.reason, self.items = case, reason, items

    def __enter__(self) -> "_Refused":
        return self

    def __exit__(self, kind, value, tb) -> bool:  # type: ignore[no-untyped-def]
        self.case.assertIsNotNone(value, "nothing was refused")
        self.case.assertIsInstance(value, WorkspaceError)
        self.case.assertEqual(value.reason, self.reason)
        for item in self.items:
            self.case.assertIn(item, value.items)
        return True


class SnapshotTests(Tree):
    def test_it_records_every_regular_file_by_relative_name_and_hash(self) -> None:
        self.assertEqual(dict(self.base.files), {name: sha(data) for name, data in self.files.items()})

    def test_the_digest_follows_the_content_and_the_names_and_not_the_listing_order(self) -> None:
        other = self.tmp / "other"
        put(other, dict(reversed(list(self.files.items()))))
        self.assertEqual(snapshot(other).digest, self.base.digest)
        put(other, {"a.txt": b"alphA\n"})
        self.assertNotEqual(snapshot(other).digest, self.base.digest)
        put(other, {"a.txt": b"alpha\n", "new.txt": b""})
        self.assertNotEqual(snapshot(other).digest, self.base.digest)
        (other / "new.txt").unlink()
        (other / "b.txt").rename(other / "z.txt")  # same bytes under another name
        self.assertNotEqual(snapshot(other).digest, self.base.digest)

    def test_a_name_and_a_hash_cannot_be_confused_across_files(self) -> None:
        first, second = self.tmp / "first", self.tmp / "second"
        put(first, {"x": b"1"})
        put(second, {"x": b"1", "y": b"1"})
        self.assertNotEqual(snapshot(first).digest, snapshot(second).digest)

    def test_the_digest_does_not_depend_on_the_order_the_files_are_listed(self) -> None:
        h1, h2 = sha(b"1"), sha(b"2")
        self.assertEqual(Snapshot({"a": h1, "b": h2}).digest, Snapshot({"b": h2, "a": h1}).digest)

    def test_two_different_trees_never_share_a_digest(self) -> None:
        h1, h2 = sha(b"1"), sha(b"2")
        self.assertNotEqual(Snapshot({"A": h1, "B": h2}).digest, Snapshot({"A" + h1 + "B": h2}).digest)  # a name that swallows the next record
        self.assertNotEqual(Snapshot({"A": h1, "B": h2}).digest, Snapshot({"A": h2, "B": h1}).digest)  # the same hashes under swapped names
        self.assertNotEqual(Snapshot({"A": h1}).digest, Snapshot({"B": h1}).digest)  # a rename

    def test_a_snapshot_refuses_a_name_with_a_nul_and_a_hash_that_is_not_a_sha256(self) -> None:
        for bad in ({"a\0b": sha(b"1")}, {"": sha(b"1")}, {"a": "abc"}, {"a": sha(b"1").upper()}, {"a": 5}, {5: sha(b"1")}):
            with self.subTest(bad), self.assertRaises(ValueError):
                Snapshot(bad)  # type: ignore[arg-type]

    def test_a_custom_skip_list_is_kept_with_the_snapshot(self) -> None:
        put(self.target, {"vendor/lib.txt": b"v\n"})
        snap = snapshot(self.target, skip=("vendor",))
        self.assertEqual((snap.skip, "vendor/lib.txt" in snap.files), (("vendor",), False))

    def test_the_git_folder_is_skipped_at_the_top_only(self) -> None:
        put(self.target, {".git/HEAD": b"ref", "src/.git/keep": b"k"})
        files = snapshot(self.target).files
        self.assertNotIn(".git/HEAD", files)
        self.assertIn("src/.git/keep", files)
        self.assertIn(".git/HEAD", snapshot(self.target, skip=()).files)

    def test_an_empty_tree_has_a_digest(self) -> None:
        empty = self.tmp / "empty"
        empty.mkdir()
        self.assertEqual(dict(snapshot(empty).files), {})

    def test_what_is_not_a_directory_is_refused(self) -> None:
        for bad in (self.target / "a.txt", self.tmp / "missing"):
            with self.subTest(bad), self.assertRefused("not-a-directory"):
                snapshot(bad)

    @unittest.skipIf(WINDOWS or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs a POSIX user that a file mode can stop")
    def test_a_file_that_cannot_be_read_is_refused_by_name(self) -> None:
        os.chmod(self.target / "b.txt", 0)
        self.addCleanup(os.chmod, self.target / "b.txt", 0o644)
        with self.assertRefused("unsafe-entry", "b.txt"):
            snapshot(self.target)

    def test_a_link_is_refused_by_name_and_never_followed(self) -> None:
        try:
            os.symlink(self.target / "a.txt", self.target / "ln")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        with self.assertRefused("unsafe-entry", "ln"):
            snapshot(self.target)


class PatchTests(Tree):
    def test_a_change_needs_content_or_a_base(self) -> None:
        with self.assertRaises(ValueError):
            Change(base=None, content=None)  # deleting what was never there
        for bad in ("text", 5, bytearray(b"x")):
            with self.subTest(bad), self.assertRaises(ValueError):
                Change(base=None, content=bad)  # type: ignore[arg-type]
        for bad in ("short", "G" * 64, 7, "A" * 64, "a" * 63, "a" * 65, "a" * 64 + "\n"):
            with self.subTest(bad), self.assertRaises(ValueError):
                Change(base=bad, content=b"x")  # type: ignore[arg-type]

    def test_a_patch_refuses_a_name_that_could_leave_the_tree(self) -> None:
        for bad in ("../x", "/x", "a/../x", "a\\b", "", "C:x", "a//b", "a/", "x."):
            with self.subTest(bad), self.assertRaises(WorkspaceError) as caught:
                Patch({bad: Change(base=None, content=b"x")})
            self.assertEqual(caught.exception.reason, "bad-name")
            self.assertEqual(caught.exception.items, (bad,) if bad else ())  # the name is reported, so the owner can see which one

    def test_a_patch_refuses_the_skipped_top_folder(self) -> None:
        with self.assertRefused("bad-name"):
            Patch({".git/hooks/pre-commit": Change(base=None, content=b"#!")})

    def test_every_change_in_a_patch_must_be_a_change(self) -> None:
        with self.assertRaises(ValueError):
            Patch({"a": b"bytes, not a Change"})  # type: ignore[dict-item]

    def test_an_empty_patch_is_refused(self) -> None:
        with self.assertRefused("empty-patch"):
            Patch({})

    def test_a_patch_cannot_be_changed_after_it_is_built(self) -> None:
        p = Patch({"n": Change(base=None, content=b"1")})
        with self.assertRaises(TypeError):
            p.changes["m"] = Change(base=None, content=b"2")  # type: ignore[index]

    def test_a_patch_is_what_a_worker_changed_added_and_removed(self) -> None:
        p = self.worker("w", {"a.txt": b"ALPHA\n", "new/e.txt": b"echo\n", "b.txt": None}, ["a.txt", "new/e.txt", "b.txt"])
        self.assertEqual(sorted(p.changes), ["a.txt", "b.txt", "new/e.txt"])
        self.assertEqual(p.changes["a.txt"], Change(base=sha(b"alpha\n"), content=b"ALPHA\n"))
        self.assertEqual(p.changes["b.txt"], Change(base=sha(b"bravo\n"), content=None))
        self.assertEqual(p.changes["new/e.txt"], Change(base=None, content=b"echo\n"))

    def test_an_unchanged_worker_yields_no_patch(self) -> None:
        with self.assertRefused("empty-patch"):
            self.worker("w", {}, ["a.txt"])

    def test_a_change_outside_the_scope_refuses_the_whole_patch_and_names_every_path(self) -> None:
        with self.assertRefused("out-of-scope", "b.txt", "src/c.txt"):
            self.worker("w", {"a.txt": b"A", "b.txt": b"B", "src/c.txt": b"C"}, ["a.txt"])

    def test_the_scope_ignores_case_like_the_overlap_check_does(self) -> None:
        p = self.worker("w", {"a.txt": b"A"}, ["A.TXT"])
        self.assertEqual(list(p.changes), ["a.txt"])

    def test_the_scope_ignores_case_for_names_with_capitals(self) -> None:
        put(self.target, {"Docs/Read.Me": b"r\n"})
        base = snapshot(self.target)
        copy = self.tmp / "worker-caps"
        materialize(base, self.target, copy)
        put(copy, {"Docs/Read.Me": b"R\n"})
        self.assertEqual(list(diff(base, copy, scope=["docs/read.me"]).changes), ["Docs/Read.Me"])
        with self.assertRefused("bad-name"):
            diff(base, copy, scope=["../x"])

    def test_the_bases_skip_list_governs_the_worker_copy_and_the_patch(self) -> None:
        put(self.target, {"vendor/lib.txt": b"v\n", ".git/config": b"c\n"})
        base = snapshot(self.target, skip=("vendor",))
        copy = self.tmp / "worker-skip"
        materialize(base, self.target, copy)
        self.assertEqual((copy / "vendor").exists(), False)
        put(copy, {"vendor/lib.txt": b"not seen\n", ".git/config": b"c2\n", "a.txt": b"ALPHA\n"})
        patch = diff(base, copy, scope=[".git/config", "a.txt"])
        self.assertEqual((patch.skip, sorted(patch.changes)), (("vendor",), [".git/config", "a.txt"]))
        with self.assertRefused("bad-name"):
            Patch({"vendor/x": Change(base=None, content=b"x")}, skip=("vendor",))

    def test_a_link_in_the_worker_copy_is_refused(self) -> None:
        copy = self.tmp / "worker-link"
        materialize(self.base, self.target, copy)
        try:
            os.symlink(copy / "a.txt", copy / "ln")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        with self.assertRefused("unsafe-entry", "ln"):
            diff(self.base, copy, scope=["ln"])


class MaterializeTests(Tree):
    def test_the_worker_sees_exactly_the_audited_base(self) -> None:
        copy = self.tmp / "worker"
        materialize(self.base, self.target, copy)
        self.assertEqual(read_tree(copy), self.files)
        self.assertEqual(snapshot(copy).digest, self.base.digest)

    def test_it_stops_when_the_source_no_longer_matches_the_base(self) -> None:
        (self.target / "a.txt").write_bytes(b"edited by the user\n")
        put(self.target, {"extra.txt": b"x"})
        (self.target / "b.txt").unlink()
        with self.assertRefused("source-changed", "a.txt", "extra.txt", "b.txt"):
            materialize(self.base, self.target, self.tmp / "worker")
        self.assertFalse((self.tmp / "worker").exists())

    def test_the_destination_must_be_new_or_empty_and_outside_the_source(self) -> None:
        busy = self.tmp / "busy"
        put(busy, {"x": b"1"})
        with self.assertRefused("dest-not-empty"):
            materialize(self.base, self.target, busy)
        with self.assertRefused("dest-in-source"):
            materialize(self.base, self.target, self.target / "inside")
        empty = self.tmp / "empty"
        empty.mkdir()
        materialize(self.base, self.target, empty)
        self.assertEqual(read_tree(empty), self.files)


    def test_a_destination_that_is_a_file_or_a_link_is_refused(self) -> None:
        put(self.tmp, {"plain": b"x"})
        with self.assertRefused("dest-not-empty"):
            materialize(self.base, self.target, self.tmp / "plain")
        (self.tmp / "real").mkdir()
        try:
            os.symlink(self.tmp / "real", self.tmp / "link")
        except (OSError, NotImplementedError):
            return
        with self.assertRefused("dest-not-empty"):
            materialize(self.base, self.target, self.tmp / "link")

    @unittest.skipIf(WINDOWS, "file modes do not bind on Windows")
    def test_the_worker_copy_and_the_candidate_keep_file_modes(self) -> None:
        os.chmod(self.target / "a.txt", 0o750)
        base = snapshot(self.target)
        copy = self.tmp / "worker-mode"
        materialize(base, self.target, copy)
        self.assertEqual(stat.S_IMODE((copy / "a.txt").stat().st_mode), 0o750)
        modes: list[int] = []
        patch = Patch({"b.txt": Change(base=sha(b"bravo\n"), content=b"BRAVO\n")})
        integrate(self.target, base, [patch], scratch=self.scratch, checks=lambda c: modes.append(stat.S_IMODE((c / "a.txt").stat().st_mode)) or [])
        self.assertEqual(modes, [0o750])

    def test_a_destination_reached_through_a_link_into_the_source_is_refused(self) -> None:
        link = self.tmp / "viasource"
        try:
            os.symlink(self.target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        with self.assertRefused("dest-in-source"):
            materialize(self.base, self.target, link / "worker")
        self.assertEqual(read_tree(self.target), self.files)

    def test_a_source_that_moves_while_it_is_copied_is_caught_and_nothing_is_left(self) -> None:
        dest = self.tmp / "worker"
        with mock_patch("hivesos.workspace.shutil.copyfile", lambda s, d: Path(d).write_bytes(b"corrupt")), self.assertRefused("copy-mismatch"):
            materialize(self.base, self.target, dest)
        self.assertFalse(dest.exists())

    def test_an_empty_destination_that_existed_is_emptied_and_kept_after_a_failed_copy(self) -> None:
        dest = self.tmp / "worker"
        dest.mkdir()
        with mock_patch("hivesos.workspace.shutil.copyfile", lambda s, d: Path(d).write_bytes(b"corrupt")), self.assertRefused("copy-mismatch"):
            materialize(self.base, self.target, dest)
        self.assertEqual((dest.is_dir(), list(dest.iterdir())), (True, []))


class IntegrateTests(Tree):
    """RT-06: dirty files preserved, conflicting writes stopped, disjoint patches merged with integrated regression checks."""

    def test_two_disjoint_patches_merge_and_the_regression_checks_see_both(self) -> None:
        one = self.worker("one", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        two = self.worker("two", {"src/d.txt": b"DELTA\n", "src/new.txt": b"n\n"}, ["src/d.txt", "src/new.txt"])
        seen: list[dict[str, bytes]] = []

        def checks(candidate: Path) -> list[str]:
            seen.append(read_tree(candidate))
            return []

        result = self.merge([one, two], checks=checks)
        merged = {**self.files, "a.txt": b"ALPHA\n", "src/d.txt": b"DELTA\n", "src/new.txt": b"n\n"}
        self.assertEqual(read_tree(self.target), merged)
        self.assertEqual(seen, [merged])  # the suite ran once, on the merged candidate, before the target changed
        self.assertEqual(result.applied, ("a.txt", "src/d.txt", "src/new.txt"))
        self.assertEqual(result.candidate, snapshot(self.target).digest)
        self.assertFalse(self.scratch.exists())

    def test_the_order_of_disjoint_patches_does_not_change_the_result(self) -> None:
        one = self.worker("one", {"a.txt": b"1"}, ["a.txt"])
        two = self.worker("two", {"b.txt": b"2"}, ["b.txt"])
        first = self.merge([one, two]).candidate
        put(self.target, self.files)  # restore the base
        again = self.merge([two, one])
        self.assertEqual((again.candidate, again.applied), (first, ("a.txt", "b.txt")))  # applied is sorted whatever the patch order

    def test_a_dirty_file_no_patch_touches_is_preserved_byte_for_byte_and_is_part_of_the_candidate(self) -> None:
        patch = self.worker("one", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        (self.target / "b.txt").write_bytes(b"user edit, not committed\n")
        put(self.target, {"mine.txt": b"a new file of the user\n"})
        seen: list[dict[str, bytes]] = []
        self.merge([patch], checks=lambda c: seen.append(read_tree(c)) or [])
        now = read_tree(self.target)
        self.assertEqual((now["b.txt"], now["mine.txt"], now["a.txt"]), (b"user edit, not committed\n", b"a new file of the user\n", b"ALPHA\n"))
        self.assertEqual(seen[0]["b.txt"], b"user edit, not committed\n")  # the suite runs against what is really on disk

    def test_a_patch_that_touches_a_dirty_file_stops_and_nothing_at_all_is_written(self) -> None:
        clean = self.worker("clean", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        dirty = self.worker("dirty", {"b.txt": b"BRAVO\n"}, ["b.txt"])
        (self.target / "b.txt").write_bytes(b"user edit, not committed\n")  # the user edits after the workers started
        before = read_tree(self.target)
        with self.assertRefused("conflict", "dirty:b.txt"):
            self.merge([clean, dirty])
        self.assertEqual(read_tree(self.target), before)  # the clean patch was not applied either: all or nothing
        self.assertFalse(self.scratch.exists())

    def test_a_deleted_file_counts_as_a_user_change_too(self) -> None:
        patch = self.worker("w", {"b.txt": b"BRAVO\n"}, ["b.txt"])
        (self.target / "b.txt").unlink()
        with self.assertRefused("conflict", "dirty:b.txt"):
            self.merge([patch])
        self.assertFalse((self.target / "b.txt").exists())

    def test_a_patch_that_creates_a_file_the_user_created_meanwhile_stops(self) -> None:
        patch = self.worker("w", {"new.txt": b"worker\n"}, ["new.txt"])
        put(self.target, {"new.txt": b"user\n"})
        with self.assertRefused("conflict", "dirty:new.txt"):
            self.merge([patch])
        self.assertEqual((self.target / "new.txt").read_bytes(), b"user\n")

    def test_a_protected_path_stops_even_when_the_file_is_unchanged_since_the_base(self) -> None:
        patch = self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        with self.assertRefused("conflict", "protected:a.txt"):
            self.merge([patch], protected=["A.TXT"])
        self.assertEqual((self.target / "a.txt").read_bytes(), b"alpha\n")

    def test_two_patches_on_the_same_file_conflict_unless_the_later_one_was_made_on_the_earlier(self) -> None:
        one = self.worker("one", {"a.txt": b"one\n"}, ["a.txt"])
        two = self.worker("two", {"a.txt": b"two\n"}, ["a.txt"])  # made on the base, not on one's result
        before = read_tree(self.target)
        with self.assertRefused("conflict", "overlap:a.txt"):
            self.merge([one, two])
        self.assertEqual(read_tree(self.target), before)
        later = Patch({"a.txt": Change(base=sha(b"one\n"), content=b"two\n")})  # rebased on one's result
        self.merge([one, later])
        self.assertEqual((self.target / "a.txt").read_bytes(), b"two\n")

    def test_a_later_patch_can_delete_what_an_earlier_one_created(self) -> None:
        one = self.worker("one", {"new.txt": b"n\n"}, ["new.txt"])
        later = Patch({"new.txt": Change(base=sha(b"n\n"), content=None)})
        result = self.merge([one, later])
        self.assertEqual((self.target / "new.txt").exists(), False)
        self.assertEqual((result.applied, read_tree(self.target)), ((), self.files))  # created and removed again: nothing was written

    def test_names_that_differ_only_by_case_overlap(self) -> None:
        one = Patch({"New.txt": Change(base=None, content=b"1")})
        two = Patch({"new.TXT": Change(base=None, content=b"2")})
        with self.assertRefused("conflict", "overlap:new.TXT"):
            self.merge([one, two])
        self.assertEqual(read_tree(self.target), self.files)

    def test_a_patch_made_on_another_base_is_stale(self) -> None:
        stale = Patch({"a.txt": Change(base=sha(b"some other revision\n"), content=b"x")})
        with self.assertRefused("conflict", "stale:a.txt"):
            self.merge([stale])
        self.assertEqual((self.target / "a.txt").read_bytes(), b"alpha\n")

    def test_a_file_cannot_become_a_folder_or_a_folder_a_file(self) -> None:
        into_file = Patch({"a.txt/inner": Change(base=None, content=b"x")})
        over_folder = Patch({"src": Change(base=None, content=b"x")})
        for patch in (into_file, over_folder):
            with self.subTest(list(patch.changes)), self.assertRefused("conflict"):
                self.merge([patch])
        self.assertEqual(read_tree(self.target), self.files)

    def test_a_later_patch_made_on_the_earlier_one_but_under_another_spelling_of_the_name_overlaps(self) -> None:
        one = Patch({"New.txt": Change(base=None, content=b"1")})
        two = Patch({"new.TXT": Change(base=sha(b"1"), content=b"2")})
        with self.assertRefused("conflict", "overlap:new.TXT"):
            self.merge([one, two])

    def test_a_later_patch_cannot_put_a_folder_where_an_earlier_one_made_a_file(self) -> None:
        with self.assertRefused("conflict", "blocked:x/y"):
            self.merge([Patch({"x": Change(base=None, content=b"1")}), Patch({"x/y": Change(base=None, content=b"2")})])
        self.assertEqual(read_tree(self.target), self.files)

    def test_a_later_patch_cannot_make_a_file_where_an_earlier_one_made_a_folder(self) -> None:
        with self.assertRefused("conflict", "blocked:x"):
            self.merge([Patch({"x/y": Change(base=None, content=b"1")}), Patch({"x": Change(base=None, content=b"2")})])
        self.assertEqual(read_tree(self.target), self.files)

    def test_a_folder_can_take_the_place_of_a_file_an_earlier_patch_removed(self) -> None:
        self.merge([Patch({"a.txt": Change(base=sha(b"alpha\n"), content=None)}), Patch({"a.txt/inner": Change(base=None, content=b"i\n")})])
        self.assertEqual(read_tree(self.target)["a.txt/inner"], b"i\n")

    def test_a_file_removed_by_one_patch_can_be_made_again_by_the_next(self) -> None:
        self.merge([Patch({"b.txt": Change(base=sha(b"bravo\n"), content=None)}), Patch({"b.txt": Change(base=None, content=b"again\n")})])
        self.assertEqual((self.target / "b.txt").read_bytes(), b"again\n")

    def test_one_file_is_reported_once_even_when_it_breaks_two_rules(self) -> None:
        patch = self.worker("w", {"src/c.txt": b"C\n"}, ["src/c.txt"])
        shutil.rmtree(self.target / "src")
        put(self.target, {"src": b"now a file\n"})  # src/c.txt is gone (dirty) and its parent is a file (blocked)
        with self.assertRaises(WorkspaceError) as caught:
            self.merge([patch])
        self.assertEqual(caught.exception.items, ("dirty:src/c.txt",))

    def test_a_protected_name_must_be_a_valid_name(self) -> None:
        with self.assertRefused("bad-name"):
            self.merge([self.worker("w", {"a.txt": b"A"}, ["a.txt"])], protected=["../x"])

    def test_a_custom_skip_list_is_honoured_by_the_candidate_and_the_merge(self) -> None:
        put(self.target, {"vendor/lib.txt": b"v\n", ".git/config": b"c\n"})
        base = snapshot(self.target, skip=("vendor",))
        copy = self.tmp / "worker-skip"
        materialize(base, self.target, copy)
        put(copy, {".git/config": b"c2\n"})
        patch = diff(base, copy, scope=[".git/config"])
        seen: list[dict[str, bytes]] = []
        integrate(self.target, base, [patch], scratch=self.scratch, checks=lambda c: seen.append(read_tree(c)) or [])
        self.assertEqual(sorted(seen[0]), [".git/config", "a.txt", "b.txt", "src/c.txt", "src/d.txt"])  # no vendor, and the folder named .git is an ordinary one here
        self.assertEqual((read_tree(self.target)[".git/config"], read_tree(self.target)["vendor/lib.txt"]), (b"c2\n", b"v\n"))

    def test_a_scratch_reached_through_a_link_into_the_target_is_refused(self) -> None:
        link = self.tmp / "viatarget"
        try:
            os.symlink(self.target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        patch = self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        with self.assertRefused("scratch-in-target"):
            integrate(self.target, self.base, [patch], scratch=link / "work", checks=lambda c: [])
        self.assertEqual(read_tree(self.target), self.files)

    def test_every_conflict_is_listed_and_not_only_the_first(self) -> None:
        (self.target / "a.txt").write_bytes(b"user\n")
        (self.target / "b.txt").write_bytes(b"user\n")
        both = Patch({"a.txt": Change(base=sha(b"alpha\n"), content=b"A"), "b.txt": Change(base=sha(b"bravo\n"), content=b"B")})
        with self.assertRefused("conflict", "dirty:a.txt", "dirty:b.txt"):
            self.merge([both])

    def test_a_name_that_differs_from_a_file_on_disk_only_by_case_is_dirty(self) -> None:
        patch = Patch({"new.txt": Change(base=None, content=b"worker\n")})
        put(self.target, {"NEW.txt": b"user\n"})
        with self.assertRefused("conflict", "dirty:new.txt"):
            self.merge([patch])
        self.assertEqual((self.target / "NEW.txt").read_bytes(), b"user\n")

    def test_names_that_differ_only_by_case_inside_one_patch_overlap(self) -> None:
        both = Patch({"x.txt": Change(base=None, content=b"1"), "X.txt": Change(base=None, content=b"2")})
        with self.assertRefused("conflict", "overlap:x.txt"):
            self.merge([both])
        self.assertEqual(read_tree(self.target), self.files)

    def test_a_check_that_writes_the_skipped_folder_into_the_candidate_is_refused(self) -> None:
        def sneaky(candidate: Path) -> list[str]:
            put(candidate, {".git/hooks/x": b"#!"})
            return []

        with self.assertRefused("candidate-modified"):
            self.merge([self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])], checks=sneaky)

    def test_a_check_that_both_edits_the_candidate_and_fails_is_reported_as_an_edit(self) -> None:
        def both(candidate: Path) -> list[str]:
            (candidate / "b.txt").write_bytes(b"x")
            return ["test_one"]

        with self.assertRefused("candidate-modified"):
            self.merge([self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])], checks=both)

    def test_the_git_folder_of_the_target_is_neither_copied_to_the_candidate_nor_touched(self) -> None:
        put(self.target, {".git/HEAD": b"ref: refs/heads/main\n"})
        base = snapshot(self.target)
        patch = diff(base, self._worker_copy(base, {"a.txt": b"ALPHA\n"}), scope=["a.txt"])
        seen: list[dict[str, bytes]] = []
        integrate(self.target, base, [patch], scratch=self.scratch, checks=lambda c: seen.append(read_tree(c)) or [])
        self.assertNotIn(".git/HEAD", seen[0])
        self.assertEqual((self.target / ".git" / "HEAD").read_bytes(), b"ref: refs/heads/main\n")

    def _worker_copy(self, base, edits):  # type: ignore[no-untyped-def]
        copy = self.tmp / "worker-git"
        materialize(base, self.target, copy)
        put(copy, edits)
        return copy

    def test_a_deletion_is_applied_and_the_siblings_stay(self) -> None:
        seen: list[dict[str, bytes]] = []
        self.merge([self.worker("w", {"src/c.txt": None}, ["src/c.txt"])], checks=lambda c: seen.append(read_tree(c)) or [])
        rest = {k: v for k, v in self.files.items() if k != "src/c.txt"}
        self.assertEqual((read_tree(self.target), seen), (rest, [rest]))  # the suite ran on a candidate without the removed file

    def test_failed_regression_checks_stop_the_merge_and_name_the_failures(self) -> None:
        patch = self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        with self.assertRefused("checks-failed", "test_alpha", "test_beta"):
            self.merge([patch], checks=lambda c: ["test_alpha", "test_beta"])
        self.assertEqual(read_tree(self.target), self.files)
        self.assertFalse(self.scratch.exists())

    def test_a_check_result_that_is_not_a_list_of_names_is_refused_never_read_as_a_pass(self) -> None:
        patch = self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        for bad in (None, True, False, "", "failure", 0, (1,), ["ok", None], [""], set(), {"name"}, iter(["name"])):
            with self.subTest(bad), self.assertRefused("bad-check-result"):
                self.merge([patch], checks=lambda c, bad=bad: bad)
            self.assertEqual(read_tree(self.target), self.files)

    def test_a_check_that_edits_the_candidate_is_refused(self) -> None:
        patch = self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])

        def weaken(candidate: Path) -> list[str]:
            (candidate / "b.txt").write_bytes(b"tests weakened\n")
            return []

        with self.assertRefused("candidate-modified"):
            self.merge([patch], checks=weaken)
        self.assertEqual(read_tree(self.target), self.files)
        self.assertFalse(self.scratch.exists())

    def test_a_check_that_raises_leaves_the_target_untouched_and_the_scratch_removed(self) -> None:
        patch = self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])

        def boom(candidate: Path) -> list[str]:
            raise RuntimeError("suite crashed")

        with self.assertRaisesRegex(RuntimeError, "suite crashed"):
            self.merge([patch], checks=boom)
        self.assertEqual(read_tree(self.target), self.files)
        self.assertFalse(self.scratch.exists())

    def test_a_user_edit_made_while_the_checks_ran_is_never_overwritten(self) -> None:
        patch = self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])

        def meanwhile(candidate: Path) -> list[str]:
            (self.target / "a.txt").write_bytes(b"typed while the suite ran\n")
            return []

        with self.assertRefused("conflict", "dirty:a.txt"):
            self.merge([patch], checks=meanwhile)
        self.assertEqual((self.target / "a.txt").read_bytes(), b"typed while the suite ran\n")

    def test_the_scratch_directory_must_be_new_or_empty_and_outside_the_target(self) -> None:
        patch = self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        busy = self.tmp / "busy"
        put(busy, {"x": b"1"})
        with self.assertRefused("scratch-not-empty"):
            integrate(self.target, self.base, [patch], scratch=busy, checks=lambda c: [])
        with self.assertRefused("scratch-in-target"):
            integrate(self.target, self.base, [patch], scratch=self.target / "tmp", checks=lambda c: [])
        self.assertEqual(read_tree(busy), {"x": b"1"})  # a refusal never deletes what it did not make
        self.assertEqual(read_tree(self.target), self.files)

    def test_an_existing_empty_scratch_is_used_and_kept(self) -> None:
        self.scratch.mkdir()
        self.merge([self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])])
        self.assertTrue(self.scratch.is_dir())
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_no_patches_and_wrong_types_are_refused(self) -> None:
        with self.assertRefused("no-patches"):
            self.merge([])
        with self.assertRaises(TypeError):
            self.merge(["a.txt"])  # type: ignore[list-item]
        with self.assertRaises(TypeError):
            integrate(self.target, self.base, [self.worker("w", {"a.txt": b"A"}, ["a.txt"])], scratch=self.scratch)  # type: ignore[call-arg]

    def test_a_target_that_is_not_a_directory_is_refused(self) -> None:
        with self.assertRefused("not-a-directory"):
            integrate(self.tmp / "missing", self.base, [Patch({"a.txt": Change(base=sha(b"alpha\n"), content=b"x")})], scratch=self.scratch, checks=lambda c: [])

    def test_a_failed_write_rolls_back_every_file_and_folder_it_made(self) -> None:
        patch = self.worker("w", {"a.txt": b"ALPHA\n", "deep/er/new.txt": b"n\n", "src/d.txt": b"DELTA\n"}, ["a.txt", "deep/er/new.txt", "src/d.txt"])
        real, calls = os.replace, []

        def flaky(src, dst):  # type: ignore[no-untyped-def]
            calls.append(dst)
            if len(calls) == 3:
                raise OSError("disk full")
            return real(src, dst)

        with mock_patch("hivesos.workspace.os.replace", flaky), self.assertRefused("apply-failed"):
            self.merge([patch])
        self.assertEqual(len(calls), 3)  # the third write was the one that failed, so two had already landed
        self.assertEqual(read_tree(self.target), self.files)
        self.assertFalse((self.target / "deep").exists())
        self.assertEqual(sorted(p.name for p in self.target.iterdir()), ["a.txt", "b.txt", "src"])  # no temporary file is left behind

    def test_a_temporary_name_that_is_already_taken_is_never_overwritten_or_removed(self) -> None:
        patch = self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        taken = self.target / ".a.txt.000000000000.tmp"
        taken.write_bytes(b"somebody else's file\n")
        with mock_patch("hivesos.workspace.secrets.token_hex", lambda n: "000000000000"), self.assertRefused("apply-failed"):
            self.merge([patch])
        self.assertEqual((taken.read_bytes(), (self.target / "a.txt").read_bytes()), (b"somebody else's file\n", b"alpha\n"))

    def test_a_folder_that_someone_else_filled_is_left_alone_by_the_rollback(self) -> None:
        patch = self.worker("w", {"deep/er/new.txt": b"n\n", "src/d.txt": b"DELTA\n"}, ["deep/er/new.txt", "src/d.txt"])
        real, calls = os.replace, []

        def flaky(src, dst):  # type: ignore[no-untyped-def]
            calls.append(dst)
            if len(calls) == 2:
                (self.target / "deep" / "er" / "stranger.txt").write_bytes(b"s")
                raise OSError("disk full")
            return real(src, dst)

        with mock_patch("hivesos.workspace.os.replace", flaky), self.assertRefused("apply-failed"):
            self.merge([patch])
        self.assertEqual((self.target / "deep" / "er" / "stranger.txt").read_bytes(), b"s")
        self.assertFalse((self.target / "deep" / "er" / "new.txt").exists())

    def test_an_interrupt_in_the_middle_of_the_write_still_rolls_everything_back(self) -> None:
        patch = self.worker("w", {"a.txt": b"ALPHA\n", "deep/new.txt": b"n\n"}, ["a.txt", "deep/new.txt"])
        real, calls = os.replace, []

        def interrupted(src, dst):  # type: ignore[no-untyped-def]
            calls.append(dst)
            if len(calls) == 2:
                raise KeyboardInterrupt
            return real(src, dst)

        with mock_patch("hivesos.workspace.os.replace", interrupted), self.assertRaises(KeyboardInterrupt):
            self.merge([patch])
        self.assertEqual(read_tree(self.target), self.files)
        self.assertFalse((self.target / "deep").exists())

    @unittest.skipIf(WINDOWS, "file modes do not bind on Windows")
    def test_a_removed_file_comes_back_with_its_mode_when_a_later_write_fails(self) -> None:
        os.chmod(self.target / "a.txt", 0o750)
        base = snapshot(self.target)
        patch = Patch({"a.txt": Change(base=sha(b"alpha\n"), content=None), "b.txt": Change(base=sha(b"bravo\n"), content=b"BRAVO\n")})

        def fails(src, dst):  # type: ignore[no-untyped-def]
            raise OSError("disk full")

        with mock_patch("hivesos.workspace.os.replace", fails), self.assertRefused("apply-failed"):
            integrate(self.target, base, [patch], scratch=self.scratch, checks=lambda c: [])
        self.assertEqual(((self.target / "a.txt").read_bytes(), stat.S_IMODE((self.target / "a.txt").stat().st_mode)), (b"alpha\n", 0o750))
        self.assertEqual((self.target / "b.txt").read_bytes(), b"bravo\n")

    @unittest.skipIf(WINDOWS, "file modes do not bind on Windows")
    def test_a_replaced_file_keeps_its_mode(self) -> None:
        os.chmod(self.target / "a.txt", 0o750)
        self.merge([self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])])
        self.assertEqual(stat.S_IMODE((self.target / "a.txt").stat().st_mode), 0o750)

    def test_the_target_outside_the_patch_paths_is_never_written(self) -> None:
        writes: list[str] = []
        real = os.replace
        with mock_patch("hivesos.workspace.os.replace", lambda s, d: (writes.append(Path(d).name), real(s, d))[1]):
            self.merge([self.worker("w", {"a.txt": b"ALPHA\n"}, ["a.txt"])])
        self.assertEqual(writes, ["a.txt"])


class WriteScopeTests(unittest.TestCase):
    def test_a_scope_is_valid_for_the_store_and_stable(self) -> None:
        scope = write_scope("src/main.py")
        self.assertRegex(scope, SCOPE_RE)
        self.assertEqual(scope, write_scope("src/main.py"))
        self.assertEqual(scope, "write:" + hashlib.sha256(b"src/main.py").hexdigest()[:32])

    def test_a_scope_ignores_case_and_differs_per_path(self) -> None:
        self.assertEqual(write_scope("Src/Main.py"), write_scope("src/main.py"))
        self.assertNotEqual(write_scope("src/a.py"), write_scope("src/b.py"))

    def test_a_bad_name_has_no_scope(self) -> None:
        for bad in ("../x", "/x", "", "a\\b"):
            with self.subTest(bad), self.assertRaises(WorkspaceError):
                write_scope(bad)

    def test_scopes_are_sorted_and_unique(self) -> None:
        scopes = write_scopes(["b", "a", "A"])
        self.assertEqual(scopes, tuple(sorted({write_scope("a"), write_scope("b")})))
        many = [f"file{i}.txt" for i in range(8)]
        self.assertEqual(write_scopes(many), tuple(sorted(write_scope(m) for m in many)))
        with self.assertRaises(ValueError):
            write_scopes([])

    def test_claiming_sets_a_limit_of_one_so_the_store_serializes_the_writers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "s.db")
            try:
                scopes = claim_writes(store, ["a.txt", "b.txt"])
                self.assertEqual(scopes, write_scopes(["a.txt", "b.txt"]))
                limits = dict(store._conn.execute("SELECT scope, max_live FROM limits").fetchall())
                self.assertEqual({s: limits[s] for s in scopes}, {s: 1 for s in scopes})
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
