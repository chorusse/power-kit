#!/usr/bin/env python3
"""Undo: snapshot files before a destructive Bash command, restore on demand.

Run by bash_gate.py after the guards: it copies every file the command is
about to delete or overwrite into the snapshot store, and never blocks.

Covered: rm, mv onto an existing file, > truncation of an existing file, and
git reset --hard, checkout, restore and clean (every changed or untracked file
in the repo). Inside a git repo, any command that may write also gets a
whole-project snapshot before it and after it (treesnap.py, as a PostToolUse
hook, undo_after.py), so sed -i, find -delete, dd and scripts are covered there, for files
that are not ignored.

The store lives outside ~/.claude (POWER_KIT_UNDO_DIR, default
~/.local/share/power-kit/undo), so uninstalling the kit never deletes a
snapshot.
"""
import glob
import json
import os
import re
import shutil
import stat
import subprocess
import time

import shellparse
import treesnap
from shellparse import expand_home, name_of, operands, pending_dir, pending_path, redact, segments, undo_store

MAX_FILE = 50 * 1024 * 1024
MAX_TOTAL = 500 * 1024 * 1024
KEEP = 50
KEEP_TREES = 200  # snapshots holding only whole-project commits, which cost the store no copies
SNAP_ID = re.compile(r"^\d{8}T\d{6}\.\d{9}Z-\d+$")
ABANDONED = 600  # seconds before a snapshot folder with no manifest counts as abandoned
GIT_DESTRUCTIVE = {"reset": "--hard", "checkout": None, "restore": None, "clean": None}


def private_write(path, data):
    """Write bytes, or stream a file object, into a new 0600 file."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        if isinstance(data, bytes):
            f.write(data)
        else:
            shutil.copyfileobj(data, f)


def expand(word, cwd):
    word = os.path.expanduser(expand_home(word, os.path.expanduser("~")))
    path = word if os.path.isabs(word) else os.path.join(cwd, word)
    if any(c in word for c in "*?["):
        return glob.glob(path)
    return [os.path.normpath(path)]


def git_paths(cwd):
    try:
        top = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
        if top.returncode:
            return []
        root = top.stdout.strip()
        st = subprocess.run(["git", "-C", root, "status", "--porcelain", "-z",
                             "--untracked-files=all"],
                            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    paths = []
    for rec in st.stdout.split("\0"):
        if len(rec) > 3:
            paths.append(os.path.join(root, rec[3:]))
    return paths


def targets(command, cwd):
    """Paths the command may delete or overwrite, in order, deduplicated."""
    found = []
    for m in re.finditer(r"(?<![>&\d])>(?![>&])\s*([^\s;&|<>]+)", command):
        p = m.group(1).strip("'\"")
        if p != "/dev/null":
            found.extend(expand(p, cwd))
    try:
        segs = segments(command)
    except ValueError:
        segs = []
    for seg in segs:
        name, args = name_of(seg[0]), seg[1:]
        if name == "cd" and args:
            cwd = (expand(args[0], cwd) or [cwd])[0]
        elif name == "rm":
            for a in operands(args):
                found.extend(expand(a, cwd))
        elif name == "mv":
            ops = operands(args)
            if len(ops) >= 2:
                dest = (expand(ops[-1], cwd) or [None])[0]
                if dest and os.path.isdir(dest) and not os.path.islink(dest):
                    for src in ops[:-1]:
                        found.append(os.path.join(dest, os.path.basename(src.rstrip("/"))))
                elif dest:
                    found.append(dest)
        elif name == "git" and args:
            sub = next((a for a in args if not a.startswith("-")), None)
            if sub in GIT_DESTRUCTIVE:
                need = GIT_DESTRUCTIVE[sub]
                if need is None or need in args:
                    found.extend(git_paths(cwd))
    seen, out = set(), []
    for p in found:
        p = os.path.normpath(p)
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def walk(paths):
    """Yield every file, symlink and directory under the given paths."""
    for p in paths:
        if os.path.islink(p) or os.path.isfile(p):
            yield p
        elif os.path.isdir(p):
            yield p
            for dirpath, dirnames, filenames in os.walk(p):
                for d in dirnames:
                    full = os.path.join(dirpath, d)
                    yield full
                for f in filenames:
                    yield os.path.join(dirpath, f)


def snapshot(paths, command, cwd, reason="before", trees=None, notes=None):
    """Copy paths into a new snapshot, with whole-project trees ({root, before,
    after?}) alongside. Returns its id, or None if nothing existed. A tree whose
    commits cannot be held is left out, with why added to notes."""
    entries, skipped, total = [], [], 0
    ns = time.time_ns()
    sid = time.strftime("%Y%m%dT%H%M%S", time.gmtime(ns // 10**9)) + f".{ns % 10**9:09d}Z-{os.getpid()}"
    store = undo_store()
    os.makedirs(store, mode=0o700, exist_ok=True)
    os.chmod(store, 0o700)
    root = os.path.join(store, sid)
    files = os.path.join(root, "files")
    for i, p in enumerate(walk(paths)):
        try:
            st = os.lstat(p)
        except OSError:
            continue
        e = {"path": p, "mode": stat.S_IMODE(st.st_mode)}
        if stat.S_ISLNK(st.st_mode):
            e.update(kind="symlink", target=os.readlink(p))
        elif stat.S_ISDIR(st.st_mode):
            e["kind"] = "dir"
        elif stat.S_ISREG(st.st_mode):
            if st.st_size > MAX_FILE or total + st.st_size > MAX_TOTAL:
                skipped.append({"path": p, "reason": "it was too large to snapshot"})
                continue
            try:
                os.makedirs(files, mode=0o700, exist_ok=True)
                with open(p, "rb") as src:
                    private_write(os.path.join(files, str(i)), src)
            except OSError as err:
                skipped.append({"path": p, "reason": f"it could not be read: {err.strerror}"})
                continue
            e.update(kind="file", blob=str(i))
            total += st.st_size
        else:
            continue
        entries.append(e)
    if not entries and not skipped and not trees:
        return None
    os.makedirs(root, mode=0o700, exist_ok=True)
    manifest = {"id": sid, "time": ns / 1e9, "reason": reason, "command": redact(command),
                "cwd": cwd, "entries": entries, "skipped": skipped}
    if trees:
        failed = treesnap.keep_refs(sid, trees)  # held from the start, so a prune elsewhere cannot take them
        trees = [t for t in trees if t["root"] not in failed]  # unheld: a prune could empty it, so never offered
        if notes is not None:
            notes += failed.values()
        if trees:
            manifest["trees"] = trees
        elif not entries and not skipped:
            shutil.rmtree(root, ignore_errors=True)
            return None
    write_manifest(manifest)
    return sid


def write_manifest(m):
    private_write(os.path.join(undo_store(), m["id"], "manifest.json"), json.dumps(m, indent=1).encode())


def load(sid):
    with open(os.path.join(undo_store(), sid, "manifest.json")) as f:
        return json.load(f)


def finalize(sid, pending=None):
    """Take the after-snapshots a manifest is waiting for; drop trees the
    command left unchanged, and the manifest itself if nothing is left.
    pending is the note that pointed here, removed once this is done."""
    try:
        m = load(sid)
    except (OSError, ValueError):
        m = None
    if m:
        m = settle(sid, m)
    if pending:
        try:
            os.remove(pending)
        except OSError:
            pass
    return m


def settle(sid, m):
    """finalize's work on a loaded manifest: the manifest kept, or None when nothing is left."""
    trees, dropped = [], []
    for t in m.get("trees", []):
        try:
            changed = bool(t.get("after")) or treesnap.finish(t, MAX_FILE, "after " + m["command"])
        except treesnap.Skip:
            changed = True  # kept unfinished: a restore takes the after-snapshot then
        (trees if changed else dropped).append(t)
    treesnap.drop_refs(sid, dropped)
    if trees:
        m["trees"] = trees
        failed = treesnap.keep_refs(sid, trees)
        for t in trees:
            if t["root"] in failed:
                t.pop("after", None)  # its after commit is not held: a restore takes the after-snapshot then
    else:
        m.pop("trees", None)
    if not m["entries"] and not m["skipped"] and not trees:
        shutil.rmtree(os.path.join(undo_store(), sid), ignore_errors=True)
        return None
    write_manifest(m)
    return m


