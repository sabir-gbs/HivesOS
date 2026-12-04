# SPDX-License-Identifier: AGPL-3.0-or-later
"""Isolation in the product's own code: HIVESOS.md section 4.1 items 4 and 5, runtime evals RT-17 and RT-26 (d).

Path rules are tested for both platforms on any host, because the lexical judge takes the platform as an argument. Tests that need a symlink, a
named pipe or file modes skip where the platform or the account cannot make one.
"""
import hashlib
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hivesos import isolation
from hivesos.isolation import (INSIDE, OTHER_FORM, OUTSIDE, Finding, IsolationError, contains, judge, resolve_inside, scan_directory, stage)

SECRET = "s3cret-value-0123456789"
ENV = {"SERVICE_API_KEY": SECRET}
WIN, POSIX = True, False


def pem() -> str:
    return "-----BEGIN " + "PRIVATE KEY-----\nAAAA\n-----END " + "PRIVATE KEY-----\n"


class JudgeTests(unittest.TestCase):
    def test_posix_inside_outside_and_the_root_itself(self) -> None:
        for path in ("a/b", "a", "./a/../b", "a//b", "a/b/", "", ".", "/work/a", "/work", "/work/"):
            self.assertEqual(judge("/work", path, windows=POSIX), INSIDE, path)
        for path in ("/other/a", "/", "/workshop", "/work/../x", "../x", "a/../../x", "/work/a/../../x"):
            self.assertEqual(judge("/work", path, windows=POSIX), OUTSIDE, path)

    def test_a_sibling_that_shares_a_prefix_is_outside_because_components_are_compared(self) -> None:
        self.assertEqual(judge("/work", "/work2/a", windows=POSIX), OUTSIDE)
        self.assertEqual(judge("/work", "/workA", windows=POSIX), OUTSIDE)
        self.assertEqual(judge("C:\\work", "C:\\work2\\a", windows=WIN), OUTSIDE)

    def test_posix_case_is_significant(self) -> None:
        self.assertEqual(judge("/work", "/Work/a", windows=POSIX), OUTSIDE)
        self.assertEqual(judge("/work", "/WORK", windows=POSIX), OUTSIDE)

    def test_windows_case_and_separators_do_not_matter(self) -> None:
        for path in ("C:\\work\\a", "c:/WORK/a", "C:/work\\a/b", "C:\\Work", "a\\b", "a/b", ".\\a\\..\\b", "c:\\work\\"):
            self.assertEqual(judge("C:\\work", path, windows=WIN), INSIDE, path)
        for path in ("D:\\work\\a", "C:\\", "C:\\other", "C:\\work\\..\\x", "..\\x", "C:\\worker"):
            self.assertEqual(judge("C:\\work", path, windows=WIN), OUTSIDE, path)

    def test_a_windows_name_that_ends_in_a_dot_or_a_space_is_refused_but_dot_and_dotdot_are_not_names(self) -> None:
        for path in ("a.", "a ", "sub\\b.", "...", "C:\\work\\x ", "x\\y.\\z"):
            self.assertEqual(judge("C:\\work", path, windows=WIN), OUTSIDE, path)
        for path in (".\\a", "a\\..\\b", "a.b", ".hidden"):
            self.assertEqual(judge("C:\\work", path, windows=WIN), INSIDE, path)
        self.assertEqual(judge("/work", "a.", windows=POSIX), INSIDE)  # a POSIX name may end in a dot

    def test_a_windows_drive_relative_path_cannot_be_shown_inside(self) -> None:
        self.assertEqual(judge("C:\\work", "C:x", windows=WIN), OUTSIDE)
        self.assertEqual(judge("C:\\work", "c:..\\work\\x", windows=WIN), OUTSIDE)

    def test_windows_unc_roots_compare_by_server_and_share(self) -> None:
        root = "\\\\srv\\share\\work"
        self.assertEqual(judge(root, "\\\\SRV\\Share\\work\\a", windows=WIN), INSIDE)
        self.assertEqual(judge(root, "//srv/share/work/a", windows=WIN), INSIDE)
        self.assertEqual(judge(root, "\\\\srv\\other\\work\\a", windows=WIN), OUTSIDE)
        self.assertEqual(judge(root, "\\\\srv\\share\\work\\..\\x", windows=WIN), OUTSIDE)
        self.assertEqual(judge(root, "C:\\work\\a", windows=WIN), OUTSIDE)

    def test_a_path_in_the_other_platforms_form_is_refused_as_such(self) -> None:
        for path in ("C:\\x", "c:\\work\\a", "\\\\srv\\share\\a", "C:x", "z:/a"):
            self.assertEqual(judge("/work", path, windows=POSIX), OTHER_FORM, path)
        for path in ("/work/a", "/x", "\\x"):  # rooted with no drive: relative to whatever drive is current, so not a path to trust
            self.assertEqual(judge("C:\\work", path, windows=WIN), OTHER_FORM, path)

    def test_only_a_text_path_is_judged_and_the_root_must_be_absolute(self) -> None:
        for bad in (None, 5, b"/work/a", ["a"]):
            with self.subTest(bad), self.assertRaises(IsolationError):
                judge("/work", bad, windows=POSIX)  # type: ignore[arg-type]
        for root in ("work", "work/sub", "./work", ""):
            with self.subTest(root), self.assertRaises(IsolationError):
                judge(root, "a", windows=POSIX)
        for root in ("work", "", "C:work", "C:", "\\x"):
            with self.subTest(root), self.assertRaises(IsolationError):
                judge(root, "a", windows=WIN)

    def test_a_root_with_dots_in_it_is_normalised_and_the_filesystem_root_contains_everything(self) -> None:
        self.assertEqual(judge("/x/../work", "/work/a", windows=POSIX), INSIDE)
        self.assertEqual(judge("/x/../work", "/x/a", windows=POSIX), OUTSIDE)
        self.assertEqual(judge("C:\\x\\..\\work", "c:\\WORK\\a", windows=WIN), INSIDE)
        self.assertEqual(judge("/", "/a/b", windows=POSIX), INSIDE)
        self.assertEqual(judge("/", "a", windows=POSIX), INSIDE)
        self.assertEqual(judge("C:\\", "c:\\a\\b", windows=WIN), INSIDE)
        self.assertEqual(judge("C:\\", "d:\\a", windows=WIN), OUTSIDE)

    def test_a_path_with_a_nul_byte_is_refused(self) -> None:
        with self.assertRaises(IsolationError):
            judge("/work", "a\0b", windows=POSIX)

    def test_contains_is_judge_equal_inside(self) -> None:
        self.assertTrue(contains("/work", "a", windows=POSIX))
        self.assertFalse(contains("/work", "../a", windows=POSIX))
        self.assertFalse(contains("/work", "C:\\a", windows=POSIX))


