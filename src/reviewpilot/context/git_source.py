import os
import subprocess
from functools import lru_cache
from pathlib import Path

from reviewpilot.context.source import Blob, FileChange, SourceError


class GitSource:
    """Read local commit objects; no checkout, repository hooks, or network access."""

    def __init__(self, repository: Path, base: str, head: str, *, page_size: int = 100):
        if page_size < 1:
            raise ValueError("page_size must be positive")
        self.repository = repository.resolve()
        self.page_size = page_size
        self.base = self._commit(base)
        self.head = self._commit(head)
        self.merge_base = self._git("merge-base", self.base, self.head).decode().strip()
        self._tree = lru_cache(maxsize=2)(self._read_tree)

    def _git(self, *args: str) -> bytes:
        env = os.environ | {"GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1"}
        return subprocess.run(
            ["git", "-C", str(self.repository), *args],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        ).stdout

    def _commit(self, ref: str) -> str:
        output = self._git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
        return output.decode().strip()

    def _change_fields(self, output_format: str):
        output = self._git(
            "diff",
            output_format,
            "-z",
            "--no-ext-diff",
            "--no-textconv",
            "--find-renames",
            self.merge_base,
            self.head,
            "--",
        )
        return iter(output.split(b"\0")[:-1])

    def _binary_paths(self) -> set[bytes]:
        fields = self._change_fields("--numstat")
        binaries = set()
        for field in fields:
            added, removed, path = field.split(b"\t", 2)
            if not path:  # A rename has two additional NUL-separated path fields.
                next(fields)
                path = next(fields)
            if added == removed == b"-":
                binaries.add(path)
        return binaries

    def changed_pages(self):
        binaries = self._binary_paths()
        fields = self._change_fields("--name-status")
        page = []
        for raw_status in fields:
            status = chr(raw_status[0])
            raw_path = next(fields)
            path = raw_path.decode("utf-8", "surrogateescape")
            if status in {"R", "C"}:
                old = path
                raw_path = next(fields)
                new = raw_path.decode("utf-8", "surrogateescape")
            else:
                old = None if status == "A" else path
                new = None if status == "D" else path
            page.append(FileChange(old, new, binary=raw_path in binaries, derive_patch=True))
            if len(page) == self.page_size:
                yield tuple(page)
                page.clear()
        if page:
            yield tuple(page)

    def tree(self, revision: str) -> dict[str, Blob]:
        return self._tree(revision)

    def _read_tree(self, revision: str) -> dict[str, Blob]:
        output = self._git("ls-tree", "-r", "-l", "-z", revision, "--")
        tree = {}
        for entry in output.split(b"\0")[:-1]:
            info, path = entry.split(b"\t", 1)
            mode, kind, sha, size = info.split()
            tree[path.decode("utf-8", "surrogateescape")] = Blob(
                sha.decode(),
                int(size) if size.isdigit() else 0,
                kind == b"blob" and mode in {b"100644", b"100755"},
            )
        return tree

    def read_blob(self, sha: str) -> bytes:
        try:
            return self._git("cat-file", "blob", sha)
        except subprocess.CalledProcessError:
            raise SourceError("missing_blob") from None
