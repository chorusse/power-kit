#!/usr/bin/env python3
"""PreToolUse guard for git add, git commit and git push.

Blocks a git add or git commit that would stage or commit a secret file
(.env and the like) or a line holding a likely secret, so it never enters
history; what git add would stage comes from git add --dry-run itself.
Blocks a push when a commit it would send adds a likely secret, when the
message of a commit or annotated tag going out holds one, when it
force-pushes to a protected branch (main, master, or git config
powerkit.protectedBranches), or when the repo opts in to signed commits
(git config powerkit.requireSigned true) and a commit going out is unsigned.

What goes out is computed against the remote's refs (commits on the pushed
ref that no ref of that remote has), never from what the session remembers.
Run by bash_gate.py. A line containing powerkit:allow-secret is skipped by
the push scan, never at git add or git commit: the user marks a line and
commits it from their terminal. A command that cannot be parsed but names
git add, commit or push is stopped.
"""
import os
import re
import subprocess

from shellparse import SECRET_FILES, SECRETS, expand_home, follow_cd, name_of, normalise, parses, segments, strip_prose

ALLOW = "powerkit:allow-secret"


def git(cwd, *args):
    p = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=30)
    return p.stdout if p.returncode == 0 else None


def parse_push(args):
    """What a git push would do, from the words after git, or None if it is not a push."""
    gdir = next((args[n + 1] for n, a in enumerate(args[:-1]) if a == "-C"), None)
    i, _ = git_words(args)
    if i >= len(args) or args[i] != "push":  # git stash push is not a push
        return None
    rest = args[i + 1:]
    configs = [args[n + 1] if a in ("-c", "--config-env") else a.split("=", 1)[1] if a.startswith("--config-env=")
               else a[2:] for n, a in enumerate(args[:i]) if a in ("-c", "--config-env") and n + 1 < i
               or a.startswith("--config-env=") or (a.startswith("-c") and len(a) > 2)]
    flags = {a for a in rest if a.startswith("-")}
    short = "".join(a[1:] for a in flags if not a.startswith("--"))
    plain = [a for a in rest if not a.startswith("-")]
    refspecs = plain[1:]
    return {"gdir": gdir, "remote": plain[0] if plain else None, "refspecs": refspecs,
            "force": "--force" in flags or "f" in short or any(r.startswith("+") for r in refspecs),
            "delete": "--delete" in flags or "d" in short, "mirror": "--mirror" in flags,
            "all": "--all" in flags or "--branches" in flags, "tags": "--tags" in flags,
            "dry": "--dry-run" in flags or "n" in short,
            "follow": next((a == "--follow-tags" for a in reversed(rest)
                            if a in ("--follow-tags", "--no-follow-tags")), None),
            "follow_set": bool(configs)}  # an include.path can set followTags unseen, so any -c counts


def expand_alias(cwd, args):
    """git words with a git alias for the subcommand replaced by what it
    stands for; a shell alias (!...) comes back as None, since only its
    command line can say what it does."""
    for _ in range(5):
        i, _ = git_words(args)
        if i >= len(args):
            return args
        alias = git(cwd, "config", "--get", f"alias.{args[i]}")
        if alias is None:
            return args
        alias = alias.strip()
        if alias.startswith("!"):
            return None
        args = args[:i] + alias.split() + args[i + 1:]
    return args


def destinations(push, where):
    """(remote, [(src, dst)]): the remote and the branches a push would
    update. A push with no refspec goes where the branch's push target says,
    so a feature branch that tracks main counts as a push to main."""
    branch = (git(where, "symbolic-ref", "--short", "-q", "HEAD") or "").strip()
    remote = push["remote"] or (git(where, "config", "--get", f"branch.{branch}.remote") or "origin").strip()
    target = branch
    if not push["refspecs"] and branch:
        full = (git(where, "rev-parse", "--symbolic-full-name", "@{push}") or "").strip()
        merge = (git(where, "config", "--get", f"branch.{branch}.merge") or "").strip()
        mode = (git(where, "config", "--get", "push.default") or "simple").strip()
        if full.startswith(f"refs/remotes/{remote}/"):
            target = full[len(f"refs/remotes/{remote}/"):]
        elif mode in ("upstream", "tracking") and merge.startswith("refs/heads/"):
            target = merge[len("refs/heads/"):]  # no remote-tracking ref yet, so @{push} cannot answer
    pushes = []
    for r in push["refspecs"] or ([] if push["all"] or push["mirror"] or push["tags"] else [branch or "HEAD"]):
        src, colon, dst = r.lstrip("+").partition(":")
        if push["delete"]:
            src, dst = "", src
        dst = (dst if colon or push["delete"] else (target if not push["refspecs"] else src)) or branch
        dst = branch if dst == "HEAD" else dst.replace("refs/heads/", "")
        pushes.append((src, dst))
    return remote, pushes


