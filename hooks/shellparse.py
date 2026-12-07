"""Shell command parsing shared by the kit's Bash hooks: split a command
string into simple commands (unwrapping sh -c and eval, prefix words
dropped), pick out operands, expand the home directory, and read the hook's
Bash call from stdin."""
import json
import os
import re
import shlex
import sys

# Prefix commands, each with the options that take a separate value.
PREFIXES = {"sudo": {"-u", "-g", "-h", "-p", "-C", "-U", "-r", "-t", "-D"}, "doas": {"-u", "-C"},
            "command": set(), "builtin": set(), "exec": {"-a"}, "nice": {"-n"}, "nohup": set(),
            "time": {"-f", "-o"}, "env": {"-u", "-C", "-S"}, "busybox": set(),
            "xargs": {"-I", "-n", "-P", "-L", "-s", "-d", "-a", "-E"}, "ionice": {"-c", "-n", "-p"},
            "stdbuf": {"-i", "-o", "-e"}, "timeout": {"-s", "-k"}}
TAKES_POSITIONAL = {"timeout"}  # timeout DURATION COMMAND
RESERVED = {"if", "then", "elif", "else", "fi", "do", "done", "while", "until", "!", "{", "}",
            "case", "esac", "time"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
SECRET_FILES = re.compile(r"(^|/)(\.env(\.(?!example$|sample$|template$)[^/]*)?|id_rsa|id_ed25519|[^/]*\.pem"
                          r"|[^/]*\.p12|credentials\.json)$")
PLACEHOLDER = r"(?!(?:password|passwd|pass|secret|changeme|example|xxx+|\*+|\.\.\.)@)(?![$<{])"
SECRETS = [(label, re.compile(pat)) for label, pat in [
    ("private key", r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    ("AWS access key", r"\bA(?:KIA|SIA)[0-9A-Z]{16}\b"),
    ("GitHub token", r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{60,}"),
    ("GitLab token", r"\bglpat-[A-Za-z0-9_-]{20,}"),
    ("Anthropic key", r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    ("OpenAI key", r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{32,}"),
    ("Slack token", r"\bxox[abprse]-[A-Za-z0-9-]{10,}"),
    ("Slack webhook", r"https://hooks\.slack\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]{16,}"),
    ("Discord webhook", r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]{30,}"),
    ("Google API key", r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ("Google OAuth secret", r"\bGOCSPX-[A-Za-z0-9_-]{28}\b"),
    ("Stripe live key", r"\b(?:sk|rk)_live_[0-9A-Za-z]{24,}"),
    ("npm token", r"\bnpm_[A-Za-z0-9]{36}\b"),
    ("PyPI token", r"\bpypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{50,}"),
    ("SendGrid key", r"\bSG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}\b"),
    ("Hugging Face token", r"\bhf_[A-Za-z0-9]{34,}\b"),
    ("Shopify token", r"\bshp(?:at|ss|ca|pa)_[a-fA-F0-9]{32}\b"),
    ("DigitalOcean token", r"\bdo[por]_v1_[a-f0-9]{64}\b"),
    ("Databricks token", r"\bdapi[a-f0-9]{32}\b"),
    ("Telegram bot token", r"\b\d{8,10}:AA[0-9A-Za-z_-]{33}\b"),
    ("Azure storage key", r"AccountKey=[A-Za-z0-9+/]{86}==" ),
    ("database URL with a password",
     r"\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqps?)://[^:\s/@]+:" + PLACEHOLDER
     + r"[^@\s/]{6,}@"),
]]


NAMED = [re.compile(r"\b([A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASS|PWD|AUTH|CRED)[A-Za-z0-9_]*)=('[^']*'|\"[^\"]*\"|\S+)", re.I),
         re.compile(r"(\b(?:Bearer|Basic)\s+)([^\s'\"]+)", re.I),
         re.compile(r"(--(?:password|passwd|token|secret|api-key)[= ])(\S+)", re.I),
         re.compile(r"((?:^|\s)(?:-u|--user)\s+[^\s:]+:)([^\s'\"]+)"),
         re.compile(r"(://[^/\s:@]+:)([^/\s@]+)(?=@)"),
         re.compile(r"(\b(?:mysql|mariadb|mysqldump)\b.*?\s-p)(\S+)")]


def redact(text):
    """Mask provider keys, and the values of names and options that say secret."""
    for _, pat in SECRETS:
        text = pat.sub("[redacted]", text)
    text = NAMED[0].sub(lambda m: f"{m.group(1)}=[redacted]", text)
    for pat in NAMED[1:]:
        text = pat.sub(lambda m: m.group(1) + "[redacted]", text)
    return text
PUNCT = ";&|()\n"


def name_of(word):
    return os.path.basename(word.lstrip("\\"))


ACTIVE = None  # the pieces the gate runs; None outside the gate means all of them
CALL = None  # the last hook payload bash_call read, for pieces that need more than command and cwd


def bash_call():
    """(command, cwd) for a Bash PreToolUse call on stdin, or None."""
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("tool_name") != "Bash":
        return None
    global CALL
    CALL = data
    return (data.get("tool_input") or {}).get("command", ""), data.get("cwd") or os.getcwd()


SEPARATORS = ";&|()\n"
# A git commit, tag or note reading its message from a heredoc (-F - or --file -). Git never runs a
# message, so with a quoted delimiter (no expansion) the body is data and not judged at all. Only on
# the input's first line, bare git (no global options, which can make git run things), and after
# nothing but plain `cd DIR &&` and `git add PATHS &&` steps: any $, quote, function, assignment or
# other command before it could make bash read the lines differently or make `git` something else.
MESSAGE_DOC = re.compile(r"\s*git\s+(?:commit|tag|notes\s+(?:add|append))"
                         r"(?:\s+[\w./=-]+)*?\s+(?:-F\s*-|--file(?:=|\s+)-)(?:\s+[\w./=-]+)*"
                         r"\s*<<-?\s*(?:'\w+'|\"\w+\")\s*")
SAFE_BEFORE = re.compile(r"(?:\s*(?:cd|git\s+add)(?:\s+[\w./~-]+)*\s*&&)*")

# The only heredoc owner whose body is data: cat or tee with plain words, at most one plain
# redirect to a file, and nothing after the delimiter but another plain file redirect.
PLAIN_DOC = re.compile(r"\s*(?:cat|tee)(?:\s+-[\w-]+)*(?:\s+[\w./-]+)*\s*(?:>>?\s*[\w./-]+\s*)?"
                       r"<<-?\s*(?:'\w+'|\"\w+\"|\w+)(?:\s*>>?\s*[\w./-]+)?\s*")


def path_is_absolute():
    """git resolves through PATH; a relative or empty entry could make a `cd` pick up ./git."""
    return all(p.startswith("/") for p in os.environ.get("PATH", "").split(os.pathsep))


def normalise(text):
    r"""Text with the quotes and backslashes bash removes taken out, so g''it and g\it read as git."""
    return re.sub(r"[\"'\\]", "", text)


def scan_line(line):
    """Read one line as bash does for quotes: (the line cut at an unquoted
    comment, its unquoted heredocs as (quoted delimiter?, delimiter, where
    the command holding it starts))."""
    docs, q, i, cmd_start = [], None, 0, 0
    while i < len(line):
        c = line[i]
        if q == "'":
            q = None if c == "'" else q
        elif q in ('"', "$'"):
            if c == "\\":
                i += 1
            elif c == q[-1]:
                q = None
        elif c == "\\":
            i += 1
        elif c == "'" or c == '"':
            q = "$'" if c == "'" and i and line[i - 1] == "$" else c
        elif c == "#" and (i == 0 or line[i - 1] in " \t" + SEPARATORS):
            return line[:i].rstrip(), docs
        elif c in SEPARATORS:
            cmd_start = i + 1
        elif line.startswith("<<", i) and not line.startswith("<<<", i):
            m = re.match(r"<<-?\s*(?:'(\w+)'|\"(\w+)\"|\\(\w+)|(\w+))", line[i:])
            if m:
                docs.append((m.group(4) is None, next(g for g in m.groups() if g), cmd_start))
                i += m.end() - 1
        i += 1
    if q:  # an open quote: the line cannot be read here, so nothing on it is stripped
        return line, [(True, "", 0)]
    return line, docs


def strip_prose(command):
    """The command without what bash never runs, which is where a stray ' that
    breaks shlex usually sits: # comments, and the body of a heredoc whose
    command is a plain cat or tee (PLAIN_DOC), at the start of the line or of
    a $( or after ; or &&, with a quoted delimiter or a body holding no $( or
    backtick to expand. A quoted-delimiter heredoc that git reads as a commit,
    tag or note message (MESSAGE_DOC, first line only, after nothing but
    SAFE_BEFORE steps) is dropped outright and never judged: git cannot run
    it, and commit messages name git words all the time. A
    cat or tee body stays judged, since the file it writes may be run next.
    Every other heredoc body is kept as it stands, and so is any line with
    an open quote and any continued line.
    Returns (what is left, what was removed): a guard that finds a watched
    word in the removed text must judge the whole command instead, so a
    misreading here costs a block, never a bypass."""
    lines, out, gone, i = command.split("\n"), [], [], 0
    if any(re.search(r"(?<!\\)(\\\\)*\\$", line) for line in lines):
        return command, ""  # a continued line: bash joins it before reading heredocs
    while i < len(lines):
        code, docs = scan_line(lines[i])
        out.append(code)
        gone.append(lines[i][len(code):])
        i += 1
        for quoted, end, start in docs:
            body = []
            while i < len(lines) and lines[i].strip() != end:
                body.append(lines[i])
                i += 1
            closer = lines[i:i + 1]
            i += len(closer)
            before = code[:start].rstrip()
            at_start = before == "" or before.endswith(("$(", ";", "&&"))
            plain = bool(PLAIN_DOC.fullmatch(code[start:])) and at_start
            message = (len(out) == 1 and bool(SAFE_BEFORE.fullmatch(code[:start]))
                       and bool(MESSAGE_DOC.fullmatch(code[start:])) and path_is_absolute())
            inert = quoted or not any("$(" in b or "`" in b for b in body)
            single = closer and len(docs) == 1 and end
            if single and message:
                pass  # a commit message: data, kept out of both what is checked and what is judged
            elif single and plain and inert:
                gone += body
            else:
                out += body
            out += closer
    return "\n".join(out), "\n".join(gone)


def read_command(command, watched):
    """(segments, the text they came from), or None when the line cannot be read.
    What strip_prose drops comes out before tokenising, so a commit message is
    data whether or not shlex could read the whole line; if the dropped prose
    trips watched (a test on normalised text) the whole line is read instead,
    and None leaves the guard to judge it whole: a misreading costs a block,
    never a bypass."""
    prose, gone = strip_prose(command)
    texts = [prose, command] if prose != command and not watched(normalise(gone)) else [command]
    for text in texts:
        try:
            return segments(text), text
        except ValueError:  # bash and shlex disagree, often over a ' in a comment or heredoc
            pass
    return None


def read_past_message(command):
    """read_command for a guard that trusts strip_prose only with commit messages: if any comment
    or cat/tee body came out too, the whole line is read."""
    return read_command(command, lambda gone: bool(gone.strip()))


# What segments() writes for $( and for a backtick: the ( splits an unquoted one into its own command,
# and the $ stays in the words so a guard sees an operand it cannot read.
SUB, TICK = " $ ( ", "\t$ ( "
# "$(cat <<'EOF' ... EOF)" whole: how Claude passes a message or a body, so the text is data.
CAT_DOC = re.compile(r"\s*cat\s*<<-?\s*(['\"]?)(\w+)\1[ \t]*\n(?:(?![ \t]*\2[ \t]*\n).*\n)*[ \t]*\2\s*")


def unmarked(word):
    """A word of segments() with its substitutions spelled as bash spells them."""
    return word.replace(SUB, "$(").replace(TICK, "`")


def past_single(text, i):
    """The index after the '...' or $'...' that opens at i."""
    ansi = i > 0 and text[i - 1] == "$"
    i += 1
    while i < len(text) and text[i] != "'":
        i += 2 if ansi and text[i] == "\\" else 1
    if i >= len(text):
        raise ValueError("open quote")
    return i + 1


def past_tick(text, i):
    """The index after the backtick that closes a substitution whose body starts at i."""
    while i < len(text) and text[i] != "`":
        i += 2 if text[i] == "\\" else 1
    if i >= len(text):
        raise ValueError("open backtick")
    return i + 1


def past_double(text, i, found):
    """The index after the " that closes a string whose body starts at i. The body of each
    substitution in it goes into found."""
    while i < len(text) and text[i] != '"':
        start = i
        if text[i] == "\\":
            i += 2
        elif text.startswith("$(", i):
            i = past_paren(text, i + 2)
            found.append(text[start + 2:i - 1])
        elif text[i] == "`":
            i = past_tick(text, i + 1)
            found.append(re.sub(r"\\([`\\$\"])", r"\1", text[start + 1:i - 1]))
        else:
            i += 1
    if i >= len(text):
        raise ValueError("open quote")
    return i + 1


def past_paren(text, i):
    """The index after the ) that closes the $( whose body starts at i, read as bash reads it:
    quotes start fresh inside, and comments and heredoc bodies hold no quotes."""
    depth, docs = 1, []
    while i < len(text):
        c = text[i]
        fresh = text[i - 1] in " \t" + SEPARATORS
        if c == "\\":
            i += 2
        elif c == "'":
            i = past_single(text, i)
        elif c == '"':
            i = past_double(text, i + 1, [])
        elif c == "`":
            i = past_tick(text, i + 1)
        elif c == "#" and fresh:
            i = text.find("\n", i)
            if i < 0:
                break
        elif fresh and re.match(r"case\b", text[i:i + 5]):
            break  # a case pattern's ) closes nothing: unreadable
        elif text.startswith("<<<", i):
            i += 3
        elif text.startswith("<<", i):
            m = re.match(r"<<-?\s*(?:'(\w+)'|\"(\w+)\"|\\?(\w+))", text[i:])
            if not m:
                break
            docs.append(next(g for g in m.groups() if g))
            i += m.end()
        elif c == "\n" and docs:
            for end in docs:
                m = re.compile(r"\n[ \t]*" + end + r"(?=[ \t]*(?:\n|\)|$))").search(text, i)
                if not m:
                    raise ValueError("open heredoc")
                i = m.end()
            docs = []
        else:
            depth += (c == "(") - (c == ")")
            i += 1
            if depth == 0:
                return i
    raise ValueError("a substitution that cannot be read")


def quoted_substitutions(text):
    """The bodies of the $(...) and backticks inside text's double-quoted strings. Bash runs
    them, but shlex gives the whole string back as one word."""
    found, i = [], 0
    if "$(" not in text and "`" not in text:
        return found
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == "'":
            i = past_single(text, i)
        elif text[i] == '"':
            i = past_double(text, i + 1, found)
        else:
            i += 1
    return found


def is_cat_doc(body):
    m = CAT_DOC.fullmatch(body)
    return bool(m) and (m.group(1) != "" or not ("$(" in body or "`" in body))


def segments(command, quoted=True):
    """Simple commands as word lists, prefixes stripped, sh -c and eval
    bodies appended after the command that carries them, then (unless quoted
    is False) the substitutions inside double quotes."""
    lex = shlex.shlex(command.replace("$(", SUB).replace("`", TICK),
                      posix=True, punctuation_chars=PUNCT)
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    words, out = [], []
    for tok in list(lex) + [";"]:
        if set(tok) <= set(PUNCT):
            seg = strip_prefixes(words)
            if seg and seg != ["$"]:
                out.append(seg)
            words = []
        else:
            words.append(tok)
    try:
        for seg in list(out):
            name = name_of(seg[0])
            flag = next((i for i, a in enumerate(seg[1:], 1) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a)), None)
            if name in SHELLS and flag is not None:
                if flag + 1 < len(seg):
                    out.extend(segments(unmarked(seg[flag + 1]), quoted))
            elif name == "eval":
                out.extend(segments(unmarked(" ".join(seg[1:])), quoted))
        for body in quoted_substitutions(command) if quoted else []:
            if not is_cat_doc(body):
                out.extend(segments(body))
    except RecursionError:  # a crashed guard is skipped, so too deep to read must be unreadable instead
        raise ValueError("nested too deep") from None
    return out


def strip_prefixes(words):
    """Drop shell keywords, variable assignments and prefix commands with their
    options (and option values), leaving the command that actually runs."""
    i = 0
    while i < len(words):
        w = words[i]
        name = name_of(w)
        if w in RESERVED or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w):
            i += 1
        elif name in PREFIXES:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 2 if words[i] in PREFIXES[name] else 1
            if name in TAKES_POSITIONAL and i < len(words):
                i += 1
        else:
            break
    return words[i:]


KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # <claude home>/power-kit
CLAUDE_HOME = os.path.dirname(KIT)


def glob_root(path):
    """A glob counts as the folder it expands in: rm -rf * there empties it."""
    parts = path.split("/")
    globbed = next((i for i, part in enumerate(parts) if any(c in part for c in "*?[")), None)
    if globbed is None:
        return path
    return "/".join(parts[:globbed]) or ("/" if path.startswith("/") else ".")


def follow_cd(cwd, args):
    """The folder after `cd args`, from cwd; cwd when the words do not say where."""
    dest = os.path.expandvars(expand_home(args[0], os.path.expanduser("~")))
    return cwd if "$" in dest else os.path.normpath(os.path.join(cwd, dest))


def undo_store():
    """Where undo keeps snapshots: POWER_KIT_UNDO_DIR, else the XDG data folder."""
    return os.environ.get("POWER_KIT_UNDO_DIR") or os.path.join(
        os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "power-kit", "undo")


def pending_dir():
    """Where snapshots waiting for their after-snapshot are noted. undo_after.py
    spells this path out itself, to keep its every-call start cheap."""
    return os.path.join(undo_store(), "pending")


def pending_path(key):
    """The note for one waiting snapshot, keyed by tool_use_id."""
    return os.path.join(pending_dir(), re.sub(r"[^A-Za-z0-9_.-]", "_", str(key)))


def operands(args):
    """Arguments that are not options; everything after -- counts."""
    out, ddash = [], False
    for a in args:
        if a == "--" and not ddash:
            ddash = True
        elif ddash or a == "-" or not a.startswith("-"):
            out.append(a)
    return out


def expand_home(word, home):
    for var in ("${HOME}", "$HOME", "~"):
        if word == var or word.startswith(var + "/"):
            return home + word[len(var):]
    return word
