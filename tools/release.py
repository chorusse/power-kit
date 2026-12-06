"""Build the public tree from HEAD and refuse it if anything private is left.

Copies HEAD (committed files only) into OUT, drops every path listed in
.release-exclude, then fails if a kept file matches a pattern in the
off-limits file or names an excluded path. On a clean tree it runs the
tree's own .ship-check there, and with --author makes one fresh commit, so
none of the private history goes out. Publishes nothing.

Run: python3 tools/release.py OUT [--author "Name <email>"] [--coauthor "Name <email>"]
"""
import argparse
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
EXCLUDE_FILE = ".release-exclude"


def read_lines(path):
    if not path.exists():
        return []
    return [s.strip() for s in path.read_text().splitlines() if s.strip() and not s.startswith("#")]


def export(repo, out):
    """HEAD's tree, never the working copy: an uncommitted edit cannot leak or hide."""
    with tempfile.TemporaryFile() as f:
        subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", "HEAD"], stdout=f, check=True)
        f.seek(0)
        with tarfile.open(fileobj=f) as t:
            t.extractall(out, filter="data")


def outside(rel):
    """An exclude entry that is absolute or climbs out could make drop() delete outside OUT."""
    norm = os.path.normpath(rel)
    return os.path.isabs(rel) or norm == "." or norm == ".." or norm.startswith("../")


def drop(out, excluded):
    root = out.resolve()
    for rel in excluded:
        p = out / rel.rstrip("/")
        if outside(rel) or not p.parent.resolve().is_relative_to(root):
            raise ValueError(f"{rel}: outside the tree")
        if p.is_symlink() or p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p)


def sweep(out, patterns, excluded):
    """Every hit as path:line: what matched, and every path whose name matches. Unreadable (binary) files are checked as bytes."""
    rules = [re.compile(p, re.I) for p in patterns]
    rules += [re.compile(re.escape(e.rstrip("/")) + r"\b") for e in excluded]
    hits = []
    for p in sorted(out.rglob("*")):
        if ".git" in p.relative_to(out).parts:
            continue
        rel = p.relative_to(out).as_posix()
        hits += [f"{rel}: path matches {r.pattern}" for r in rules if r.search(rel)]
        if p.is_dir():
            continue
        text = p.read_bytes().decode("utf-8", "replace")
        for n, line in enumerate(text.splitlines(), 1):
            for r in rules:
                if r.search(line):
                    hits.append(f"{p.relative_to(out)}:{n}: {r.pattern}")
    return hits


def build(repo, out, author=None, check=True, coauthor=None):
    repo, out = pathlib.Path(repo), pathlib.Path(out)
    if out.exists() and any(out.iterdir()):
        return 2, [f"{out} is not empty"]
    out.mkdir(parents=True, exist_ok=True)
    export(repo, out)
    excluded = read_lines(out / EXCLUDE_FILE)
    if bad := [e for e in excluded if outside(e)]:
        return 1, [f"{e}: exclude entries must stay inside the tree" for e in bad]
    patterns = []
    for rel in excluded:
        if rel.endswith("offlimits.txt"):
            patterns += read_lines(out / rel)
    if not patterns:
        return 1, ["no off-limits patterns found; a sweep with nothing to look for proves nothing"]
    drop(out, excluded + [EXCLUDE_FILE])
    # The exclude list and deny list are named in this tool and its test; their names are not private.
    hits = sweep(out, patterns, [e for e in excluded if not e.endswith("offlimits.txt")])
    if hits:
        return 1, hits
    if check and (out / ".ship-check").exists():
        if subprocess.run(["bash", ".ship-check"], cwd=out).returncode:
            return 1, [".ship-check failed in the exported tree"]
    if author:
        name, _, email = author.partition("<")
        env = {**os.environ, "GIT_AUTHOR_NAME": name.strip(), "GIT_COMMITTER_NAME": name.strip(),
               "GIT_AUTHOR_EMAIL": email.rstrip(">").strip(), "GIT_COMMITTER_EMAIL": email.rstrip(">").strip()}
        message = "power-kit" + (f"\n\nCo-Authored-By: {coauthor}" if coauthor else "")
        for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "--no-gpg-sign", "-m", message]):
            subprocess.run(["git", *cmd], cwd=out, env=env, check=True)
    return 0, []


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out")
    ap.add_argument("--author", help='"Name <email>" for the one public commit')
    ap.add_argument("--coauthor", help='"Name <email>" for a Co-Authored-By line on that commit')
    ap.add_argument("--no-check", action="store_true", help="skip the exported tree's .ship-check")
    a = ap.parse_args()
    code, problems = build(REPO, a.out, a.author, not a.no_check, a.coauthor)
    for line in problems:
        print(line, file=sys.stderr)
    print("release tree clean:" if code == 0 else "release tree refused:", a.out, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
