"""Always on in the gate: Claude may not turn the kit off. Running power-kit
disable or uninstall, or removing, moving, copying over, editing in place or
redirecting onto the kit's folder, the Claude home or the settings files, is
the user's to do in their own terminal.

It stops the common spellings, including interpreters, find -delete and
variable indirection; it is not a sandbox. The Bash matcher only sees Bash
calls; Edit and Write on the kit's folder are denied in the installed settings.
"""
import os
import re

from shellparse import CLAUDE_HOME as HOME, KIT, expand_home, follow_cd, glob_root, name_of, operands, read_past_message

SETTINGS = {os.path.join(HOME, "settings.json"), os.path.join(HOME, "settings.local.json")}
TURN_OFF = {"disable", "uninstall"}
WRITERS = {"rm", "mv", "cp", "tee", "truncate", "chmod", "chown", "ln", "install", "rsync", "dd", "sed",
           "unlink", "shred", "rmdir"}
INTERPRETERS = re.compile(r"(python[0-9.]*|perl|ruby|node|php)$")
MESSAGE = ("power-kit is locked against Claude: only the user can change, disable or remove it. "
           "Ask the user to run it in their terminal.")


def locked(path, cwd):
    """The kit's folder or anything in it, the Claude home itself, or a settings
    file; a glob counts as the folder it expands in."""
    p = glob_root(os.path.expandvars(expand_home(path, os.path.expanduser("~"))))
    p = os.path.realpath(os.path.join(cwd, p))
    return p in SETTINGS or p in (KIT, HOME) or p.startswith(KIT + os.sep)


def mentions(command):
    """The command names the kit's folder or the Claude home, by path."""
    return any(s in command for s in (KIT, HOME, "~/.claude", "$HOME/.claude", "${HOME}/.claude"))


def block(command, cwd):
    got = read_past_message(command)
    if got is None:
        return MESSAGE if mentions(command) else None
    # mentions() below still reads the whole command: a later step can read a path back out of the message
    segs, text = got
    for m in re.finditer(r">>?\s*([^\s;&|<>]+)", text):
        if locked(m.group(1).strip("'\""), cwd):
            return MESSAGE
    for seg in segs:
        name, args = name_of(seg[0]), seg[1:]
        if name == "cd" and args:
            cwd = follow_cd(cwd, args)
            continue
        if INTERPRETERS.match(name) and args and args[0] != "-m" and name_of(args[0]) != "power-kit":
            if mentions(command) and any(re.fullmatch(r"-[A-Za-z]*[cei][A-Za-z]*", a) for a in args):
                return MESSAGE
        if name.startswith("python"):
            args = args[next((i for i, a in enumerate(args) if name_of(a) == "power-kit"), len(args)):]
            name, args = (name_of(args[0]), args[1:]) if args else (name, [])
        if name.startswith("$") and (mentions(command) or re.search(r"\bpower-kit\b", command)):
            return MESSAGE
        if name == "find" and mentions(command) and {"-delete", "-exec", "-execdir", "-ok", "-okdir"} & set(args):
            return MESSAGE
        if name == "power-kit":
            if TURN_OFF & set(operands(args)):
                return MESSAGE
            continue
        if name in WRITERS:
            if any(locked(a, cwd) for a in operands(args)):
                return MESSAGE
            if mentions(command) and any("$" in a or "`" in a for a in operands(args)):
                return MESSAGE
    return None
