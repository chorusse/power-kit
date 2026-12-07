"""Whole-project snapshots for undo: before a Bash command that may write
inside a git repo, and again after it, the repo's files go into a shadow git
store under the undo store, so a restore can put back exactly the paths that
command changed, whatever changed them (sed -i, find -delete, dd, a script).

The shadow store has its own git dir and index; nothing in the user's .git is
ever written. To start fast on a big repo, a new store copies the repo's
index once and borrows its objects read-only (objects/info/alternates), so
only changed files get hashed. Content the repo holds only outside its
commits (staged, then dropped) is copied into the store, since the repo's own
gc may delete it; committed content stays borrowed, and a restore checks that
every object it needs is readable before it writes anything. Snapshots are
separate commits, so pruning one frees its objects. Secret-looking files
(.env and the like) are left out. A snapshot that times out puts that repo on
a one-hour pause instead of slowing every command. Ignored files and files over the size
cap are not in these snapshots (undo's per-file copies still cover what rm,
mv and > name). Git keeps content and the executable bit, not other modes.
"""
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import zlib

from shellparse import SECRET_FILES, expand_home, follow_cd, name_of, operands, redact, segments, undo_store

TIMEOUT = 20
PAUSE = 3600  # seconds a repo is skipped after a snapshot timed out
GRACE = "1.hour.ago"  # objects younger than this survive a collect: one may belong to a snapshot being made
LOCK_WAIT = 3.0
COLLECT_EVERY = 3600  # seconds between collects of one store; GRACE makes collecting oftener pointless
READ_ONLY = set("""ls cat head tail less more grep egrep fgrep rg ag wc echo printf pwd which type
file stat du df ps date true false test [ diff cmp uniq cut tr jq column basename dirname realpath
readlink id whoami uname hostname tree cd pushd popd sleep man help nl od xxd hexdump md5sum
sha1sum sha256sum env printenv history""".split())
GIT_READ_ONLY = {"status", "log", "diff", "show", "rev-parse", "ls-files", "blame", "grep",
                 "describe", "shortlog", "reflog", "fetch", "cat-file", "ls-tree", "rev-list"}
FIND_WRITES = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}


class Skip(Exception):
    """A repo whose snapshot could not be taken; the message is for Claude."""


def quoted(path):
    """A path as data in a note for Claude: JSON-quoted, control characters escaped, cut short."""
    q = json.dumps(path)
    return q if len(q) <= 120 else q[:117] + '..."'


def may_write(command):
    """False only when every part of the command is known not to write files."""
    if re.search(r"(?<![>&\d])>(?![&])\s*(?!/dev/null\b)[^\s&|;]", command) or re.search(r"\btee\b", command):
        return True
    try:
        segs = segments(command)
    except ValueError:
        return True
    for seg in segs:
        name, args = name_of(seg[0]), seg[1:]
        if name == "find":
            if FIND_WRITES & set(args):
                return True
        elif name == "sed":
            if any(a == "--in-place" or a.startswith("--in-place=") or re.fullmatch(r"-[a-zA-Z]*i.*", a)
                   for a in args):
                return True
        elif name == "git":
            sub = next((a for a in args if not a.startswith("-")), None)
            if sub not in GIT_READ_ONLY:
                return True
        elif name not in READ_ONLY:
            return True
    return False


def candidate_dirs(command, cwd):
    """Folders the command may write in: where it starts, every cd, and the
    folder of each operand that names a path."""
    dirs = [cwd]
    try:
        segs = segments(command)
    except ValueError:
        return dirs
    here, home = cwd, os.path.expanduser("~")
    for seg in segs:
        name, args = name_of(seg[0]), seg[1:]
        if name in ("cd", "pushd") and args:
            here = follow_cd(here, args)
            dirs.append(here)
            continue
        for a in operands(args):
            a = expand_home(a, home)
            if "/" in a and "$" not in a:
                p = os.path.normpath(os.path.join(here, a))
                dirs.append(p if os.path.isdir(p) else os.path.dirname(p))
    return list(dict.fromkeys(dirs))


def repo_git(root, *args):
    """Read-only git in the user's repo: stdout, or None when git fails."""
    try:
        p = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=TIMEOUT,
                           env=clean_env())
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def toplevel(path):
    while path and not os.path.isdir(path):
        path = os.path.dirname(path)
    root = (repo_git(path, "rev-parse", "--show-toplevel") or "").strip() if path else ""
    return os.path.realpath(root) if root else None


