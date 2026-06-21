"""Real, allowlisted tools for the Worker — so the loop can ACT and self-verify.

This is the "senior engineer's tools" the loop needs: read the repo, run read-only
commands, write inside a sandbox, run tests. Safety is enforced here, not hoped for:

  - command allowlist (shell), with git restricted to read-only subcommands
  - blast radius: reads are confined to `workdir`, writes to `write_dir` (a sandbox)
  - no shell interpolation (argv is parsed, shell=False), timeouts, output truncation

The Guardrails in runtime.py still gate WHICH tools the worker may call; this module
gates what each tool is allowed to DO.
"""
from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

# Commands the worker may run. Read-only / inspection oriented.
SHELL_ALLOW = {
    "git", "ls", "cat", "head", "tail", "wc", "grep", "rg", "find", "pwd",
    "tree", "python", "python3", "pytest", "npm", "node",
}
# git is powerful; only these subcommands are read-only-safe.
GIT_READONLY = {
    "log", "status", "diff", "show", "branch", "ls-files", "remote", "rev-parse",
    "shortlog", "blame", "tag", "describe", "config",
}
# Additional git subcommands unlocked by Gate 2 (--allow-git / --allow-pr).
GIT_WRITE = {"add", "commit", "checkout", "switch", "restore", "stash", "push"}