def finalize_stale(age=ABANDONED):
    """Finish snapshots whose after hook never came (the command failed or was
    stopped), once they are old enough that the command is surely over."""
    try:
        names = os.listdir(pending_dir())
    except FileNotFoundError:
        return
    old = time.time() - age
    for name in names:
        path = os.path.join(pending_dir(), name)
        try:
            if os.path.getmtime(path) <= old:
                after(path)
        except (OSError, treesnap.Skip, subprocess.SubprocessError):
            continue  # one bad note must not fail every later call


def listing():
    out = []
    try:
        names = sorted(n for n in os.listdir(undo_store()) if SNAP_ID.match(n))
    except FileNotFoundError:
        return out
    for n in names:
        try:
            out.append(load(n))
        except (OSError, ValueError):
            continue
    return out


def prune(keep=KEEP):
    """Keep the newest finished snapshots (ids sort by time). A folder with no
    manifest is a snapshot still being written, or one abandoned mid-write:
    it never counts, and goes once it is old enough to be abandoned."""
    store = undo_store()
    done, partial = [], []
    for name in sorted(n for n in os.listdir(store) if SNAP_ID.match(n)):
        (done if os.path.exists(os.path.join(store, name, "manifest.json")) else partial).append(name)
    files, trees = [], []
    for name in done if len(done) > min(keep, KEEP_TREES) else []:  # fewer than that: nothing to drop
        try:
            m = load(name)
        except (OSError, ValueError):
            m = {}
        (files if m.get("entries") or m.get("skipped") or not m.get("trees") else trees).append((name, m))
    old = time.time() - ABANDONED
    gone = files[:max(len(files) - keep, 0)] + trees[:max(len(trees) - KEEP_TREES, 0)]
    for name, m in gone:
        treesnap.drop_refs(name, m.get("trees", []))
        shutil.rmtree(os.path.join(store, name), ignore_errors=True)
    treesnap.collect([t["root"] for _, m in gone for t in m.get("trees", [])])
    for name in partial:
        if os.path.getmtime(os.path.join(store, name)) < old:
            shutil.rmtree(os.path.join(store, name), ignore_errors=True)