def protected(cwd):
    extra = (git(cwd, "config", "--get", "powerkit.protectedBranches") or "").strip()
    return {"main", "master"} | {b.strip() for b in extra.split(",") if b.strip()}


def added_lines(diff):
    """(path, line) for each added line of a unified diff, and new file paths."""
    path, new = "?", []
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path = line.rsplit(" b/", 1)[-1]
        elif line.startswith("new file mode"):
            new.append(path)
        elif line.startswith("+") and not line.startswith("+++ "):
            yield path, line, None
    for p in new:
        yield p, "", "new"


def staged_findings(diff, untracked=()):
    """Reasons from a diff of what would be committed, plus untracked files git add would take."""
    found = []
    for path, line, kind in added_lines(diff):
        if kind == "new" and SECRET_FILES.search(path):
            found.append(f"it would commit {path}")
        elif kind is None:
            found += [f"{path} gains {'an' if label[0] in 'AEIOU' else 'a'} {label}"
                      for label, pat in SECRETS if pat.search(line)]
    for path, text in untracked:
        if SECRET_FILES.search(path):
            found.append(f"it would commit {path}")
        else:
            found += [f"{path} holds {'an' if label[0] in 'AEIOU' else 'a'} {label}"
                      for line in text.splitlines()
                      for label, pat in SECRETS if pat.search(line)]
    return list(dict.fromkeys(found))