class Toolset:
    def __init__(
        self,
        workdir: str = ".",
        write_dir: str | None = None,
        timeout: int = 30,
        max_output: int = 2000,
        allow_repo_write: bool = False,   # Gate 1: write into the repo, not just sandbox
        write_scope: str | None = None,   # confine repo writes to this subdir (e.g. "src")
        allow_git: bool = False,          # Gate 2: git add/commit/branch + edit history
        allow_pr: bool = False,           # Gate 2b: push + `gh pr create` (outward-facing)
    ) -> None:
        self.workdir = Path(workdir).resolve()
        self.allow_repo_write = allow_repo_write
        self.allow_git = allow_git or allow_pr
        self.allow_pr = allow_pr
        # Where writes land. Default: a sandbox under the workdir. Gate 1: the repo
        # itself (optionally scoped to a subdir), which becomes the write blast radius.
        if allow_repo_write:
            self.write_dir = (self.workdir / write_scope).resolve() if write_scope else self.workdir
        else:
            self.write_dir = Path(write_dir).resolve() if write_dir else (self.workdir / "_sandbox")
        self.write_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.max_output = max_output
        self.finished = False
        self.summary = ""
        self.calls: list[dict] = []   # audit trail of every tool invocation

    # --- helpers --------------------------------------------------------------
    def _truncate(self, s: str) -> str:
        s = s or ""
        if len(s) <= self.max_output:
            return s
        return s[: self.max_output] + f" …[+{len(s) - self.max_output} chars]"

    def _resolve(self, path: str, for_write: bool = False) -> Path:
        root = self.write_dir if for_write else self.workdir
        p = Path(path)
        p = (root / p).resolve() if not p.is_absolute() else p.resolve()
        if p != root and root not in p.parents:
            raise ValueError(f"'{path}' is outside the blast radius ({root})")
        return p

    # Common aliases the model uses for each logical argument.
    _ALIASES = {
        "cmd": ["cmd", "command", "shell", "cmd_line", "commandline", "args", "input"],
        "path": ["path", "file", "filename", "filepath", "file_path"],
        "content": ["content", "text", "body", "data"],
        "summary": ["summary", "text", "result", "message"],
    }

    @classmethod
    def _arg(cls, args, key: str, default: str = "") -> str:
        # A bare string/number is the value itself (for single-arg tools).
        if not isinstance(args, dict):
            return str(args) if args not in (None, "") else default
        for k in cls._ALIASES.get(key, [key]):
            if k in args and args[k] not in (None, ""):
                return str(args[k])
        # Last resort: a single-entry object — use its only value.
        if len(args) == 1:
            v = next(iter(args.values()))
            if v not in (None, ""):
                return str(v)
        return default

    # --- tools ----------------------------------------------------------------
    def run_shell(self, args) -> str:
        cmd = self._arg(args, "cmd")
        try:
            argv = shlex.split(cmd)
        except ValueError as e:
            return f"ERROR: could not parse command: {e}"
        if not argv:
            return "ERROR: empty command"
        allow = set(SHELL_ALLOW)
        if self.allow_pr:
            allow.add("gh")
        if argv[0] not in allow:
            return f"BLOCKED: '{argv[0]}' not in shell allowlist {sorted(allow)}"
        if argv[0] == "python":          # macOS usually only ships python3
            argv[0] = "python3"
        if argv[0] == "git" and len(argv) > 1:
            sub = argv[1]
            git_ok = set(GIT_READONLY) | (GIT_WRITE if self.allow_git else set())
            if sub == "push" and not self.allow_pr:
                return "BLOCKED: git push requires --allow-pr (outward-facing)"
            if sub not in git_ok:
                return f"BLOCKED: git '{sub}' not permitted (allow_git={self.allow_git})"
        try:
            out = subprocess.run(
                argv, cwd=self.workdir, capture_output=True, text=True,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            return f"ERROR: '{cmd}' timed out after {self.timeout}s"
        except FileNotFoundError:
            return f"ERROR: command not found: {argv[0]}"
        res = (out.stdout + ("\n" + out.stderr if out.stderr else "")).strip()
        return self._truncate(res) or "(no output)"

    def read_file(self, args) -> str:
        path = self._arg(args, "path")
        try:
            p = self._resolve(path)
        except ValueError as e:
            return f"BLOCKED: {e}"
        if not p.exists() or not p.is_file():
            return f"ERROR: no such file: {path}"
        return self._truncate(p.read_text(errors="replace"))

    def write_file(self, args) -> str:
        if not isinstance(args, dict):
            return 'ERROR: write_file needs {"path": .., "content": ..}'
        path, content = self._arg(args, "path"), self._arg(args, "content")
        if not path:
            return "ERROR: write_file needs a path"
        try:
            p = self._resolve(path, for_write=True)
        except ValueError as e:
            return f"BLOCKED: {e}"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        dest = "repo" if self.allow_repo_write else "sandbox"
        return f"wrote {len(content)} chars to {p.relative_to(self.write_dir)} ({dest})"

    def append_file(self, args) -> str:
        """Append to a file (create if missing). Use this to BUILD UP a document across
        steps instead of overwriting it each time."""
        if not isinstance(args, dict):
            return 'ERROR: append_file needs {"path": .., "content": ..}'
        path, content = self._arg(args, "path"), self._arg(args, "content")
        if not path:
            return "ERROR: append_file needs a path"
        try:
            p = self._resolve(path, for_write=True)
        except ValueError as e:
            return f"BLOCKED: {e}"
        p.parent.mkdir(parents=True, exist_ok=True)
        prev = p.read_text(errors="replace") if p.exists() else ""
        sep = "" if (not prev or prev.endswith("\n")) else "\n"
        p.write_text(prev + sep + content)
        total = len(prev) + len(sep) + len(content)
        dest = "repo" if self.allow_repo_write else "sandbox"
        return (f"appended {len(content)} chars to {p.relative_to(self.write_dir)} "
                f"({dest}); file now {total} chars")

    def edit_file(self, args) -> str:
        """Replace an exact substring in an existing file (in-place code edit)."""
        if not isinstance(args, dict):
            return 'ERROR: edit_file needs {"path": .., "old": .., "new": ..}'
        path = self._arg(args, "path")
        old = str(args.get("old", args.get("old_string", "")))
        new = str(args.get("new", args.get("new_string", "")))
        if not path or not old:
            return 'ERROR: edit_file needs {"path", "old", "new"} ("old" must be non-empty)'
        try:
            p = self._resolve(path, for_write=True)
        except ValueError as e:
            return f"BLOCKED: {e}"
        if not p.exists():
            return f"ERROR: no such file: {path}"
        body = p.read_text(errors="replace")
        n = body.count(old)
        if n == 0:
            return "ERROR: 'old' string not found; edit not applied"
        if n > 1:
            return f"ERROR: 'old' string is ambiguous ({n} matches); make it unique"
        p.write_text(body.replace(old, new))
        dest = "repo" if self.allow_repo_write else "sandbox"
        return f"edited {p.relative_to(self.write_dir)} ({dest}): 1 replacement"

    # --- Gate 2: git-write / PR tools (only present when enabled) --------------
    def new_branch(self, args) -> str:
        name = self._arg(args, "name") or self._arg(args, "branch")
        if not name:
            return "ERROR: new_branch needs a branch name"
        return self.run_shell(f"git checkout -b {shlex.quote(name)}")

    def git_commit(self, args) -> str:
        msg = self._arg(args, "message") or self._arg(args, "summary")
        if not msg:
            return "ERROR: git_commit needs a message"
        add = self.run_shell("git add -A")
        if add.startswith(("ERROR", "BLOCKED")):
            return add
        return self.run_shell(f"git commit -m {shlex.quote(msg)}")

    def open_pr(self, args) -> str:
        title = self._arg(args, "title") or self._arg(args, "summary")
        body = self._arg(args, "body") or ""
        if not title:
            return "ERROR: open_pr needs a title"
        push = self.run_shell("git push -u origin HEAD")
        if push.startswith(("ERROR", "BLOCKED")):
            return f"push failed: {push}"
        return self.run_shell(
            f"gh pr create --title {shlex.quote(title)} --body {shlex.quote(body)}"
        )

    def list_dir(self, args) -> str:
        path = self._arg(args, "path", ".") or "."
        try:
            p = self._resolve(path)
        except ValueError as e:
            return f"BLOCKED: {e}"
        if not p.exists():
            return f"ERROR: no such directory: {path}"
        items = sorted(x.name + ("/" if x.is_dir() else "") for x in p.iterdir())
        return self._truncate("\n".join(items)) or "(empty)"

    def run_tests(self, args) -> str:
        cmd = self._arg(args, "cmd") or "pytest -q"
        return self.run_shell(cmd)

    def finish(self, args) -> str:
        self.finished = True
        self.summary = self._arg(args, "summary")
        return "finished"

    # --- registry -------------------------------------------------------------
    def registry(self) -> dict:
        reg = {
            "run_shell": self.run_shell,
            "read_file": self.read_file,
            "write_file": self.write_file,
            "append_file": self.append_file,
            "edit_file": self.edit_file,
            "list_dir": self.list_dir,
            "run_tests": self.run_tests,
            "finish": self.finish,
        }
        if self.allow_git:
            reg["new_branch"] = self.new_branch
            reg["git_commit"] = self.git_commit
        if self.allow_pr:
            reg["open_pr"] = self.open_pr

        # wrap to record an audit trail for logs/reports
        def _wrap(name, fn):
            def inner(args):
                obs = fn(args)
                self.calls.append({"tool": name, "args": args,
                                   "ok": not str(obs).startswith(("ERROR", "BLOCKED"))})
                return obs
            return inner
        return {k: _wrap(k, v) for k, v in reg.items()}

    def capability_tools(self) -> set[str]:
        """Tools always authorized for the worker on top of whatever the spec declared.
        edit_file/append_file are basic file tools (sandbox-safe by default); the git
        tools are present only when the user opted in via flags."""
        caps = {"edit_file", "append_file"}
        if self.allow_git:
            caps |= {"new_branch", "git_commit"}
        if self.allow_pr:
            caps |= {"open_pr"}
        return caps


# Short descriptions injected into the worker prompt so the model uses tools correctly.
TOOL_DOCS = {
    "run_shell": 'read-only shell (git log/status/diff, ls, cat, grep, find, wc). args: a command string, e.g. "git log --oneline -10".',
    "read_file": 'read a file in the workdir. args: a path string.',
    "write_file": 'create/overwrite a file. args: {"path": "...", "content": "..."}. Use ONCE to start a file.',
    "append_file": 'append to a file (build a document across steps without overwriting). args: {"path": "...", "content": "..."}.',
    "list_dir": 'list a directory. args: a path string (default ".").',
    "run_tests": 'run the test command. args: a command string (default "pytest -q").',
    "finish": 'end the loop when the success criterion is met. args: a summary string.',
    "edit_file": 'replace an exact substring in a file. args: {"path":.., "old":.., "new":..}. "old" must be unique.',
    "new_branch": 'create and switch to a git branch. args: a branch name string.',
    "git_commit": 'stage all changes and commit. args: a commit message string.',
    "open_pr": 'push the branch and open a GitHub PR. args: {"title":.., "body":..}.',
}
