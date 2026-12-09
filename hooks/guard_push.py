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

from shellparse import (SECRET_FILES, SECRETS, expand_home, follow, name_of, normalise, read_command, resolve_dir,
                        unknown, without_substitutions)

ALLOW = "powerkit:allow-secret"
GIT = ("git", "-c", "core.fsmonitor=false")  # a repo's config can name a program there for git to run
# The scan reads git's own diff format, whatever the repo's attributes or the user's config would make of it.
DIFF = ("--no-ext-diff", "--no-textconv", "--text", "--no-color", "--unified=0", "--src-prefix=a/", "--dst-prefix=b/")


def git(cwd, *args):
    p = subprocess.run([*GIT, "-C", cwd, *args], capture_output=True, encoding="utf-8",
                       errors="replace", timeout=30)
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
    plain, n, repo = [], 0, None
    while n < len(rest):
        if rest[n] == "--repo" and n + 1 < len(rest):
            repo = rest[n + 1]
        elif rest[n].startswith("--repo="):
            repo = rest[n].split("=", 1)[1]
        elif not rest[n].startswith("-"):
            plain.append(rest[n])
        n += 2 if rest[n] in ("-o", "--push-option", "--receive-pack", "--exec", "--repo") else 1
    refspecs = plain[1:]
    return {"gdir": gdir, "remote": plain[0] if plain else repo, "refspecs": refspecs,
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


def switched_to(args, where):
    """(branch, what it starts from if new) for a git checkout or switch, or None."""
    i, rest = git_words(args)
    if i >= len(args) or args[i] not in ("checkout", "switch") or "--" in rest:
        return None
    names = [a for a in rest if not a.startswith("-")]
    made = {"-b", "-B", "-c", "-C", "--create", "--force-create", "--orphan"} & set(rest)
    if names and (made or git(where, "rev-parse", "-q", "--verify", f"refs/heads/{names[0]}")
                  or git(where, "rev-parse", "-q", "--verify", f"refs/remotes/origin/{names[0]}")):
        return names[0], names[1] if len(names) > 1 else "HEAD"
    return None


def config(where, key):
    return (git(where, "config", "--get", key) or "").strip()


def destinations(push, where, switched=None):
    """(remote, [(src, dst)]): the remote and the branches a push would
    update. A push with no refspec goes where the branch's push target says,
    so a feature branch that tracks main counts as a push to main. switched is
    the branch a checkout earlier in the command moves to."""
    branch = switched or (git(where, "symbolic-ref", "--short", "-q", "HEAD") or "").strip()
    remote = (push["remote"] or config(where, f"branch.{branch}.pushRemote") or config(where, "remote.pushDefault")
              or config(where, f"branch.{branch}.remote") or "origin")
    target = branch
    if not push["refspecs"] and branch:
        full = (git(where, "rev-parse", "--symbolic-full-name", f"{switched or ''}@{{push}}") or "").strip()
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
        dst = branch if dst in ("HEAD", "@") else dst.removeprefix("refs/").removeprefix("heads/")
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


ADD_DROPS = {"--patch", "--interactive", "--edit", "--quiet", "--verbose", "--dry-run"}


def need(out):
    """What git printed; a git that failed where it had to answer leaves the scan unfinished."""
    if out is None:
        raise OSError("git failed")
    return out


def check_add(where, rest):
    """git add: ask git what it would stage, then scan exactly that."""
    ddash = rest.index("--") if "--" in rest else len(rest)
    flags = [a for a in rest[:ddash] if a.startswith("-") and a not in ADD_DROPS]
    flags = [re.sub(r"^-([a-zA-Z]*)", lambda m: "-" + re.sub("[pieqv]", "", m.group(1)), a) if not a.startswith("--") else a
             for a in flags]
    flags = [a for a in flags if a != "-"]
    paths = [a for a in rest[:ddash] if not a.startswith("-")] + rest[ddash + 1:]
    home = os.path.expanduser("~")
    # a path only bash can name could be anything, so everything git could add is scanned
    paths = list(dict.fromkeys(":/" if unknown(os.path.expandvars(p)) else os.path.expandvars(expand_home(p, home))
                               for p in paths))
    top = (git(where, "rev-parse", "--show-toplevel") or "").strip() or where
    found, untracked = [], []
    missing = [p for p in paths if p != ":/" and not os.path.lexists(os.path.join(where, p)) and not set(p) & set("*?[:")]
    found += [f"it would commit {p}" for p in missing if SECRET_FILES.search(p)]  # the command may make it first
    paths_now = [p for p in paths if p not in missing]
    if paths and not paths_now:
        return found
    def dry_run(paths):
        return subprocess.run([*GIT, "-C", where, "add", "--dry-run", *flags, "--", *paths], capture_output=True,
                              encoding="utf-8", errors="replace", timeout=30)
    p = dry_run(paths_now)
    if p.returncode and "did not match any files" in p.stderr:
        p = dry_run([":/"])  # a glob the command may fill first: scan everything it could add
    out = p.stdout
    # an ignored path stops the real git add too; any other failure leaves it unread
    if p.returncode and "ignored by one of your" not in p.stderr:
        return found + ["the secret scan did not finish (git add --dry-run failed)"]
    staged = [line[4:].strip("'") for line in out.splitlines() if line.startswith("add ")]
    tracked = set(need(git(top, "ls-files", "-z", "--", *staged)).split("\0")) if staged else set()
    changed = [rel for rel in staged if rel in tracked]
    if changed:
        found += staged_findings(need(git(top, "diff", *DIFF, "--", *changed)))
    for rel in staged:
        full = os.path.join(top, rel)
        if rel not in tracked:
            try:
                with open(full, errors="replace") as f:
                    untracked.append((rel, f.read(2_000_000)))
            except IsADirectoryError:  # a repo inside this one: git records its commit, not its files
                untracked.append((rel, ""))
            except OSError:
                if os.path.islink(full):
                    untracked.append((rel, ""))
                else:
                    found.append(f"the secret scan did not finish ({rel} could not be read)")
    return found + staged_findings("", untracked)


COMMIT_VALUES = {"--message", "--file", "--author", "--date", "--reuse-message", "--reedit-message", "--fixup",
                 "--squash", "--template", "--cleanup", "--trailer"}


def check_commit(where, rest):
    """git commit: the index as it stands, plus tracked changes for -a or named paths."""
    short = "".join(a[1:] for a in rest if a.startswith("-") and not a.startswith("--"))
    diff = need(git(where, "diff", "--cached", *DIFF))
    if "--all" in rest or "a" in short:
        diff += need(git(where, "diff", *DIFF))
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
    paths = [":/" if unknown(p) else p for p in paths]
    if paths:  # git commit <paths> commits their working copies, staged or not
        diff += git(where, "diff", *DIFF, "HEAD", "--", *paths) or ""
    return staged_findings(diff)


def scan(cwd, remote, srcs, signed, follow=False):
    """Reasons to block, from one git log over every commit the pushed refs
    would send (each commit once, however many refs carry it), the messages
    of those commits, and the messages of the annotated tags going out."""
    fmt = "--format=%x00%H %G?" if signed else "--format=%x00%H"
    log = git(cwd, "log", "-p", "--no-renames", *DIFF, fmt,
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


STAGES = ("add", "stage", "commit", "push")
CURRENT = re.compile(r"(?:\$\(|`)\s*git\s+(?:branch\s+--show-current|rev-parse\s+--abbrev-ref\s+HEAD)\s*(?:\)|`)")


class Moves:
    """What earlier git commands on the line change in a repo before a push: the branch it is on (and what a
    new one starts from), what was merged, and the tags and branches made."""

    def __init__(self):
        self.on, self.merged, self.made = None, [], {}

    def follow(self, args, where):
        i, rest = git_words(args)
        sub, names = (args[i] if i < len(args) else ""), [a for a in rest if not a.startswith("-")]
        self.on = switched_to(args, where) or self.on
        if sub in ("merge", "rebase", "cherry-pick", "reset"):
            self.merged += names
        elif sub in ("tag", "branch"):
            self.made.update({names[0]: names[1] if len(names) > 1 else "HEAD"} if names else {})


def readable(sub, words, prefix):
    """git's words after its subcommand, with what bash would supply put in terms the checks read."""
    if sub in ("add", "stage"):
        fed = any(name_of(w) == "xargs" for w in prefix) or any(w.startswith("--pathspec-from-file") for w in words)
        return [w for w in words if not w.startswith("--pathspec-from-file")] + ([":/"] if fed else [])
    if sub == "commit":
        return words
    if sub == "push":
        words = ["HEAD" if CURRENT.fullmatch(w) else w for w in words]
        if any(w in ("--force", "--delete") or re.fullmatch(r"-[a-zA-Z]*[fd][a-zA-Z]*", w) for w in words):
            return words
    return without_substitutions(words)


def git_folders(args, places):
    """The folders git may work in, from its words and the folders the shell may be in: -C followed as a cd
    is. None is a folder only bash knows."""
    i, _ = git_words(args)
    for n, a in enumerate(args[:i]):
        if a == "-C" and n + 1 < len(args):
            places = [resolve_dir(args[n + 1], p) for p in places]
    return list(dict.fromkeys(places))


def is_repo(where):
    return where is not None and os.path.isdir(where) and git(where, "rev-parse", "--git-dir") is not None


def git_calls(segs, cwd):
    """(git's words, the repos it may work in, the Moves in each so far, unclear) for each git command.
    unclear: an add, commit or push in a folder only bash knows, or a repo this same command makes."""
    made, moves = False, {}
    for seg, places in follow(segs, cwd):
        made = made or (name_of(seg[0]) == "gh" and seg[1:3] in (["repo", "clone"], ["repo", "fork"], ["repo", "create"]))
        if name_of(seg[0]) != "git":
            continue
        args = seg[1:]
        wheres = git_folders(args, places)
        i, _ = git_words(args)
        sub = args[i] if i < len(args) else ""
        args = args[:i] + without_substitutions(args[i:i + 1]) + readable(sub, args[i + 1:], seg.prefix)
        repos = [w for w in wheres if is_repo(w)]
        elsewhere = any(a.startswith(("--git-dir", "--work-tree")) for a in args[:i]) or any(
            w.startswith(("GIT_DIR=", "GIT_WORK_TREE=")) for w in seg.prefix)
        unclear = sub in STAGES and (elsewhere or None in wheres or (made and not repos))
        made = made or sub in ("init", "clone", "worktree")
        yield args, repos, moves, unclear
        for where in repos:
            moves.setdefault(where, Moves()).follow(args, where)


def check_stage(args, where):
    """Reasons to stop a git add or git commit in the repo at where, git aliases expanded."""
    expanded = expand_alias(where, args) or args
    i, rest = git_words(expanded)
    sub = expanded[i] if i < len(expanded) else None
    if sub in ("add", "stage"):
        return check_add(where, rest)
    if sub == "commit":
        return check_commit(where, rest)
    return []


def find_push(args, where):
    """What git words push from the repo at where, git aliases expanded; UNREADABLE for a shell alias, else None."""
    expanded = expand_alias(where, args)
    return UNREADABLE if expanded is None else parse_push(expanded)


def names_git(text):
    return bool(re.search(r"\bgit\b[\s\S]*\b(add|commit|push)\b", text))


def check(command, cwd):
    got = read_command(command, names_git)
    if got is None:
        return UNPARSED if names_git(normalise(command)) else None
    for seg, places in follow(got.segs, cwd):
        reason = check_gh(seg, places)
        if reason:
            return reason
    for args, repos, moves, unclear in git_calls(got.segs, cwd):
        if unclear:
            return UNPARSED
        for where in repos:
            reasons = check_stage(args, where)
            if reasons:
                return Stage("; ".join(reasons))
            reason = check_push(args, where, moves.get(where) or Moves(), command)
            if reason:
                return reason
    return None


def check_gh(seg, places):
    """Why a gh repo create --push stops: it sends the whole history to a new remote."""
    if name_of(seg[0]) != "gh" or seg[1:3] != ["repo", "create"] or "--push" not in seg:
        return None
    source = next((a.split("=", 1)[1] for a in seg if a.startswith("--source=")), None)
    for flag in ("--source", "-s"):
        if flag in seg[:-1]:
            source = seg[seg.index(flag) + 1]
    wheres = [resolve_dir(source or ".", p) for p in places]
    if None in wheres:
        return UNPARSED
    reasons = [r for w in wheres if is_repo(w) for r in scan(w, "no-remote-yet", ["HEAD"], False)]
    return "; ".join(dict.fromkeys(reasons)) or None


def check_push(args, where, moves, command):
    """Why a push from the repo at where stops, or None."""
    push = find_push(args, where)
    if not push:
        return None
    if push == UNREADABLE:
        return "a git alias that runs a shell command, so what it pushes cannot be checked"
    branch, start = moves.on or (None, None)
    remote, pushes = destinations(push, where, branch)
    keep = protected(where)
    reasons = []
    if push["mirror"]:
        reasons.append("a mirror push, which would rewrite every remote branch")
    elif (push["force"] or push["delete"]) and any(map(unknown, push["refspecs"])):
        reasons.append("a force push to a branch only the shell knows")
    elif push["force"] and (push["all"] or any("*" in dst for _, dst in pushes)):
        reasons.append("a force push to every branch")
    for src, dst in pushes:
        if dst in keep and not src:
            reasons.append(f"a push that deletes {dst}")
        elif dst in keep and push["force"]:
            reasons.append(f"a force push to {dst}")
    srcs = ["--branches" if "*" in src else src for src, _ in pushes if src]
    def known(ref):
        return git(where, "rev-parse", "-q", "--verify", ref) is not None
    if branch:  # HEAD will be the branch an earlier checkout moves to, or makes
        srcs = [(branch if known(branch) else start) if s in (branch, "HEAD", "@") else s for s in srcs]
    srcs = [moves.made[s] if s in moves.made and not known(s) else s for s in srcs]
    srcs += [m for m in moves.merged if known(m)] if srcs else []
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
    return "; ".join(reasons) or None


def block(command, cwd):
    """The message that blocks this push, or None."""
    try:
        reason = check(command, cwd)
    except Exception as e:  # whatever stopped the scan, the command is unread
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
