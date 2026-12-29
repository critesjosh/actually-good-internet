"""Bring your copy of the reader up to date with the original. Python's standard library only.

    npm run update                      # from the address under "repository" in package.json
    npm run update -- <git address>     # from another one

It replaces the reader's files with the latest ones and removes those that the original removed. It leaves
wrangler.jsonc, which holds your settings, and files of your own as they are. Nothing is committed or deployed: look at the changes, then commit and push them yourself.
If you changed the reader's own code, those changes are replaced too, and `git diff` shows them.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
SETTINGS = "wrangler.jsonc"
ENTRY = "src/entry.py"


def read_jsonc(path: Path) -> dict:
    """JSON with // comments and /* */ comments, which are left alone inside strings."""
    text = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m[1] or "", path.read_text(encoding="utf-8"), flags=re.S)
    try:
        return json.loads(re.sub(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])', lambda m: m[1] or "", text))
    except ValueError as exc:
        raise SystemExit(f"{path.name} can't be read, so nothing was changed: {exc}") from None


def new_settings(mine: dict, latest: dict) -> list[str]:
    """What the latest settings have that mine lack, or that has to match the code."""
    out = [f'"{key}" is new: {json.dumps(value)}' for key, value in latest.items() if key not in mine]
    for key in ("main", "compatibility_date", "compatibility_flags"):
        if key in mine and key in latest and mine[key] != latest[key]:
            out.append(f'"{key}" is now {json.dumps(latest[key])}')
    for key, value in latest.items():
        if key == "vars":
            out += [f'"vars" has a new entry: "{k}": {json.dumps(v)}' for k, v in value.items() if k not in mine.get(key, {})]
        elif isinstance(value, list) and key in mine and all(isinstance(v, dict) and "binding" in v for v in value):
            have = {v.get("binding") for v in mine[key]}
            out += [f'"{key}" has a new entry: {json.dumps(v)}' for v in value if v["binding"] not in have]
    return out


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def tracked(folder: Path) -> set[str]:
    return set(filter(None, git("ls-files", "-z", cwd=folder).split("\0")))


def reader_in(clone: Path) -> Path:
    """The reader's folder: the top of the original repository, or a folder in it."""
    files = tracked(clone)
    folders = [f.removesuffix(ENTRY) for f in files if f == ENTRY or f.endswith("/" + ENTRY)]
    folders = [f for f in folders if f + SETTINGS in files]
    if len(folders) != 1:
        raise SystemExit("That address doesn't hold the reader.")
    return clone / folders[0]


def update(here: Path, clone: Path) -> list[str]:
    """Copy the latest files over. Returns the settings to add by hand. Whatever can go wrong is checked before anything changes."""
    latest, mine = reader_in(clone), tracked(here)
    todo = new_settings(read_jsonc(here / SETTINGS), read_jsonc(latest / SETTINGS))
    # wrangler.<site>.jsonc holds the settings of one site, which is somebody else's
    files = {f for f in tracked(latest) if (latest / f).is_file() and not (latest / f).is_symlink() and not re.fullmatch(r"wrangler\..+\.jsonc", f)}
    # Your own files that git ignores, like .dev.vars, couldn't be brought back
    if taken := sorted(f for f in files - mine if (here / f).exists()):
        raise SystemExit(f"Nothing was changed, because the update would replace files that git doesn't track: {', '.join(taken)}")
    removed = set(filter(None, git("log", "--diff-filter=D", "--no-renames", "--name-only", "--relative", "--format=", "-z", cwd=latest).split("\0")))
    for name in (removed & mine) - files - {SETTINGS}:
        (here / name).unlink(missing_ok=True)
    for name in files - {SETTINGS}:
        (here / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(latest / name, here / name)
        shutil.copymode(latest / name, here / name)
    return todo


def main() -> None:
    package = json.loads((HERE / "package.json").read_text(encoding="utf-8"))
    source = sys.argv[1] if len(sys.argv) > 1 else package.get("repository")
    if not source:
        raise SystemExit("Say where the original is: npm run update -- https://github.com/<owner>/<repository>")
    try:
        top = Path(git("rev-parse", "--show-toplevel", cwd=HERE).strip()).resolve()
    except (OSError, subprocess.CalledProcessError):
        raise SystemExit("This needs git, and a copy of the reader that is a git repository.") from None
    if top != HERE:
        raise SystemExit("The reader isn't at the top of this repository, so it can't be updated this way.")
    if git("status", "--porcelain", cwd=HERE).strip():
        raise SystemExit("Commit or undo your own changes first, so the update can be told apart from them.")
    with tempfile.TemporaryDirectory() as tmp:
        latest = Path(tmp) / "latest"
        subprocess.run(["git", "clone", "--quiet", "--", source, str(latest)], check=True)
        todo = update(HERE, latest)
    changes = git("status", "--short", cwd=HERE)
    if not changes and not todo:
        print("You already have the latest version.")
        return
    print(changes or "The code is up to date.\n")
    if todo:
        print(f"Add these to {SETTINGS} by hand:")
        print("\n".join(f"  {line}" for line in todo) + "\n")
    print('Next: look at `git diff`, then: git add -A && git commit -m "Update the reader" && git push')
    print("Cloudflare deploys what you push, and updates the database first.")


if __name__ == "__main__":
    main()