def git_words(args):
    """(subcommand index, words after it) with git's own options skipped."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-C", "-c", "--config-env", "--git-dir", "--work-tree", "--namespace", "--exec-path") else 1
    return i, args[i + 1:]


def check_add(where, rest):
    """git add: ask git what it would stage, then scan exactly that."""
    flags = [a for a in rest if a.startswith("-") and a not in ("-p", "--patch", "-i", "--interactive", "-e", "--edit")]
    paths = [a for a in rest if not a.startswith("-")]
    out = git(where, "add", "--dry-run", *flags, "--", *paths)
    if out is None:
        return []
    staged = [line[4:].strip("'") for line in out.splitlines() if line.startswith("add ")]
    tracked = set((git(where, "ls-files", "-z", "--", *staged) or "").split("\0")) if staged else set()
    found, untracked = [], []
    for rel in staged:
        full = os.path.join(where, rel)
        if rel in tracked:
            found += staged_findings(git(where, "diff", "-U0", "--no-color", "--", rel) or "")
        else:
            try:
                with open(full, errors="replace") as f:
                    untracked.append((rel, f.read(2_000_000)))
            except OSError:
                untracked.append((rel, ""))
    return found + staged_findings("", untracked)


COMMIT_VALUES = {"--message", "--file", "--author", "--date", "--reuse-message", "--reedit-message", "--fixup",
                 "--squash", "--template", "--cleanup", "--trailer"}


def check_commit(where, rest):
    """git commit: the index as it stands, plus tracked changes for -a or named paths."""
    short = "".join(a[1:] for a in rest if a.startswith("-") and not a.startswith("--"))
    diff = git(where, "diff", "--cached", "-U0", "--no-color") or ""
    if "--all" in rest or "a" in short:
        diff += git(where, "diff", "-U0", "--no-color") or ""
    paths, i = [], 0
    while i < len(rest):
        a = rest[i]
        if a == "--":
            paths += rest[i + 1:]
            break
        if a in COMMIT_VALUES or (re.fullmatch(r"-[a-zA-Z]+", a) and a[-1] in "mFCct"):
            i += 2
            continue
        if not a.startswith("-"):
            paths.append(a)
        i += 1
    if paths:  # git commit <paths> commits their working copies, staged or not
        diff += git(where, "diff", "-U0", "--no-color", "HEAD", "--", *paths) or ""
    return staged_findings(diff)


def scan(cwd, remote, srcs, signed, follow=False):
    """Reasons to block, from one git log over every commit the pushed refs
    would send (each commit once, however many refs carry it), the messages
    of those commits, and the messages of the annotated tags going out."""
    fmt = "--format=%x00%H %G?" if signed else "--format=%x00%H"
    log = git(cwd, "log", "-p", "--no-renames", "--no-color", "--unified=0", fmt,
              *srcs, "--not", f"--remotes={remote}")
    if log is None:
        return ["the secret scan did not finish (git log failed)"]
    found = []
    for rec in log.split("\0")[1:]:
        head, _, diff = rec.partition("\n")
        sha, _, sig = head.partition(" ")
        c = sha[:7]
        if signed and sig.strip() in ("N", "E", "B"):
            found.append(f"{c} is not signed and this repo requires signed commits")
        path = current = "?"
        for line in diff.splitlines():
            if line.startswith("diff --git "):
                path = line.rsplit(" b/", 1)[-1]
            elif line.startswith("new file mode") and SECRET_FILES.search(path):
                found.append(f"commit {c} adds {path}")
            elif line.startswith("+++ "):
                current = line[6:] if line.startswith("+++ b/") else line[4:]
            elif line.startswith("+") and ALLOW not in line:
                found += [f"commit {c} adds {article(label)} in {current}"
                          for label, pat in SECRETS if pat.search(line)]
    messages = git(cwd, "log", "--format=%x00%H%n%B", *srcs, "--not", f"--remotes={remote}")
    if messages is None:
        return found + ["the secret scan did not finish (git log failed)"]
    for rec in messages.split("\0")[1:]:
        sha, _, body = rec.partition("\n")
        found += held(body, f"the message of commit {sha[:7]}")
    tags = outgoing_tags(cwd, srcs, follow)
    if tags is None:
        return found + ["the secret scan did not finish (git could not list tags)"]
    for name in tags:
        body = git(cwd, "cat-file", "tag", name)
        if body is None:
            return found + [f"the secret scan did not finish (git could not read tag {name})"]
        found += held(body, f"the message of tag {name.removeprefix('refs/tags/')}")
    return found


def article(label):
    return f"{'an' if label[0] in 'AEIOU' else 'a'} {label}"


def held(text, where):
    """A reason for each likely secret in a commit or tag message."""
    return [f"{where} holds {article(label)}" for line in text.splitlines() if ALLOW not in line
            for label, pat in SECRETS if pat.search(line)]


def outgoing_tags(cwd, srcs, follow):
    """Annotated tags a push may send: those it names, all of them under
    --tags, and under --follow-tags each one reachable from a pushed ref,
    since git sends any of those the remote lacks. Which ones the remote
    has is not asked, so one already there is read again."""
    refs = git(cwd, "for-each-ref", "--format=%(objecttype) %(refname)", "refs/tags")
    if refs is None:
        return None
    annotated = [name for kind, _, name in (r.partition(" ") for r in refs.splitlines()) if kind == "tag"]
    if "--tags" in srcs or (follow and "--branches" in srcs):
        return annotated
    sent = {n for n in annotated for s in srcs if s in (n, n.removeprefix("refs/tags/"))}
    if follow:
        for s in srcs:
            merged = git(cwd, "for-each-ref", f"--merged={s}", "--format=%(refname)", "refs/tags")
            if merged is None:
                return None
            sent |= set(merged.split()) & set(annotated)
    return sorted(sent)


UNREADABLE = "unreadable"
UNPARSED = "unparsed"
class Stage(str):
    """Reasons a git add or git commit stopped, as opposed to a push."""


def check_stage(args, cwd, home):
    """Reasons to stop a git add or git commit, git aliases expanded."""
    gdir = next((args[i + 1] for i, a in enumerate(args[:-1]) if a == "-C"), None)
    where = os.path.normpath(os.path.join(cwd, expand_home(gdir, home))) if gdir else cwd
    if git(where, "rev-parse", "--git-dir") is None:
        return []
    expanded = expand_alias(where, args) or args
    i, rest = git_words(expanded)
    sub = expanded[i] if i < len(expanded) else None
    if sub == "add":
        return check_add(where, rest)
    if sub == "commit":
        return check_commit(where, rest)
    return []


def find_push(args, cwd, home):
    """(push, repo folder) for git words that push, git aliases expanded;
    (UNREADABLE, folder) for a shell alias; (None, None) otherwise."""
    gdir = next((args[i + 1] for i, a in enumerate(args[:-1]) if a == "-C"), None)
    where = os.path.normpath(os.path.join(cwd, expand_home(gdir, home))) if gdir else cwd
    if git(where, "rev-parse", "--git-dir") is None:
        return None, None
    expanded = expand_alias(where, args)
    if expanded is None:
        return UNREADABLE, where
    push = parse_push(expanded)
    return (push, where) if push else (None, None)


def check(command, cwd):
    try:
        segs = segments(command)
    except ValueError:  # bash and shlex disagree, often over a ' in a comment or heredoc
        prose, gone = strip_prose(command)
        if prose != command and parses(prose) and not re.search(r"\b(git|add|commit|push)\b", normalise(gone)):
            return check(prose, cwd)
        return UNPARSED if re.search(r"\bgit\b[\s\S]*\b(add|commit|push)\b", normalise(command)) else None
    home = os.path.expanduser("~")
    for seg in segs:
        if name_of(seg[0]) == "cd" and len(seg) > 1:
            cwd = follow_cd(cwd, seg[1:])
            continue
        if name_of(seg[0]) != "git":
            continue
        reasons = check_stage(seg[1:], cwd, home)
        if reasons:
            return Stage("; ".join(reasons))
        push, where = find_push(seg[1:], cwd, home)
        if not push:
            continue
        if push == UNREADABLE:
            return "a git alias that runs a shell command, so what it pushes cannot be checked"
        remote, pushes = destinations(push, where)
        keep = protected(where)
        reasons = []
        if push["mirror"]:
            reasons.append("a mirror push, which would rewrite every remote branch")
        for src, dst in pushes:
            if dst in keep and not src:
                reasons.append(f"a push that deletes {dst}")
            elif dst in keep and push["force"]:
                reasons.append(f"a force push to {dst}")
        srcs = [src for src, _ in pushes if src]
        if push["all"] or push["mirror"]:
            srcs.append("--branches")
        if push["tags"] or push["mirror"]:
            srcs.append("--tags")
        signed = (git(where, "config", "--bool", "--get", "powerkit.requireSigned") or "").strip() == "true"
        follow = push["follow"]
        if follow is None:  # the last of --follow-tags and --no-follow-tags wins over push.followTags
            # config given where the repo's own cannot show it (-c, GIT_CONFIG_*) counts as followTags on
            follow = (push["follow_set"] or "GIT_CONFIG" in command
                      or any(v in os.environ for v in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"))
                      or (git(where, "config", "--bool", "--get", "push.followTags") or "").strip() == "true")
        if srcs:
            reasons += scan(where, remote, srcs, signed, follow)
        if reasons:
            return "; ".join(reasons)
    return None


def block(command, cwd):
    """The message that blocks this push, or None."""
    try:
        reason = check(command, cwd)
    except (OSError, subprocess.SubprocessError) as e:
        reason = f"the secret scan did not finish ({e})"
    if not reason:
        return None
    if reason == UNPARSED:
        return ("The kit could not read this git command safely, so it stopped it. Ask the user to run it in "
                "their terminal; they can run power-kit disable guard-push to stop these checks.")
    if isinstance(reason, Stage):
        return (f"{reason}, so the kit stopped this. Keep the secret in an ignored file or an environment "
                "variable, or ask the user to commit it from their terminal; they can run power-kit disable "
                "guard-push to stop these checks.")
    return (f"{reason}, so the kit stopped this push. Fix it, or ask the user to push from their "
            "terminal; they can run power-kit disable guard-push to stop these checks.")
