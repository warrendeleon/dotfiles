"""Run project commands only in an offline, disposable macOS worktree."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys


def run(root, cwd, command, timeout=180):
    root, cwd = root.resolve(strict=True), cwd.resolve(strict=True)
    cwd.relative_to(root)
    node = Path(shutil.which("node")).resolve(strict=True)
    npm = Path(shutil.which("npm")).resolve(strict=True)
    if command[0] == "npm":
        command = [str(node), str(npm), *command[1:]]
    elif command[0] == "node":
        command = [str(node), *command[1:]]
    else:
        sys.exit("use node or npm")
    home = root / ".sweep-home"
    if home.is_symlink():
        sys.exit("unsafe sandbox home")
    home.mkdir(exist_ok=True)
    quote = json.dumps
    profile = f"""(version 1)
(deny default)
(import "dyld-support.sb")
(allow process-fork process-exec)
(allow signal (target self))
(allow sysctl-read file-read-metadata)
(allow file-map-executable file-read* (subpath "/System/Library") (subpath "/usr/lib") (subpath "/usr/bin") (subpath "/usr/share") (subpath "/bin")
 (subpath "/Library/Apple") (subpath "/private/var/db/timezone")
 (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom")
 (literal {quote(str(node))}) (subpath {quote(str(npm.parents[1]))})
 (subpath {quote(str(root))}))
(allow file-write* (subpath {quote(str(root))}) (literal "/dev/null"))
"""
    env = dict(PATH=f"{node.parent}:/usr/bin:/bin", HOME=str(home), TMPDIR=str(home),
               LANG="en_US.UTF-8", CI="true", TEST_THIRD_PARTY="false", ASTRO_TELEMETRY_DISABLED="1",
               npm_config_offline="true", npm_config_audit="false", npm_config_fund="false")
    proc = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profile, *command],
                            cwd=cwd, env=env, stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        return proc.wait(timeout)
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def prepare(root, cwd, repo, clones):
    root, cwd = root.resolve(strict=True), cwd.resolve(strict=True)
    package = cwd.relative_to(root)
    if (cwd / "node_modules").is_symlink() or (cwd / "node_modules").exists():
        sys.exit("worktree already has dependencies")
    for lock in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml"):
        target = cwd / lock
        if not target.is_file() or target.is_symlink():
            continue
        data = target.read_bytes()
        for source in [clones / repo, *sorted((clones / ".worktrees").glob(repo + "-*"))]:
            source = source / package
            modules = source / "node_modules"
            if not modules.is_dir() or modules.is_symlink() or not (source / lock).is_file():
                continue
            if (source / lock).read_bytes() == data:
                subprocess.run(["/bin/cp", "-cR", str(modules), str(cwd)], check=True, timeout=100)
                return 0
    sys.exit("no matching private dependency copy, use static review")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("wt", type=Path)
    parser.add_argument("--cwd", default=".")
    if "--" not in sys.argv:
        parser.error("put -- before the command")
    split = sys.argv.index("--")
    args = parser.parse_args(sys.argv[1:split])
    args.command = sys.argv[split+1:]
    if not args.command:
        parser.error("expected a command")
    base = Path.home() / ".claude/pr-review-sweep/runs"
    wt = args.wt
    if wt.name != "wt" or wt.resolve() != wt or wt.parents[2] != base or not (wt.parent / "lane.json").is_file():
        sys.exit("expected a sweep worktree")
    lane = json.loads((wt.parent / "lane.json").read_text())
    if wt.parent.name != f"{lane['repo']}-{lane['n']}" or lane['dir'] != str(wt.parent):
        sys.exit("wrong lane")
    if args.command == ["prepare"]:
        sys.exit(prepare(wt, wt / args.cwd, lane["repo"], Path.home() / "Developer/news.co.uk"))
    sys.exit(run(wt, wt / args.cwd, args.command))
