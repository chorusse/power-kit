#!/usr/bin/env python3
"""PreToolUse guard: block recursive deletes of the filesystem root, the home
directory, a top-level system directory, a folder the user chose to protect,
or an ancestor of home or of a protected folder.

Run by bash_gate.py. Fails closed only when a command that mentions rm cannot
be parsed.
"""
import json
import os
import re

from shellparse import CLAUDE_HOME, expand_home, glob_root, name_of, operands, read_past_message, undo_store

PROTECTED = {"/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64",
             "/opt", "/proc", "/root", "/sbin", "/srv", "/sys", "/usr", "/var",
             "/Applications", "/Library", "/System", "/Users", "/Volumes"}


UNPARSED = object()
MAX_PLACES = 64


def is_recursive(args):
    for a in args:
        if a == "--":
            break
        if a in ("--recursive", "-r", "-R"):
            return True
        if a.startswith("-") and not a.startswith("--") and ("r" in a or "R" in a):
            return True
    return False


def resolve(target, home, cwd):
    """Absolute path an rm operand names. A glob counts as the folder it
    expands in, since rm -rf * there empties that folder."""
    t = glob_root(expand_home(target, home))
    if not os.path.isabs(t):
        t = os.path.join(cwd, t)
    return os.path.normpath(t)


def extra_protected():
    """Folders the user chose to protect: guard.json beside the kit's hooks,
    plus POWER_KIT_PROTECT (os.pathsep separated)."""
    paths = [p for p in os.environ.get("POWER_KIT_PROTECT", "").split(os.pathsep) if p]
    cfg = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "guard.json")
    try:
        with open(cfg) as f:
            paths += json.load(f).get("protect", [])
    except (OSError, ValueError, AttributeError):
        pass
    return [os.path.normpath(os.path.expanduser(p)) for p in paths]


def danger(target, home, cwd, extra=()):
    p = resolve(target, home, cwd)
    if p in PROTECTED:
        return p
    for keep in [os.path.normpath(home), *extra]:
        if p == keep or keep.startswith(p.rstrip("/") + "/"):
            return p
    return None


def find_deletes(args):
    """find with -delete, or -exec/-execdir running rm."""
    return "-delete" in args or any(a in ("-exec", "-execdir", "-ok", "-okdir") and i + 1 < len(args)
                                    and name_of(args[i + 1]) == "rm" for i, a in enumerate(args))


def find_starts(args):
    """find's start paths: the words before its first expression."""
    starts = []
    for a in args:
        if a.startswith("-") or a in ("(", "!", ")"):
            break
        starts.append(a)
    return starts or ["."]


def check(command, home, cwd, extra=()):
    """The protected path a recursive delete hits, UNPARSED, or None to allow.

    A relative operand is checked against every folder the command may be in
    by then (a cd inside a subshell does not move the outer shell), and a cd
    the guard cannot follow (cd -, popd) makes relative operands unreadable.
    """
    got = read_past_message(command)
    if got is None:
        return UNPARSED if re.search(r"\brm\b", command) else None
    segs, _ = got
    places = [cwd]
    for seg in segs:
        name, args = name_of(seg[0]), seg[1:]
        if name in ("cd", "pushd"):
            dest = operands(args)
            if not dest:
                places.append(home)
            elif dest[0] == "-" or "$" in os.path.expandvars(expand_home(dest[0], home)):
                places.append(None)
            else:
                # resolved from every folder the shell may be in; the old ones stay possible
                target = os.path.expandvars(expand_home(dest[0], home))
                places += [os.path.normpath(os.path.join(p, target)) for p in list(places) if p]
            places = list(dict.fromkeys(places))
            if len(places) > MAX_PLACES:
                places.append(None)  # too many ways the shell could have moved: unreadable
            continue
        if name == "popd":
            places.append(None)
            continue
        if name == "find":
            targets = find_starts(args) if find_deletes(args) else []
        elif name == "rm" and is_recursive(args):
            targets = operands(args)
            if not targets:
                return UNPARSED  # rm -r with nothing to judge: xargs or similar feeds it
        else:
            continue
        for a in targets:
            a = os.path.expandvars(expand_home(a, home))
            if "$" in a:
                return UNPARSED
            if os.path.isabs(a):
                hit = danger(a, home, "/", extra)
                if hit:
                    return hit
                continue
            if None in places:
                return UNPARSED
            for place in places:
                hit = danger(a, home, place, extra)
                if hit:
                    return hit
    return None


def block(command, cwd):
    """The message that blocks this command, or None."""
    home = os.environ.get("HOME", os.path.expanduser("~"))
    hit = check(command, home, cwd, extra_protected() + [undo_store(), CLAUDE_HOME])
    if not hit:
        return None
    first = (f"{hit} is protected, so the kit stopped this rm -rf." if hit != UNPARSED else
             "The kit could not read this command safely, so it stopped this rm.")
    return (f"{first} To go ahead, ask the user to run it in their terminal; to stop these checks, "
            "they can run power-kit disable guard-rm.")