class LinkTests(unittest.TestCase):
    def entry(self, *, symlink: bool = False, attributes: int | None = 0, error: bool = False):  # type: ignore[no-untyped-def]
        def stat_(follow_symlinks: bool = True):  # type: ignore[no-untyped-def]
            assert follow_symlinks is False, "a link must be examined, never followed"
            if error:
                raise OSError("denied")
            return SimpleNamespace() if attributes is None else SimpleNamespace(st_file_attributes=attributes)
        return SimpleNamespace(is_symlink=lambda: symlink, stat=stat_)

    def test_a_symlink_a_reparse_point_and_what_cannot_be_examined_are_links(self) -> None:
        self.assertTrue(isolation._is_link(self.entry(symlink=True)))
        self.assertTrue(isolation._is_link(self.entry(attributes=0x400)))
        self.assertTrue(isolation._is_link(self.entry(attributes=0x410)))  # a directory that is also a junction
        self.assertTrue(isolation._is_link(self.entry(error=True)))

    def test_a_plain_entry_is_not_a_link_with_or_without_windows_attributes(self) -> None:
        self.assertFalse(isolation._is_link(self.entry(attributes=0)))
        self.assertFalse(isolation._is_link(self.entry(attributes=0x20)))
        self.assertFalse(isolation._is_link(self.entry(attributes=None)))  # POSIX has no file attributes


