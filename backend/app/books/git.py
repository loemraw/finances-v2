"""The books' git repository, through git's plumbing commands only.

Those run no hooks for commits, sign nothing and convert no line endings. Every call names the
repository outright, so git never goes looking for one in a folder above.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..services.errors import ServiceUnavailableError
from .records import Snapshot

_TIMEOUT_SECONDS = 120
_REF_LOCK_SECONDS = 2
_SETTINGS = {
    "core.hooksPath": os.devnull,
    "core.quotePath": "false",
    # Everything is on disk before a commit counts, also after a power cut.
    "core.fsync": "all",
    "core.filesRefLockTimeout": str(_REF_LOCK_SECONDS * 1000),
    "i18n.commitEncoding": "UTF-8",
    "init.defaultBranch": "main",
    # Each write stores its files anew. Pack them well before that takes up real space.
    "gc.auto": "1000",
    "gc.autoDetach": "false",
}
_ENVIRONMENT = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_DEFAULT_REF_FORMAT": "files",
    "GIT_AUTHOR_NAME": "Finances",
    "GIT_AUTHOR_EMAIL": "finances@localhost",
    "GIT_COMMITTER_NAME": "Finances",
    "GIT_COMMITTER_EMAIL": "finances@localhost",
    "LC_ALL": "C",
}
_COMMITTER_RE = re.compile(r"^committer .* (\d+) ([+-])(\d\d)(\d\d)$", re.MULTILINE)


class GitError(ServiceUnavailableError):
    """A git command failed."""


@dataclass(frozen=True)
class Commit:
    id: str
    parent: str | None
    at: datetime
    message: str


def is_journal(path: str) -> bool:
    """Whether a file belongs to the books. Hidden files don't, and hledger skips them as well."""
    return path.endswith(".journal") and not any(part[0] == "." for part in path.split("/"))


def create_repository(folder: Path, private: str) -> None:
    """Give the folder a repository of its own, which is either there completely or not at all."""
    aside = folder / ".git.new"
    shutil.rmtree(aside, ignore_errors=True)
    aside.mkdir(0o700)
    _git(["init", "--quiet", "--template=", str(aside)])
    (aside / ".git" / private).mkdir(0o700)
    (aside / ".git").rename(folder / ".git")
    aside.rmdir()