def repos(command, cwd):
    out = []
    for d in candidate_dirs(command, cwd):
        root = toplevel(d)
        if root and root not in out and not root.startswith(os.path.realpath(undo_store())):
            out.append(root)
    return out


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="power-kit", GIT_AUTHOR_EMAIL="undo@power-kit",
               GIT_COMMITTER_NAME="power-kit", GIT_COMMITTER_EMAIL="undo@power-kit", **extra)
    return env


class Shadow:
    """The shadow store for one repo, held under its lock."""

    def __init__(self, root):
        self.root = root
        key = hashlib.sha256(root.encode()).hexdigest()[:16]
        self.dir = os.path.join(undo_store(), "trees", key)
        self.env = clean_env(GIT_DIR=self.dir, GIT_WORK_TREE=root, GIT_INDEX_FILE=os.path.join(self.dir, "index"))

    def git(self, *args, stdin=None, check=True):
        try:
            p = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "advice.addEmbeddedRepo=false",
                                "-c", "core.autocrlf=false", "-c", "core.fsmonitor=false", "-c", "gc.auto=0", *args],
                               input=stdin, capture_output=True, env=self.env, timeout=TIMEOUT, cwd=self.root)
        except subprocess.TimeoutExpired:
            with open(os.path.join(self.dir, "power-kit-slow"), "w"):
                pass
            raise Skip(f"no whole-project snapshot of {quoted(self.root)}: git took over {TIMEOUT}s; "
                       f"skipping this repo for an hour")
        except OSError:
            raise Skip(f"no whole-project snapshot of {quoted(self.root)}: git could not run")
        if check and p.returncode:
            with open(os.path.join(self.dir, "power-kit-last-error"), "wb") as f:
                f.write(p.stderr[:4000])  # kept for debugging; never shown to Claude, since it can carry repo text
            raise Skip(f"no whole-project snapshot of {quoted(self.root)}: git failed (see power-kit-last-error "
                       "in the undo store)")
        return p.stdout.decode(errors="surrogateescape")

    def __enter__(self):
        os.makedirs(os.path.dirname(self.dir), mode=0o700, exist_ok=True)
        fresh = not os.path.isdir(self.dir)
        if fresh:
            subprocess.run(["git", "init", "-q"], capture_output=True, env=clean_env(GIT_DIR=self.dir),
                           timeout=TIMEOUT, check=True)
            with open(os.path.join(self.dir, "power-kit-root"), "w") as f:
                f.write(self.root + "\n")
        os.chmod(self.dir, 0o700)
        slow = os.path.join(self.dir, "power-kit-slow")
        if os.path.exists(slow) and time.time() - os.path.getmtime(slow) < PAUSE:
            raise Skip(f"no whole-project snapshot of {quoted(self.root)}: paused for an hour after a snapshot timed out")
        self.lock = open(os.path.join(self.dir, "power-kit.lock"), "w")
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    self.lock.close()
                    raise Skip(f"no whole-project snapshot of {quoted(self.root)}: another snapshot held it")
                time.sleep(0.05)
        if fresh:
            self.seed()
        return self

    def seed(self):
        """Borrow the repo's objects and start from a copy of its index."""
        try:
            common, index = (repo_git(self.root, "rev-parse", "--path-format=absolute", "--git-common-dir",
                                      "--git-path", "index") or "\n").split("\n")[:2]
            if not os.path.isdir(os.path.join(common, "objects")):
                return
            os.makedirs(os.path.join(self.dir, "objects", "info"), exist_ok=True)
            with open(os.path.join(self.dir, "objects", "info", "alternates"), "w") as f:
                f.write(os.path.join(common, "objects") + "\n")
            if os.path.isfile(index):
                shutil.copyfile(index, os.path.join(self.dir, "index"))
                if subprocess.run(["git", "ls-files", "-z"], env=self.env, capture_output=True,
                                  timeout=TIMEOUT).returncode:
                    os.remove(os.path.join(self.dir, "index"))  # an index git here cannot read: start empty
        except (OSError, ValueError, subprocess.SubprocessError, Skip):
            try:
                os.remove(os.path.join(self.dir, "index"))
            except OSError:
                pass

    def __exit__(self, *exc):
        self.lock.close()

    def sync_excludes(self):
        """The repo's own info/exclude applies here too, wherever git keeps it
        (a linked worktree or a submodule keeps it outside root/.git)."""
        src = (repo_git(self.root, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude") or "").strip()
        data = b""
        if src and os.path.exists(src):
            try:
                with open(src, "rb") as f:
                    data = f.read()
            except OSError:
                raise Skip(f"no whole-project snapshot of {quoted(self.root)}: its info/exclude cannot be read, "
                           "so files it hides would be snapshotted")
        mine = os.path.join(self.dir, "info", "exclude")
        try:
            with open(mine, "rb") as f:
                if f.read() == data:
                    return
        except OSError:
            os.makedirs(os.path.dirname(mine), exist_ok=True)
        with open(mine, "wb") as f:
            f.write(data)

    def take(self, message, max_file):
        """Commit the work tree as it is now. Returns (commit, oversize paths);
        reuses the last commit when nothing changed."""
        self.sync_excludes()
        listed = self.git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
        big, secret = [], []
        for rel in filter(None, dict.fromkeys(listed)):
            if SECRET_FILES.search(rel):
                secret.append(rel)
                continue
            try:
                st = os.lstat(os.path.join(self.root, rel))
            except OSError:
                continue
            if st.st_size > max_file and not stat.S_ISLNK(st.st_mode):
                big.append(rel)
        left_out = big + secret
        self.git("add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul",
                 stdin=b".\0" + (spec(left_out, "top,literal,exclude") if left_out else b""))
        if left_out:
            self.git("rm", "-q", "--cached", "--ignore-unmatch", "--pathspec-from-file=-", "--pathspec-file-nul",
                     stdin=spec(left_out))
        tree = self.git("write-tree").strip()
        self.own_uncommitted(tree)
        last = self.git("rev-parse", "refs/power-kit/head", "refs/power-kit/head^{tree}", check=False).split()
        if len(last) == 2 and last[1] == tree:
            return last[0], big
        # no parent: each snapshot stands alone, so dropping its ref frees what only it held
        commit = self.git("commit-tree", "--no-gpg-sign", tree, "-m", redact(message)[:500] or "snapshot").strip()
        self.git("update-ref", "refs/power-kit/head", commit)
        return commit, big

    def hold(self, sid, side, commit):
        """Keep one side of a snapshot from being pruned; each repo has its own store, so a name per side is enough."""
        self.git("update-ref", f"refs/power-kit/snaps/{sid}/{side}", commit)

    def own_uncommitted(self, tree):
        """Copy into this store every blob of the tree that the repo's HEAD
        does not hold and that this store does not already hold: the repo may
        have it only as staged-then-dropped content, which its gc deletes."""
        base = (repo_git(self.root, "rev-parse", "-q", "--verify", "HEAD^{tree}") or "").strip()
        if base:
            raw = self.git("diff-tree", "-r", "-z", "--no-renames", base, tree).split("\0")
            ids = [raw[i].split()[3] for i in range(0, len(raw) - 1, 2)
                   if raw[i].startswith(":") and raw[i].split()[4] in ("A", "M", "T")
                   and raw[i].split()[1] != "160000"]
        else:
            ids = [line.split()[2] for line in self.git("ls-tree", "-r", "-z", tree).split("\0")
                   if line and line.split()[1] == "blob"]
        need = [i for i in dict.fromkeys(ids) if not os.path.exists(self.loose(i))]
        if not need:
            return
        out = subprocess.run(["git", "cat-file", "--batch"], input="\n".join(need).encode() + b"\n",
                             capture_output=True, env=self.env, timeout=TIMEOUT, cwd=self.root).stdout
        pos = 0
        while pos < len(out):
            nl = out.index(b"\n", pos)
            head = out[pos:nl].split()
            if len(head) < 3:  # "<id> missing": nothing to copy; a restore will refuse it
                pos = nl + 1
                continue
            size = int(head[2])
            data = out[nl + 1:nl + 1 + size]
            pos = nl + 1 + size + 1
            self.write_loose(head[0].decode(), data)

    def loose(self, oid):
        return os.path.join(self.dir, "objects", oid[:2], oid[2:])

    def write_loose(self, oid, data):
        body = b"blob %d\0" % len(data) + data
        if hashlib.sha1(body).hexdigest() != oid:
            return
        path = self.loose(oid)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + f".tmp{os.getpid()}"
        with open(tmp, "wb") as f:
            f.write(zlib.compress(body))
        os.chmod(tmp, 0o444)
        os.replace(tmp, path)

    def collect(self):
        """Delete objects no snapshot holds any more (an hour's grace for one
        being made), at most once per COLLECT_EVERY."""
        stamp = os.path.join(self.dir, "power-kit-collected")
        if os.path.exists(stamp) and time.time() - os.path.getmtime(stamp) < COLLECT_EVERY:
            return
        self.git("prune", f"--expire={GRACE}", check=False)
        with open(stamp, "w"):
            pass

    def changed(self, before, after):
        """{path: status} for the paths that differ; A means before did not hold it."""
        out = self.git("diff-tree", "-r", "-z", "--name-status", "--no-renames", before, after).split("\0")
        return {out[i + 1]: out[i] for i in range(0, len(out) - 1, 2)}

    def missing(self, specs):
        """Which of the rev:path specs this store cannot read."""
        if not specs:
            return []
        out = self.git("cat-file", "--batch-check", stdin="\n".join(specs).encode() + b"\n", check=False)
        return [s for s, line in zip(specs, out.splitlines()) if line.endswith(" missing")]


def each(roots, work):
    """Run work on each repo's store in turn; a repo whose store or git fails
    is passed over, so one bad store never costs the snapshot or the others.
    Returns {root: why} for the repos passed over."""
    failed = {}
    for root in dict.fromkeys(roots):
        try:
            with Shadow(root) as sh:
                work(sh)
        except Skip as e:
            failed[root] = str(e)
        except (OSError, subprocess.SubprocessError) as e:
            failed[root] = f"no whole-project snapshot of {quoted(root)}: {type(e).__name__}"
    return failed


def snapshot_repos(roots, message, max_file):
    """{root: (commit, oversize)} for each repo snapshotted, and notes for the rest."""
    done, notes = {}, []
    for root in roots:
        try:
            with Shadow(root) as sh:
                done[root] = sh.take(message, max_file)
        except Skip as e:
            notes.append(str(e))
        except (OSError, subprocess.SubprocessError) as e:
            notes.append(f"no whole-project snapshot of {quoted(root)}: {type(e).__name__}")
    return done, notes


def finish(sid, tree, max_file, message):
    """Take and hold the after-snapshot for one manifest tree entry in one visit to its store.
    Returns True when the command changed it. An after commit that cannot be held is left
    out of the entry, so it is never offered; a restore takes the after-snapshot then."""
    with Shadow(tree["root"]) as sh:
        after, _ = sh.take(message, max_file)
        if after == tree["before"]:
            return False
        try:
            sh.hold(sid, "after", after)
        except (Skip, OSError, subprocess.SubprocessError):
            return True  # not held, so not recorded
        tree["after"] = after
        return True


def hold_before(sid, trees):
    """Hold a snapshot's before commits; finish() holds each after. Returns {root: why} for the repos not held."""
    before = {t["root"]: t["before"] for t in trees}
    return each(before, lambda sh: sh.hold(sid, "before", before[sh.root]))


def collect(roots):
    each(roots, Shadow.collect)


def drop_refs(sid, trees):
    def drop(sh):
        refs = sh.git("for-each-ref", "--format=%(refname)", f"refs/power-kit/snaps/{sid}/").split()
        if refs:
            sh.git("update-ref", "--stdin", stdin="".join(f"delete {r}\n" for r in refs).encode())
    each((t["root"] for t in trees), drop)


def check_restore(tree, current):
    """Refuse, before anything is touched, a restore that would overwrite or
    remove a file on disk that current (the work tree as it is now) does not
    hold: an ignored file, or one too big to snapshot, would be lost."""
    with Shadow(tree["root"]) as sh:
        paths = sh.changed(tree["before"], tree["after"])
        on_disk = [p for p in paths if os.path.lexists(os.path.join(sh.root, p))]
        unsaved = [s.split(":", 1)[1] for s in sh.missing([f"{current}:{p}" for p in on_disk])]
        missing = [s.split(":", 1)[1] for s in sh.missing([f"{tree['before']}:{p}" for p, st in paths.items()
                                                           if st != "A"])]
    if unsaved:
        raise Skip(f"restore refused: {len(unsaved)} file(s) in {quoted(tree['root'])} would be overwritten with no "
                   f"copy saved, including {quoted(unsaved[0])} (ignored or too large)")
    if missing:
        raise Skip(f"restore refused, nothing changed: the snapshot's copy of {quoted(missing[0])} and "
                   f"{len(missing) - 1} other file(s) is gone (the repo's own gc removed what it borrowed)")


def restore_paths(tree):
    """Put the paths the command changed back to how they were before it.
    Returns the paths, relative to the repo."""
    with Shadow(tree["root"]) as sh:
        paths = sh.changed(tree["before"], tree["after"])
        put = [p for p, st in paths.items() if st != "A"]
        gone = [p for p, st in paths.items() if st == "A"]
        if put:
            sh.git("checkout", tree["before"], "--pathspec-from-file=-", "--pathspec-file-nul", stdin=spec(put))
        for rel in gone:
            full = os.path.join(sh.root, rel)
            if os.path.lexists(full) and not os.path.isdir(full):
                os.remove(full)
        if gone:
            sh.git("rm", "-q", "--cached", "--ignore-unmatch", "--pathspec-from-file=-", "--pathspec-file-nul",
                   stdin=spec(gone))
        return list(paths)


def spec(paths, magic="top,literal"):
    return ("\0".join(f":({magic}){p}" for p in paths) + "\0").encode("utf-8", "surrogateescape")