def can_symlink(tmp: Path) -> bool:
    probe = tmp / "probe-target"
    probe.write_text("x", encoding="utf-8")
    try:
        os.symlink(probe, tmp / "probe-link")
    except (OSError, NotImplementedError):
        return False
    return True


class ResolveInsideTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / "root"
        self.root.mkdir()

    def test_a_path_inside_resolves_whether_or_not_it_exists_yet(self) -> None:
        (self.root / "a.txt").write_text("x", encoding="utf-8")
        self.assertEqual(resolve_inside(self.root, "a.txt"), self.root / "a.txt")
        self.assertEqual(resolve_inside(self.root, "new/dir/b.txt"), self.root / "new" / "dir" / "b.txt")

    def test_an_escape_by_dotdot_or_an_absolute_path_is_refused(self) -> None:
        for bad in ("../x", "a/../../x", str(self.tmp / "elsewhere")):
            with self.subTest(bad), self.assertRaises(IsolationError):
                resolve_inside(self.root, bad)

    def test_a_symlink_that_leads_outside_is_refused_and_one_that_stays_inside_is_not(self) -> None:
        if not can_symlink(self.tmp):
            self.skipTest("this account cannot make symlinks")
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("x", encoding="utf-8")
        os.symlink(outside, self.root / "link")
        with self.assertRaises(IsolationError):
            resolve_inside(self.root, "link/secret.txt")
        (self.root / "real").mkdir()
        os.symlink(self.root / "real", self.root / "alias")
        self.assertEqual(resolve_inside(self.root, "alias/f"), self.root / "real" / "f")

    def test_the_root_must_exist_as_a_directory(self) -> None:
        with self.assertRaises(IsolationError):
            resolve_inside(self.tmp / "nope", "a")
        (self.tmp / "file").write_text("x", encoding="utf-8")
        with self.assertRaises(IsolationError):
            resolve_inside(self.tmp / "file", "a")

    def test_a_root_given_through_a_symlink_is_judged_by_where_it_really_is(self) -> None:
        if not can_symlink(self.tmp):
            self.skipTest("this account cannot make symlinks")
        os.symlink(self.root, self.tmp / "via")
        self.assertEqual(resolve_inside(self.tmp / "via", "a.txt"), self.root / "a.txt")


class ScanTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.dir = self.tmp / "d"
        self.dir.mkdir()

    def write(self, name: str, data: bytes) -> None:
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def test_a_clean_tree_has_no_findings_and_an_empty_one_too(self) -> None:
        self.assertEqual(scan_directory(self.dir, ENV), [])
        self.write("a.txt", b"nothing here")
        self.write("sub/b.txt", b"nor here")
        self.assertEqual(scan_directory(self.dir, ENV), [])

    def test_a_secret_is_named_by_file_and_kind_and_the_value_is_never_returned(self) -> None:
        self.write("a.txt", f"token {SECRET} end".encode())
        self.write("sub/key.pem", pem().encode())
        found = scan_directory(self.dir, ENV)
        self.assertEqual(found, [Finding("a.txt", "env:SERVICE_API_KEY"), Finding("sub/key.pem", "private-key-block")])
        self.assertNotIn(SECRET, repr(found))

    def test_a_secret_in_a_file_that_is_not_text_is_still_found(self) -> None:
        self.write("blob.bin", b"\xff\xfe\x00" + SECRET.encode() + b"\x00\x80")
        self.assertEqual(scan_directory(self.dir, ENV), [Finding("blob.bin", "env:SERVICE_API_KEY")])

    def test_findings_are_sorted_whatever_order_the_platform_lists_them_in(self) -> None:
        self.write("a.txt", SECRET.encode())
        self.write("b.txt", SECRET.encode())
        odd = [("b.txt", "file", self.dir / "b.txt"), ("a.txt", "file", self.dir / "a.txt")]
        with patch.object(isolation, "_walk", lambda root: iter(odd)):
            self.assertEqual([f.path for f in scan_directory(self.dir, ENV)], ["a.txt", "b.txt"])

    def test_a_file_with_two_kinds_of_secret_reports_both(self) -> None:
        self.write("both.txt", f"{SECRET}\n{pem()}".encode())
        self.assertEqual(scan_directory(self.dir, ENV), [Finding("both.txt", "env:SERVICE_API_KEY"), Finding("both.txt", "private-key-block")])

    def test_bytes_that_are_not_text_do_not_join_up_into_a_secret(self) -> None:
        self.write("a.bin", b"s3cret-val\xffue-0123456789")  # dropping the bad byte would spell the secret; it must not
        self.assertEqual(scan_directory(self.dir, ENV), [])

    def test_a_directory_that_is_a_symlink_is_not_scanned(self) -> None:
        if not can_symlink(self.tmp):
            self.skipTest("this account cannot make symlinks")
        os.symlink(self.dir, self.tmp / "via")
        with self.assertRaises(IsolationError):
            scan_directory(self.tmp / "via", ENV)

    def test_findings_come_in_path_order(self) -> None:
        for name in ("z.txt", "a/b.txt", "m.txt"):
            self.write(name, SECRET.encode())
        self.assertEqual([f.path for f in scan_directory(self.dir, ENV)], ["a/b.txt", "m.txt", "z.txt"])

    def test_a_symlink_is_a_finding_and_is_never_followed(self) -> None:
        if not can_symlink(self.tmp):
            self.skipTest("this account cannot make symlinks")
        (self.tmp / "target.txt").write_text(SECRET, encoding="utf-8")
        os.symlink(self.tmp / "target.txt", self.dir / "link.txt")
        os.symlink(self.tmp, self.dir / "dirlink")
        self.assertEqual(scan_directory(self.dir, ENV), [Finding("dirlink", "symlink"), Finding("link.txt", "symlink")])

    def test_a_named_pipe_is_a_finding_and_is_not_opened(self) -> None:
        if not hasattr(os, "mkfifo"):
            self.skipTest("no named pipes here")
        os.mkfifo(self.dir / "pipe")
        self.assertEqual(scan_directory(self.dir, ENV), [Finding("pipe", "special-file")])

    def test_a_directory_that_is_not_there_is_an_error_not_a_clean_scan(self) -> None:
        with self.assertRaises(IsolationError):
            scan_directory(self.tmp / "nope", ENV)
        (self.tmp / "file").write_text("x", encoding="utf-8")
        with self.assertRaises(IsolationError):
            scan_directory(self.tmp / "file", ENV)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs file modes that bind this account")
    def test_a_folder_that_cannot_be_listed_is_a_finding_not_a_pass(self) -> None:
        self.write("sub/a.txt", SECRET.encode())
        (self.dir / "sub").chmod(0)
        self.addCleanup(lambda: (self.dir / "sub").chmod(stat.S_IRWXU))
        self.assertEqual(scan_directory(self.dir, ENV), [Finding("sub", "unreadable")])

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs file modes that bind this account")
    def test_a_file_that_cannot_be_read_is_a_finding_not_a_pass(self) -> None:
        self.write("locked.txt", SECRET.encode())
        (self.dir / "locked.txt").chmod(0)
        self.addCleanup(lambda: (self.dir / "locked.txt").chmod(stat.S_IRUSR | stat.S_IWUSR))
        self.assertEqual(scan_directory(self.dir, ENV), [Finding("locked.txt", "unreadable")])


class StageTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.src = self.tmp / "src"
        self.src.mkdir()
        self.dest = self.tmp / "scratch" / "stage"

    def stage(self, entries, dest, env, **kw):  # type: ignore[no-untyped-def]
        """isolation.stage with marker names that nothing above the system temp folder can match, so these tests do not depend on the host.
        The tests of the default names call isolation.stage themselves and only ever expect a refusal."""
        kw.setdefault("repo_markers", ("zz-no-such-repo-marker",))
        kw.setdefault("forbidden_above", ("zz-no-such-file.md",))
        return isolation.stage(entries, dest, env, **kw)

    def source(self, name: str, data: bytes) -> Path:
        p = self.src / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def refused(self, entries, reason: str, **kw) -> None:  # type: ignore[no-untyped-def]
        with self.assertRaises(IsolationError) as caught:
            self.stage(entries, self.dest, ENV, **kw)
        self.assertEqual(caught.exception.reason, reason)
        self.assertFalse(self.dest.exists() and any(self.dest.iterdir()), "a refused stage must leave nothing behind")

    def test_files_are_copied_byte_for_byte_with_a_manifest_of_their_hashes(self) -> None:
        crlf = b"line one\r\nline two\r\n"
        odd = b"\xff\xfe not utf-8 \x00"
        a, b = self.source("a.txt", crlf), self.source("sub/b.bin", odd)
        staged = self.stage([(a, "a.txt"), (b, "docs/b.bin")], self.dest, ENV)
        self.assertEqual((self.dest / "a.txt").read_bytes(), crlf)
        self.assertEqual((self.dest / "docs" / "b.bin").read_bytes(), odd)
        self.assertEqual(dict(staged.manifest), {"a.txt": hashlib.sha256(crlf).hexdigest(), "docs/b.bin": hashlib.sha256(odd).hexdigest()})
        self.assertEqual(staged.root, self.dest)
        self.assertEqual(scan_directory(self.dest, ENV), [])
        self.assertEqual(self.src.joinpath("a.txt").read_bytes(), crlf)  # the source is not touched

    def test_an_existing_empty_directory_is_accepted_and_a_used_one_is_not(self) -> None:
        self.dest.mkdir(parents=True)
        self.stage([(self.source("a.txt", b"x"), "a.txt")], self.dest, ENV)
        with self.assertRaises(IsolationError) as caught:
            self.stage([(self.source("b.txt", b"y"), "b.txt")], self.dest, ENV)
        self.assertEqual(caught.exception.reason, "dest-not-empty")
        self.assertEqual(sorted(p.name for p in self.dest.iterdir()), ["a.txt"])

    def test_a_secret_refuses_the_whole_stage_and_names_the_entry_not_the_value(self) -> None:
        good, bad = self.source("good.txt", b"fine"), self.source("bad.txt", f"x {SECRET} y".encode())
        with self.assertRaises(IsolationError) as caught:
            self.stage([(good, "good.txt"), (bad, "bad.txt")], self.dest, ENV)
        self.assertEqual((caught.exception.reason, caught.exception.detail), ("secret:env:SERVICE_API_KEY", "bad.txt"))
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertFalse(self.dest.exists() and any(self.dest.iterdir()))

    def test_a_secret_in_a_name_refuses_the_stage_without_printing_it(self) -> None:
        f = self.source("a.txt", b"x")
        for name in (f"{SECRET}.txt", f"/{SECRET}"):  # the second would also be a bad name: the secret is judged first
            with self.assertRaises(IsolationError) as caught:
                self.stage([(f, name)], self.dest, ENV)
            self.assertEqual((caught.exception.reason, caught.exception.detail), ("secret:env:SERVICE_API_KEY", ""))
            self.assertNotIn(SECRET, str(caught.exception))

    def test_a_bad_name_is_named_in_the_refusal_unless_it_cannot_be_shown_safely(self) -> None:
        f = self.source("a.txt", b"x")
        with self.assertRaises(IsolationError) as caught:
            self.stage([(f, "../up")], self.dest, ENV)
        self.assertEqual((caught.exception.reason, caught.exception.detail), ("bad-name", "../up"))
        with self.assertRaises(IsolationError) as caught:
            self.stage([(f, "x\0y")], self.dest, ENV)
        self.assertEqual((caught.exception.reason, caught.exception.detail), ("bad-name", ""))
        with self.assertRaises(IsolationError) as caught:
            self.stage([(f, 5)], self.dest, ENV)  # type: ignore[list-item]
        self.assertEqual((caught.exception.reason, caught.exception.detail), ("bad-name", ""))

    def test_a_private_key_block_refuses_the_stage(self) -> None:
        self.refused([(self.source("k.pem", pem().encode()), "k.pem")], "secret:private-key-block")

    def test_a_source_that_is_a_symlink_or_missing_or_a_directory_is_refused(self) -> None:
        self.refused([(self.src / "missing.txt", "m.txt")], "source-not-a-file")
        self.refused([(self.src, "d")], "source-not-a-file")
        if can_symlink(self.tmp):
            real = self.source("real.txt", b"x")
            os.symlink(real, self.src / "link.txt")
            self.refused([(self.src / "link.txt", "l.txt")], "source-symlink")

    def test_a_name_that_is_not_a_plain_relative_path_is_refused(self) -> None:
        f = self.source("a.txt", b"x")
        for name in ("", "/abs", "../up", "a/../../up", "C:\\x", "C:x", "C:/x", "a\\b", "a//", ".", "..", "a/./b/../..", "x\0y", "a.", "a ", "dir./f", "dir /f"):
            with self.subTest(name):
                self.refused([(f, name)], "bad-name")

    def test_dest_that_is_a_file_or_a_link_is_refused(self) -> None:
        (self.tmp / "scratch").mkdir()
        self.dest.write_text("a file", encoding="utf-8")
        with self.assertRaises(IsolationError) as caught:
            self.stage([(self.source("a.txt", b"x"), "a.txt")], self.dest, ENV)
        self.assertEqual(caught.exception.reason, "dest-not-empty")
        self.dest.unlink()
        if can_symlink(self.tmp):
            (self.tmp / "empty").mkdir()
            os.symlink(self.tmp / "empty", self.dest)
            with self.assertRaises(IsolationError) as caught:
                self.stage([(self.source("a.txt", b"x"), "a.txt")], self.dest, ENV)
            self.assertEqual(caught.exception.reason, "dest-not-empty")
            self.assertEqual(list((self.tmp / "empty").iterdir()), [])

    def test_two_names_that_differ_only_by_case_are_refused_because_one_platform_would_merge_them(self) -> None:
        self.refused([(self.source("a.txt", b"1"), "A.txt"), (self.source("b.txt", b"2"), "a.txt")], "duplicate-name")
        self.refused([(self.source("c.txt", b"1"), "same.txt"), (self.source("d.txt", b"2"), "same.txt")], "duplicate-name")

    def test_nothing_to_stage_is_an_error(self) -> None:
        self.refused([], "no-entries")

    def test_a_destination_inside_a_git_repository_is_refused(self) -> None:
        (self.tmp / "scratch").mkdir()
        (self.tmp / "scratch" / ".git").mkdir()
        self.refused([(self.source("a.txt", b"x"), "a.txt")], "dest-in-repo", repo_markers=isolation.REPO_MARKERS)

    def test_a_destination_below_an_instruction_file_is_refused_by_name(self) -> None:
        (self.tmp / "scratch").mkdir()
        for name in ("CLAUDE.md", "AGENTS.md", "AGENTS.override.md"):
            (self.tmp / "scratch" / name).write_text("rules", encoding="utf-8")
            self.refused([(self.source("a.txt", b"x"), "a.txt")], f"instruction-file-above:{name}", forbidden_above=isolation.INSTRUCTION_FILES)
            (self.tmp / "scratch" / name).unlink()
        self.stage([(self.source("a.txt", b"x"), "a.txt")], self.dest, ENV)  # with none of them above, it goes

    def test_a_marker_any_number_of_levels_above_counts(self) -> None:
        (self.tmp / "scratch" / "deeper").mkdir(parents=True)
        (self.tmp / "scratch" / "AGENTS.md").write_text("rules", encoding="utf-8")
        with self.assertRaises(IsolationError) as caught:
            isolation.stage([(self.source("a.txt", b"x"), "a.txt")], self.tmp / "scratch" / "deeper" / "stage", ENV, repo_markers=())
        self.assertEqual(caught.exception.reason, "instruction-file-above:AGENTS.md")

    def test_a_destination_reached_through_a_symlink_into_a_repository_is_judged_by_where_it_really_is(self) -> None:
        if not can_symlink(self.tmp):
            self.skipTest("this account cannot make symlinks")
        (self.tmp / "repo" / ".git").mkdir(parents=True)
        (self.tmp / "repo" / "inner").mkdir()
        os.symlink(self.tmp / "repo" / "inner", self.tmp / "innocent")  # its own folder has no marker, the real folder above it does
        with self.assertRaises(IsolationError) as caught:
            isolation.stage([(self.source("a.txt", b"x"), "a.txt")], self.tmp / "innocent" / "stage", ENV)
        self.assertEqual(caught.exception.reason, "dest-in-repo")

    def test_a_secret_is_never_written_to_disk_even_for_a_moment(self) -> None:
        bad, key = self.source("bad.txt", SECRET.encode()), self.source("k.pem", pem().encode())
        with patch("pathlib.Path.write_bytes", autospec=True) as spy:
            with self.assertRaises(IsolationError):
                self.stage([(bad, "bad.txt")], self.dest, ENV)
            with self.assertRaises(IsolationError):
                self.stage([(key, "k.pem")], self.dest, {})
        self.assertEqual(spy.call_args_list, [])

    def test_a_failure_after_the_write_removes_what_was_made_and_a_destination_that_existed_stays(self) -> None:
        entries = [(self.source("a.txt", b"x"), "one/two/a.txt"), (self.source("b.txt", b"y"), "b.txt")]
        with patch.object(isolation, "scan_directory", lambda d, e: [Finding("b.txt", "env:LATE")]):
            with self.assertRaises(IsolationError) as caught:
                self.stage(entries, self.dest, ENV)
        self.assertEqual((caught.exception.reason, caught.exception.detail), ("secret:env:LATE", "b.txt"))
        self.assertFalse(self.dest.exists())  # the destination and every folder that stage made are gone
        self.dest.mkdir(parents=True)
        with patch.object(isolation, "scan_directory", lambda d, e: [Finding("one", "symlink")]):
            with self.assertRaises(IsolationError) as caught:
                self.stage(entries, self.dest, ENV)
        self.assertEqual((caught.exception.reason, caught.exception.detail), ("symlink", "one"))
        self.assertEqual(list(self.dest.iterdir()), [])  # the folder the caller made is left, empty

    def test_the_final_scan_is_what_catches_a_secret_that_appeared_after_the_checks(self) -> None:
        real_scan = isolation.scan_directory
        calls: list[Path] = []

        def scan(directory, env):  # type: ignore[no-untyped-def]
            calls.append(Path(directory))
            return real_scan(directory, env)

        with patch.object(isolation, "scan_directory", scan):
            self.stage([(self.source("a.txt", b"x"), "a.txt")], self.dest, ENV)
        self.assertEqual(calls, [self.dest])

    def test_modes_are_left_alone_on_windows(self) -> None:
        with patch.object(isolation, "WINDOWS", True), patch("os.chmod") as chmod:
            self.stage([(self.source("a.txt", b"x"), "a.txt")], self.dest, ENV)
        chmod.assert_not_called()

    def test_the_default_names_are_the_ones_documented(self) -> None:
        self.assertEqual((isolation.INSTRUCTION_FILES, isolation.REPO_MARKERS), (("CLAUDE.md", "AGENTS.md", "AGENTS.override.md"), (".git",)))

    def test_the_repository_marker_names_can_be_replaced(self) -> None:
        (self.tmp / "scratch").mkdir()
        (self.tmp / "scratch" / "MARK").write_text("x", encoding="utf-8")
        self.refused([(self.source("a.txt", b"x"), "a.txt")], "dest-in-repo", repo_markers=("MARK",))

    def test_the_names_to_keep_out_can_be_replaced(self) -> None:
        (self.tmp / "scratch").mkdir()
        (self.tmp / "scratch" / "RULES.md").write_text("x", encoding="utf-8")
        self.refused([(self.source("a.txt", b"x"), "a.txt")], "instruction-file-above:RULES.md", forbidden_above=("RULES.md",))

    @unittest.skipIf(os.name == "nt", "file modes do not bind on Windows")
    def test_staged_files_and_folders_are_private_to_the_owner(self) -> None:
        staged = self.stage([(self.source("a.txt", b"x"), "d/a.txt")], self.dest, ENV)
        self.assertEqual(stat.S_IMODE((self.dest / "d" / "a.txt").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.dest / "d").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(staged.root.stat().st_mode), 0o700)

    def test_verify_reports_what_an_auditor_changed_added_or_removed(self) -> None:
        staged = self.stage([(self.source("a.txt", b"one"), "a.txt"), (self.source("b.txt", b"two"), "b.txt")], self.dest, ENV)
        self.assertEqual(staged.verify(), [])
        (self.dest / "a.txt").write_bytes(b"edited")
        (self.dest / "new.txt").write_bytes(b"added")
        (self.dest / "b.txt").unlink()
        self.assertEqual(staged.verify(), ["a.txt", "b.txt", "new.txt"])

    def test_verify_reports_an_added_file_it_cannot_read(self) -> None:
        staged = self.stage([(self.source("a.txt", b"one"), "a.txt")], self.dest, ENV)
        (self.dest / "new.txt").write_bytes(b"added")
        real = Path.read_bytes

        def read(path: Path) -> bytes:
            if path.name == "new.txt":
                raise PermissionError("denied")
            return real(path)

        with patch.object(Path, "read_bytes", read):  # audit finding M-15
            self.assertEqual(staged.verify(), ["new.txt"])

    def test_verify_lists_names_in_order_however_many_changed(self) -> None:
        names = [f"f{i:02d}.txt" for i in range(12)]
        staged = self.stage([(self.source(n, b"one"), n) for n in names], self.dest, ENV)
        for n in reversed(names):
            (self.dest / n).write_bytes(b"two")
        self.assertEqual(staged.verify(), names)

    def test_verify_notices_a_symlink_added_and_a_file_rewritten_to_the_same_length(self) -> None:
        staged = self.stage([(self.source("a.txt", b"one"), "a.txt")], self.dest, ENV)
        (self.dest / "a.txt").write_bytes(b"two")
        self.assertEqual(staged.verify(), ["a.txt"])
        (self.dest / "a.txt").write_bytes(b"one")
        if can_symlink(self.tmp):
            os.symlink(self.src, self.dest / "escape")
            self.assertEqual(staged.verify(), ["escape"])

    def test_the_manifest_cannot_be_edited_through_the_staged_record(self) -> None:
        staged = self.stage([(self.source("a.txt", b"one"), "a.txt")], self.dest, ENV)
        with self.assertRaises((TypeError, AttributeError)):
            staged.manifest["x"] = "y"  # type: ignore[index]
        with self.assertRaises((AttributeError, TypeError)):
            staged.root = self.tmp  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()