class Git:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._directory = folder / ".git"

    # Reading

    def head(self) -> str | None:
        """The current commit. None in a repository without commits."""
        found = self._run("rev-parse", "--verify", "--quiet", "HEAD^{commit}", codes=(0, 1, 128))
        if found:
            return found.decode().strip()
        # Fails if this isn't a repository at all.
        self._run("rev-parse", "--git-dir")
        return None

    def complete(self) -> None:
        """Repair a repository that's half made. Does nothing to a good one."""
        self._run("init", "--quiet", "--template=")

    def files(self, tree: str) -> Snapshot:
        """The books' files in a commit or tree."""
        blobs = self._blobs(tree)
        return dict(zip(blobs, self._contents(blobs.values()), strict=True))

    def history(self) -> list[str]:
        """The ids of all commits, newest first. A merge made by hand counts as one."""
        if self.head() is None:
            return []
        return self._run("rev-list", "--first-parent", "HEAD").decode().split()

    def commits(self, ids: Sequence[str]) -> list[Commit]:
        contents = self._contents(ids)
        return [_parse_commit(id, raw) for id, raw in zip(ids, contents, strict=True)]

    def diffs(self, commits: Sequence[Commit]) -> dict[str, str]:
        """What each commit changed since its parent, as a unified diff."""
        pairs = "".join(f"{commit.id} {commit.parent or ''}".strip() + "\n" for commit in commits)
        flags = ["--no-color", "--no-ext-diff", "--no-textconv", "--text", "--no-renames"]
        output = self._run(
            "diff-tree", "--stdin", "--root", "-r", "--patch", *flags, input=pairs.encode()
        )
        diffs: dict[str, list[str]] = {commit.id: [] for commit in commits}
        current: list[str] = []
        for line in output.decode("utf-8", errors="replace").split("\n"):
            # Every line of a diff starts with a space, a sign or a word, so this can't be one.
            if line in diffs:
                current = diffs[line]
            else:
                current.append(line)
        return {id: "\n".join(lines).strip("\n") for id, lines in diffs.items()}

    def is_ancestor(self, commit: str, of: str) -> bool:
        return self._succeeds("merge-base", "--is-ancestor", commit, of)

    # Writing

    def tree(self, base: str | None, files: Snapshot, scratch: Path) -> str:
        """The tree of `base` with exactly these files as the books'. Other files stay in it."""
        index = {"GIT_INDEX_FILE": str(scratch / "index")}
        self._run("read-tree", base or "--empty", env=index)
        known = self.files(base) if base else {}
        changed = {path: content for path, content in files.items() if known.get(path) != content}
        blobs = {
            path: self._run("hash-object", "-w", "--no-filters", "--stdin", input=content)
            for path, content in changed.items()
        }
        self._change_index({path: blob.decode().strip() for path, blob in blobs.items()}, index)
        self._remove_from_index([path for path in known if path not in files], index)
        return self._run("write-tree", env=index).decode().strip()

    def commit(self, parent: str | None, files: Snapshot, message: str, scratch: Path) -> str:
        """Store a commit. It becomes part of the history with `advance`."""
        tree = self.tree(parent, files, scratch)
        parents = ["-p", parent] if parent else []
        text = message.replace("\0", "").strip() + "\n"
        return self._run("commit-tree", tree, *parents, input=text.encode()).decode().strip()

    def advance(self, commit: str, parent: str | None) -> None:
        """Make a commit the newest one, unless another one came in since `parent`."""
        update = ["update-ref", "-m", "books", "HEAD", commit, parent or "0" * len(commit)]
        try:
            self._run(*update)
        except GitError:
            if not self._remove_stale_ref_locks():
                raise
            self._run(*update)

    def update_index(self, commit: str, scratch: Path) -> None:
        """Keep `git status` clean for someone who uses git by hand. Nothing here depends on it."""
        index = self._directory / "index"
        copy = scratch / "their-index"
        if index.exists():
            shutil.copyfile(index, copy)
        env = {"GIT_INDEX_FILE": str(copy)}
        blobs = self._blobs(commit)
        listed = map(os.fsdecode, self._run("ls-files", "-z", env=env).split(b"\0"))
        self._remove_from_index([p for p in listed if is_journal(p) and p not in blobs], env)
        self._change_index(blobs, env)
        # While someone's own git command holds the index, it's theirs.
        if copy.exists() and not (self._directory / "index.lock").exists():
            copy.replace(index)

    def tidy(self) -> None:
        """Pack old versions now and then. It doesn't matter if that fails."""
        self._succeeds("gc", "--auto", "--quiet")

    # Running git

    def _contents(self, ids: Iterable[str]) -> list[bytes]:
        output = self._run("cat-file", "--batch", input="".join(f"{id}\n" for id in ids).encode())
        contents = []
        position = 0
        while position < len(output):
            line_end = output.index(b"\n", position)
            header = output[position:line_end].split()
            if len(header) != 3:
                raise GitError(f"The books' history is damaged: {header[0].decode()} is missing.")
            start = line_end + 1
            contents.append(output[start : start + int(header[2])])
            position = start + int(header[2]) + 1
        return contents

    def _blobs(self, tree: str) -> dict[str, str]:
        """The books' files in a commit or tree, each with the id of its content."""
        entries = self._run("ls-tree", "-r", "-z", tree).split(b"\0")
        split = [entry.split(b"\t", 1) for entry in entries if entry]
        blobs = {os.fsdecode(path): details.split()[2].decode() for details, path in split}
        return {path: blob for path, blob in blobs.items() if is_journal(path)}

    def _change_index(self, blobs: Mapping[str, str], env: Mapping[str, str]) -> None:
        lines = b"".join(
            b"100644 %s\t%s\0" % (blob.encode(), os.fsencode(p)) for p, blob in blobs.items()
        )
        if lines:
            self._run("update-index", "-z", "--index-info", input=lines, env=env)

    def _remove_from_index(self, paths: Sequence[str], env: Mapping[str, str]) -> None:
        if paths:
            names = b"".join(os.fsencode(path) + b"\0" for path in paths)
            self._run("update-index", "-z", "--force-remove", "--stdin", input=names, env=env)

    def _remove_stale_ref_locks(self) -> bool:
        """Remove what a git that was killed halfway left behind.

        git holds these for milliseconds, and it has just waited two seconds for them.
        """
        branch = self._run("symbolic-ref", "--quiet", "HEAD", codes=(0, 1)).decode().strip()
        removed = False
        for name in filter(None, ("HEAD", branch)):
            lock = self._directory / f"{name}.lock"
            if lock.exists() and time.time() - lock.stat().st_mtime >= _REF_LOCK_SECONDS:
                lock.unlink(missing_ok=True)
                removed = True
        return removed

    def _start(
        self, args: list[str], *, input: bytes = b"", env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        where = [f"--git-dir={self._directory}", f"--work-tree={self._folder}"]
        return _start([*where, *args], cwd=self._folder, input=input, env=env)

    def _run(
        self,
        *args: str,
        input: bytes = b"",
        env: Mapping[str, str] | None = None,
        codes: tuple[int, ...] = (0,),
    ) -> bytes:
        return _checked(self._start(list(args), input=input, env=env), codes)

    def _succeeds(self, *args: str) -> bool:
        return self._start(list(args)).returncode == 0


def _parse_commit(id: str, raw: bytes) -> Commit:
    head, _, message = raw.decode("utf-8", errors="replace").partition("\n\n")
    parent = re.search(r"^parent (\S+)$", head, re.MULTILINE)
    time_match = _COMMITTER_RE.search(head)
    if not time_match:
        raise GitError(f"The books' history is damaged: {id} has no time.")
    seconds, sign, hours, minutes = time_match.groups()
    offset = timedelta(hours=int(hours), minutes=int(minutes))
    zone = timezone(-offset if sign == "-" else offset)
    at = datetime.fromtimestamp(int(seconds), zone)
    return Commit(id, parent[1] if parent else None, at, message.strip())


def _git(args: list[str]) -> bytes:
    return _checked(_start(args), (0,))


def _checked(result: subprocess.CompletedProcess[bytes], codes: tuple[int, ...]) -> bytes:
    if result.returncode not in codes:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"git couldn't keep the books' history: {message}")
    return result.stdout


def _start(
    args: list[str],
    *,
    cwd: Path | None = None,
    input: bytes = b"",
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    settings = [part for name, value in _SETTINGS.items() for part in ("-c", f"{name}={value}")]
    # A GIT_DIR or GIT_INDEX_FILE from a surrounding git command would point somewhere else.
    outside = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    try:
        return subprocess.run(
            ["git", *settings, *args],
            cwd=cwd,
            input=input,
            capture_output=True,
            env={**outside, **_ENVIRONMENT, **(env or {})},
            umask=0o077,
            timeout=_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ServiceUnavailableError(f"git couldn't be run: {exc}") from exc
