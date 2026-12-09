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

from shellparse import CLAUDE_HOME as HOME, KIT, expand_home, follow, glob_root, name_of, operands, read_command, unknown

SETTINGS = {os.path.join(HOME, "settings.json"), os.path.join(HOME, "settings.local.json")}
SETTINGS |= {os.path.realpath(p) for p in SETTINGS}  # a dotfiles folder may hold the real file
TURN_OFF = {"disable", "uninstall"}
WRITERS = {"rm", "mv", "cp", "tee", "truncate", "chmod", "chown", "ln", "install", "rsync", "dd", "sed",
           "unlink", "shred", "rmdir"}
TURNS_OFF = re.compile(r"\bpower-kit\b[^\n;|&]*\b(disable|uninstall)\b")
INTERPRETERS = re.compile(r"(python[0-9.]*|perl|ruby|node|php)$")
_HOME = "(?:%s)" % "|".join(map(re.escape, (HOME, "~/.claude", "$HOME/.claude", "${HOME}/.claude")))
_FILES = r"(?:settings(?:\.local)?\.json|power-kit)\b"
# a locked path as code spells it: whole, or joined from '.claude' and 'settings.json'
NAMED = re.compile(rf"{_HOME}/{_FILES}|{_HOME}/?['\"]|\.claude['\"]?[\s,/+)]{{1,6}}['\"]/?{_FILES}")
WRITES = re.compile(r"write|dump|rmtree|remove|unlink|rename|replace\(|move|copy|truncate|symlink|chmod"
                    r"|['\"][wax]b?\+?['\"]|['\"]r\+|\bsystem\b|subprocess")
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
    got = read_command(command, mentions)
    if got is None:
        return MESSAGE if mentions(command) or TURNS_OFF.search(command) else None
    # mentions() below still reads the whole command: a later step can read a path back out of the message
    for m in re.finditer(r">>?\s*([^\s;&|<>]+)", got.text):
        if locked(m.group(1).strip("'\""), cwd):
            return MESSAGE
    for seg, places in follow(got.segs, cwd):
        name, args = name_of(seg[0]), seg[1:]
        here = [p for p in places if p] or [cwd]
        if any(">" in op and locked(target, p) for op, target in seg.redirects for p in here):
            return MESSAGE
        if INTERPRETERS.match(name) and args and args[0] != "-m" and name_of(args[0]) != "power-kit":
            if mentions(command) and any(re.fullmatch(r"-[A-Za-z]*[cei][A-Za-z]*", a) for a in args):
                return MESSAGE
        # python3 - <<EOF: the code is the heredoc
        if (INTERPRETERS.match(name) and any(op in ("<<", "<<-", "<<<") for op, _ in seg.redirects)
                and operands(args)[:1] in ([], ["-"]) and NAMED.search(command)
                and WRITES.search(command[command.index("<<"):])):
            return MESSAGE
        if name.startswith("python"):
            args = args[next((i for i, a in enumerate(args) if name_of(a) == "power-kit"), len(args)):]
            name, args = (name_of(args[0]), args[1:]) if args else (name, [])
        if name.startswith(("$", "`")) and (mentions(command) or re.search(r"\bpower-kit\b", command)):
            return MESSAGE
        if name == "find" and mentions(command) and {"-delete", "-exec", "-execdir", "-ok", "-okdir"} & set(args):
            return MESSAGE
        if name == "power-kit":
            if TURN_OFF & set(operands(args)):
                return MESSAGE
            continue
        if name in WRITERS:
            if any(locked(a, p) for a in operands(args) for p in here):
                return MESSAGE
            if mentions(command) and any(map(unknown, operands(args))):
                return MESSAGE
    return None
