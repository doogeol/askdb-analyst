"""Git fixtures for repository tests: a bare "remote" plus a work clone that commits with fixed dates.

Tests may run any git command here; askdb's own wrapper (`sources.git`) is never used to build
fixtures. The developer's own git configuration is shut out, and every address is `example.test`."""
import os
import subprocess
from pathlib import Path

DATE = "2024-01-02T10:00:00+09:00"
KIM = ("Kim", "kim@example.test")


def run(args: list[str], cwd: Path | str | None = None, env: dict | None = None,
        input: str | bytes | None = None) -> str:
    """Run git, return stdout stripped of its trailing newline. Raises CalledProcessError."""
    base = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", **(env or {})}
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args], cwd=cwd,
                          env=base, input=input.encode() if isinstance(input, str) else input,
                          capture_output=True, check=True)
    return done.stdout.decode("utf-8", "replace").rstrip("\n")


def stamps(date: str, author: tuple[str, str]) -> dict:
    """Environment that fixes author, committer and both dates, so hashes are repeatable."""
    return {"GIT_AUTHOR_NAME": author[0], "GIT_AUTHOR_EMAIL": author[1], "GIT_AUTHOR_DATE": date,
            "GIT_COMMITTER_NAME": author[0], "GIT_COMMITTER_EMAIL": author[1], "GIT_COMMITTER_DATE": date}


class Remote:
    """`<tmp>/<name>.git` (bare, branch main) and a work clone `<tmp>/<name>-work` that pushes to it."""

    def __init__(self, tmp_path: Path, name: str = "shop"):
        self.bare = tmp_path / f"{name}.git"
        self.work = tmp_path / f"{name}-work"
        run(["init", "--bare", "-q", "-b", "main", str(self.bare)])
        run(["init", "-q", "-b", "main", str(self.work)])
        run(["remote", "add", "origin", self.bare.as_posix()], self.work)

    @property
    def url(self) -> str:
        return "file://" + self.bare.as_posix()

    def git(self, *args: str, input: str | bytes | None = None) -> str:
        """Any git command in the work clone."""
        return run(list(args), self.work, stamps(DATE, KIM), input)

    def sha(self, ref: str = "HEAD") -> str:
        return self.git("rev-parse", ref)

    def commit(self, files: dict[str, str | bytes | None], message: str = "c", date: str = DATE,
               author: tuple[str, str] = KIM, branch: str | None = None) -> str:
        """Write `files` (None deletes), stage everything, commit (an empty change makes an empty
        commit), return the hash. `branch` is checked out first."""
        if branch:
            self.checkout(branch)
        for name, content in files.items():
            path = self.work / name
            if content is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode() if isinstance(content, str) else content)
        run(["add", "-A", "-f"], self.work)
        run(["commit", "-q", "--allow-empty", "-m", message], self.work, stamps(date, author))
        return self.sha()

    def branch(self, name: str, start: str = "main") -> None:
        run(["branch", name, start], self.work)

    def checkout(self, name: str) -> None:
        run(["checkout", "-q", name], self.work)

    def merge(self, names: str | list[str], message: str = "merge") -> str:
        """Merge one or several branches into the current one (always a merge commit)."""
        names = [names] if isinstance(names, str) else names
        run(["merge", "-q", "--no-ff", "-m", message, *names], self.work, stamps(DATE, KIM))
        return self.sha()

    def push(self, branch: str | None = None, force: bool = False) -> None:
        name = branch or run(["rev-parse", "--abbrev-ref", "HEAD"], self.work)
        run(["push", "-q", *(["--force"] if force else []), "origin", f"{name}:{name}"], self.work)

    def push_all(self) -> None:
        run(["push", "-q", "origin", "--all"], self.work)

    def delete_remote_branch(self, name: str) -> None:
        run(["push", "-q", "origin", "--delete", name], self.work)
