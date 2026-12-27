"""The books' git repository, through git's plumbing commands only.

Those run no hooks for commits, sign nothing and convert no line endings. Every call names the
repository outright, so git never goes looking for one in a folder above.
"""

from __future__ import annotations

import math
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
from .hledger import without_folder
from .records import Snapshot

_TIMEOUT_SECONDS = 120
_REF_LOCK_SECONDS = 2
_LOOSE_OBJECTS = 1000
_KEPT_TREES = 6
_SETTINGS = {
    "core.hooksPath": os.devnull,
    "core.quotePath": "false",
    # Everything is on disk before a commit counts, also after a power cut.
    "core.fsync": "all",
    "core.filesRefLockTimeout": str(_REF_LOCK_SECONDS * 1000),
    "i18n.commitEncoding": "UTF-8",
    "init.defaultBranch": "main",
    # Each write stores its files anew. Pack them well before that takes up real space.
    "gc.auto": str(_LOOSE_OBJECTS),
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
# The last paragraph of a message, in the form that git calls a trailer.
_UNDOES = "Undoes"
_UNDOES_RE = re.compile(rf"\n\n{_UNDOES}: ([0-9a-f]+)$")
_COMMITTER_RE = re.compile(r"^committer .* (\d+) ([+-])(\d\d)(\d\d)$", re.MULTILINE)


class GitError(ServiceUnavailableError):
    """A git command failed."""


@dataclass(frozen=True)
class Commit:
    id: str
    parent: str | None
    at: datetime
    message: str
    undoes: str | None = None  # the change that this one took back


UNFINISHED = ".git.new"


def is_journal(path: str) -> bool:
    """Whether a file belongs to the books. Hidden files don't, and hledger skips them as well."""
    return path.endswith(".journal") and not any(part[0] == "." for part in path.split("/"))


def create_repository(folder: Path, private: str) -> None:
    """Give the folder a repository of its own, which is either there completely or not at all."""
    aside = folder / UNFINISHED
    shutil.rmtree(aside, ignore_errors=True)
    aside.mkdir(0o700)
    _checked(_start(["init", "--quiet", "--template=", str(aside)]), (0,), folder)
    (aside / ".git" / private).mkdir(0o700)
    (aside / ".git").rename(folder / ".git")
    # `Store` removes it as well, after a kill just before this.
    shutil.rmtree(aside, ignore_errors=True)


class Git:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._directory = folder / ".git"
        # What a commit or tree holds never changes, so the last few needn't be read again.
        self._blobs: dict[str, dict[str, str]] = {}
        self._files: dict[str, Snapshot] = {}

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
        if tree not in self._files:
            blobs = self._blobs_of(tree)
            contents = dict(zip(blobs, self._contents(blobs.values()), strict=True))
            _remember(self._files, tree, contents)
        return self._files[tree]

    def read(self, tree: str) -> Snapshot:
        """The same without keeping it. Unlike the rest, any thread can use this at any time."""
        blobs = self._list_blobs(tree)
        return dict(zip(blobs, self._contents(blobs.values()), strict=True))

    def last_before(self, moment: datetime) -> str | None:
        """The newest commit from before then."""
        seconds = math.ceil(moment.timestamp()) - 1
        found = self._run(
            *("rev-list", "--first-parent", "--max-count=1", f"--min-age={seconds}", "HEAD"),
            codes=(0, 128),
        )
        return found.decode().strip() or None

    def history(self) -> dict[str, str | None]:
        """The ids of all commits, newest first, each with the one it took back, if any.

        A merge made by hand counts as one.
        """
        undoes = f"%(trailers:key={_UNDOES},valueonly,separator=%x20)"
        # Fails if there are no commits, just like `head` finds none.
        found = self._run(
            *("rev-list", "--first-parent", "--no-commit-header", f"--format=%H {undoes}", "HEAD"),
            codes=(0, 128),
        )
        lines = (line.split() for line in found.decode().splitlines())
        return {id: next(iter(others), None) for id, *others in lines}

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
        blobs = self._store_blobs(changed, scratch)
        self._change_index(blobs, [path for path in known if path not in files], index)
        tree = self._run("write-tree", env=index).decode().strip()
        unchanged = self._blobs_of(base) if base else {}
        _remember(self._blobs, tree, {path: blobs.get(path) or unchanged[path] for path in files})
        return tree

    def commit(
        self,
        parent: str | None,
        files: Snapshot,
        message: str,
        scratch: Path,
        *,
        undoes: str | None = None,
    ) -> str:
        """Store a commit. It becomes part of the history with `advance`."""
        tree = self.tree(parent, files, scratch)
        parents = ["-p", parent] if parent else []
        text = message.replace("\0", "").strip() + "\n"
        if undoes:
            text += f"\n{_UNDOES}: {undoes}\n"
        commit = self._run("commit-tree", tree, *parents, input=text.encode()).decode().strip()
        _remember(self._blobs, commit, self._blobs[tree])
        _remember(self._files, commit, dict(files))
        return commit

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
        blobs = self._blobs_of(commit)
        env = {"GIT_INDEX_FILE": str(copy)}
        # An earlier update may have been skipped, so the last commit doesn't tell what's in it.
        listed = map(os.fsdecode, self._run("ls-files", "-z", env=env).split(b"\0"))
        gone = [path for path in listed if is_journal(path) and path not in blobs]
        self._change_index(blobs, gone, env)
        # While someone's own git command holds the index, it's theirs.
        if copy.exists() and not (self._directory / "index.lock").exists():
            copy.replace(index)

    def tidy(self) -> None:
        """Pack old versions now and then. It doesn't matter if that fails."""
        # git estimates the number of objects from this folder as well. Asking it costs a process.
        sample = self._directory / "objects" / "17"
        if sample.is_dir() and len(os.listdir(sample)) > _LOOSE_OBJECTS // 256:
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

    def _blobs_of(self, tree: str) -> dict[str, str]:
        """The books' files in a commit or tree, each with the id of its content."""
        if tree not in self._blobs:
            _remember(self._blobs, tree, self._list_blobs(tree))
        return self._blobs[tree]

    def _list_blobs(self, tree: str) -> dict[str, str]:
        entries = self._run("ls-tree", "-r", "-z", tree).split(b"\0")
        split = [entry.split(b"\t", 1) for entry in entries if entry]
        blobs = {os.fsdecode(path): details.split()[2].decode() for details, path in split}
        return {path: blob for path, blob in blobs.items() if is_journal(path)}

    def _store_blobs(self, files: Snapshot, scratch: Path) -> dict[str, str]:
        if not files:
            return {}
        paths = [scratch / f"blob-{number}" for number in range(len(files))]
        for path, content in zip(paths, files.values(), strict=True):
            path.write_bytes(content)
        names = b"".join(os.fsencode(path) + b"\n" for path in paths)
        blobs = self._run("hash-object", "-w", "--no-filters", "--stdin-paths", input=names)
        return dict(zip(files, blobs.decode().split(), strict=True))

    def _change_index(
        self, blobs: Mapping[str, str], gone: Sequence[str], env: Mapping[str, str]
    ) -> None:
        if blobs:
            lines = b"".join(
                b"100644 %s\t%s\0" % (blob.encode(), os.fsencode(p)) for p, blob in blobs.items()
            )
            self._run("update-index", "-z", "--index-info", input=lines, env=env)
        if gone:
            names = b"".join(os.fsencode(path) + b"\0" for path in gone)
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
        return _checked(self._start(list(args), input=input, env=env), codes, self._folder)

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
    message = message.strip()
    undoes = _UNDOES_RE.search(message)
    return Commit(
        id=id,
        parent=parent[1] if parent else None,
        at=at,
        message=message[: undoes.start()] if undoes else message,
        undoes=undoes[1] if undoes else None,
    )


def _remember[T](kept: dict[str, T], id: str, value: T) -> None:
    kept[id] = value
    while len(kept) > _KEPT_TREES:
        kept.pop(next(iter(kept)))


def _checked(
    result: subprocess.CompletedProcess[bytes], codes: tuple[int, ...], folder: Path
) -> bytes:
    if result.returncode not in codes:
        message = without_folder(result.stderr.decode("utf-8", errors="replace").strip(), folder)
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
    except OSError as exc:
        raise ServiceUnavailableError(f"git couldn't be run: {exc.strerror}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ServiceUnavailableError("git took too long and was stopped.") from exc