def restore(sid=None):
    """Put a snapshot's files back. The current state of those paths is
    snapshotted first, so a restore can itself be undone. Returns
    (pre_restore_id, report lines)."""
    snaps = listing()
    if sid is None:
        before = [s for s in snaps if s.get("reason") == "before"]
        if not before:
            raise LookupError("no snapshots to restore")
        m = before[-1]
    else:
        m = next((s for s in snaps if s["id"] == sid), None)
    if m is None:
        raise LookupError(f"no snapshot {sid}")
    if any(not t.get("after") for t in m.get("trees", [])):
        m = finalize(m["id"]) or {**m, "entries": [], "skipped": [], "trees": []}
    trees = m.get("trees", [])
    current, notes = treesnap.snapshot_repos([t["root"] for t in trees], f"before restore {m['id']}", MAX_FILE)
    if notes:
        raise RestoreRefused("restore refused: " + "; ".join(notes))
    for t in trees:
        try:
            treesnap.check_restore(t, current[t["root"]][0])
        except treesnap.Skip as e:
            raise RestoreRefused(str(e))
    allp = {e["path"] for e in m["entries"]}
    tops = [p for p in allp if os.path.dirname(p) not in allp]
    pre_trees = [{"root": t["root"], "before": current[t["root"]][0]} for t in trees]
    pre = snapshot([p for p in sorted(tops) if os.path.lexists(p)],
                   f"restore {m['id']}", m["cwd"], reason="pre-restore", trees=pre_trees)
    for t in trees:
        try:
            treesnap.restore_paths(t)
        except (treesnap.Skip, OSError, subprocess.SubprocessError) as e:
            raise RestoreRefused(f"restore stopped partway ({e}). The files as they were just before it are in "
                                 f"snapshot {pre}: power-kit undo restore {pre}")
    root = os.path.join(undo_store(), m["id"], "files")
    for e in sorted(m["entries"], key=lambda e: e["path"].count(os.sep)):
        p = e["path"]
        if e["kind"] == "dir":
            if os.path.lexists(p) and not os.path.isdir(p):
                os.remove(p)
            os.makedirs(p, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p)
        elif os.path.lexists(p):
            os.remove(p)
        if e["kind"] == "symlink":
            os.symlink(e["target"], p)
        else:
            shutil.copyfile(os.path.join(root, e["blob"]), p)
            os.chmod(p, e["mode"])
    for e in sorted(m["entries"], key=lambda e: -e["path"].count(os.sep)):
        if e["kind"] == "dir":
            os.chmod(e["path"], e["mode"])
    if pre and pre_trees:
        finalize(pre)
    prune()  # only now: pruning earlier could take the snapshot being restored
    report = [f"No copy of {s['path']}: {s['reason']}" for s in m["skipped"]]
    return pre, report


class RestoreRefused(LookupError):
    pass


def watch(command, cwd):
    """Snapshot what the command may destroy. Never blocks; returns a note for
    Claude when some files could not be saved."""
    active = shellparse.ACTIVE
    finalize_stale()
    files = active is None or "undo" in active
    paths = [p for p in targets(command, cwd) if os.path.lexists(p)] if files else []
    trees, notes = [], []
    if (active is None or "undo-projects" in active) and treesnap.may_write(command):
        done, notes = treesnap.snapshot_repos(treesnap.repos(command, cwd), command, MAX_FILE)
        trees = [{"root": r, "before": c, "oversize": big} for r, (c, big) in done.items()]
    sid = snapshot(paths, command, cwd, trees=trees, notes=notes) if paths or trees else None
    missed = []
    if sid:
        m = load(sid)
        missed = m["skipped"]
        if m.get("trees"):
            os.makedirs(pending_dir(), mode=0o700, exist_ok=True)
            private_write(pending_path((shellparse.CALL or {}).get("tool_use_id") or sid), sid.encode())
        prune()
    out = []
    if missed:
        n = len(missed)
        out.append(f"power-kit undo: no snapshot for {n} file{'s' if n != 1 else ''}, including "
                   f"{treesnap.quoted(missed[0]['path'])}. If this command removes them, undo cannot restore them.")
    out += [f"power-kit undo: {n}." for n in notes]
    return " ".join(out) or None


def after(path):
    """PostToolUse: take the after-snapshot the note at path is waiting for."""
    try:
        with open(path) as f:
            sid = f.read().strip()
    except OSError:
        return
    finalize(sid, path)

