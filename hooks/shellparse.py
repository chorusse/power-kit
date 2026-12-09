"""Shell command parsing shared by the kit's Bash hooks: read a command string
as bash does into simple commands (unwrapping sh -c and eval, prefix words
dropped), follow the folder it is in, pick out operands, expand the home
directory, and read the hook's Bash call from stdin."""
import functools
import json
import os
import re
import sys

# Prefix commands, each with the options that take a separate value.
PREFIXES = {"sudo": {"-u", "-g", "-h", "-p", "-C", "-U", "-r", "-t", "-D", "--user", "--group", "--host", "--prompt",
                     "--chdir", "--close-from", "--other-user", "--role", "--type"}, "doas": {"-u", "-C"},
            "command": set(), "builtin": set(), "exec": {"-a"}, "nice": {"-n", "--adjustment"}, "nohup": set(),
            "time": {"-f", "-o", "--format", "--output"}, "env": {"-u", "-C", "-S", "--unset", "--chdir"}, "busybox": set(),
            "xargs": {"-I", "-n", "-P", "-L", "-s", "-d", "-a", "-E", "--max-args", "--max-procs", "--delimiter", "--arg-file",
                      "--max-chars"}, "ionice": {"-c", "-n", "-p", "--class", "--classdata"},
            "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
            "timeout": {"-s", "-k", "--signal", "--kill-after"}}
TAKES_POSITIONAL = {"timeout"}  # timeout DURATION COMMAND
RESERVED = {"if", "then", "elif", "else", "fi", "do", "done", "while", "until", "!", "{", "}",
            "case", "esac"}
COMPOUND = RESERVED - {"!"} | {"for", "select", "function"}  # a cd inside one may or may not run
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


def name_of(word):
    """The command a word runs; one bash works out itself comes back whole."""
    return word if word.startswith(("$(", "`")) else os.path.basename(word.lstrip("\\"))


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
PIPES = ("|", "|&")
WORD_STARTS = " \t" + SEPARATORS
HEREDOC = re.compile(r"<<-?\s*(?:'(\w+)'|\"(\w+)\"|\\(\w+)|(\w+))")
# A git commit, tag or note reading its message from a heredoc (-F - or --file -). Git never runs a
# message, so with a quoted delimiter (no expansion) the body is data and not judged at all. Only on
# the input's first line, bare git (no global options, which can make git run things), and after
# nothing but plain `cd DIR &&` and `git add PATHS &&` steps: any $, quote, function, assignment or
# other command before it could make bash read the lines differently or make `git` something else.
MESSAGE_DOC = re.compile(r"\s*git\s+(?:commit|tag|notes\s+(?:add|append))"
                         r"(?:\s+[\w./=-]+)*?\s+(?:-F\s*-|--file(?:=|\s+)-)(?:\s+[\w./=-]+)*"
                         r"\s*<<-?\s*(?:'\w+'|\"\w+\")\s*")
SAFE_BEFORE = re.compile(r"(?:\s*(?:cd|git\s+add)(?:\s+[\w./~-]+)*\s*&&)*")

def path_is_absolute():
    """git resolves through PATH; a relative or empty entry could make a `cd` pick up ./git."""
    return all(p.startswith("/") for p in os.environ.get("PATH", "").split(os.pathsep))


def normalise(text):
    r"""Text with the quotes and backslashes bash removes taken out, so g''it and g\it read as git."""
    return re.sub(r"[\"'\\]", "", text)


def expands(text):
    """Text holding a command substitution."""
    return "$(" in text or "`" in text


def unknown(word):
    """A word bash works out only when it runs."""
    return "$" in word or "`" in word


# "$(cat <<'EOF' ... EOF)" whole: how Claude passes a message or a body, so the text is data.
CAT_DOC = re.compile(r"\s*cat\s*<<-?\s*(['\"]?)(\w+)\1[ \t]*\n(?:(?![ \t]*\2[ \t]*\n).*\n)*[ \t]*\2\s*")


def past(text, i, close, escapes=True):
    """The index after the close that ends a body starting at i."""
    while i < len(text) and text[i] != close:
        i += 2 if escapes and text[i] == "\\" else 1
    if i >= len(text):
        raise ValueError("open " + close)
    return i + 1


def past_single(text, i):
    """The index after the '...' or $'...' that opens at i."""
    return past(text, i + 1, "'", escapes=i > 0 and text[i - 1] == "$")


def past_double(text, i, found, close='"', spans=None):
    """The index after the " that closes a string whose body starts at i, or the end of an
    unquoted heredoc's body (close None). The body of each substitution in it goes into found,
    and where each one stands into spans."""
    while i < len(text) and text[i] != close:
        start = i
        if text[i] == "\\":
            i += 2
        elif text.startswith("$(", i):
            i = past_paren(text, i + 2)
            found.append(text[start + 2:i - 1])
        elif text[i] == "`":
            i = past(text, i + 1, "`")
            found.append(tick_body(text[start:i]))
        else:
            i += 1
            continue
        if spans is not None and text[start] != "\\":
            spans.append((start, i))
    if close and i >= len(text):
        raise ValueError("open quote")
    return i + 1


def tick_body(text):
    return re.sub(r"\\([`\\$\"])", r"\1", text[1:-1])


def past_brace(text, i, found):
    """The index after the } that closes a ${ whose body starts at i; its substitutions go into found."""
    while i < len(text) and text[i] != "}":
        start = i
        if text[i] == "\\":
            i += 2
        elif text[i] == "'":
            i = past_single(text, i)
        elif text[i] == '"':
            i = past_double(text, i + 1, found)
        elif text.startswith("${", i):
            i = past_brace(text, i + 2, found)
        elif text.startswith("$(", i):
            i = past_paren(text, i + 2)
            found.append(text[start + 2:i - 1])
        elif text[i] == "`":
            i = past(text, i + 1, "`")
            found.append(tick_body(text[start:i]))
        else:
            i += 1
    if i >= len(text):
        raise ValueError("open ${")
    return i + 1


def past_paren(text, i):
    """The index after the ) that closes the $( whose body starts at i, read as bash reads it:
    quotes start fresh inside, and comments and heredoc bodies hold no quotes."""
    depth, docs = 1, []
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
        elif c == "'":
            i = past_single(text, i)
        elif c == '"':
            i = past_double(text, i + 1, [])
        elif c == "`":
            i = past(text, i + 1, "`")
        elif c == "#" and text[i - 1] in WORD_STARTS:
            i = text.find("\n", i)
            if i < 0:
                break
        elif c == "c" and text[i - 1] in WORD_STARTS and re.match(r"case\b", text[i:i + 5]):
            break  # a case pattern's ) closes nothing: unreadable
        elif text.startswith("<<<", i):
            i += 3
        elif text.startswith("<<", i):
            m = HEREDOC.match(text[i:])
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


def is_cat_doc(body):
    m = CAT_DOC.fullmatch(body)
    return bool(m) and (m.group(1) != "" or not expands(body))


MAX_BRACES = 4096
HIDE, SHOW = str.maketrans("{},", "\ue000\ue001\ue002"), str.maketrans("\ue000\ue001\ue002", "{},")


def braces(word):
    """The words bash makes of an unquoted {a,b} or {1..3}; quoted braces come in hidden (HIDE)."""
    for i, c in enumerate(word):
        if c != "{":
            continue
        depth, cuts = 0, [i]
        for j in range(i, len(word)):
            depth += (word[j] == "{") - (word[j] == "}")
            if depth == 1 and word[j] == ",":
                cuts.append(j)
            if depth == 0:
                break
        else:
            continue
        inner = word[i + 1:j]
        span = re.fullmatch(r"(-?\d+)\.\.(-?\d+)(?:\.\.-?\d+)?|([A-Za-z])\.\.([A-Za-z])", inner)
        if len(cuts) > 1:
            parts = [word[a + 1:b] for a, b in zip(cuts, cuts[1:] + [j])]
        elif span:
            a, b = (int(span[1]), int(span[2])) if span[1] else (ord(span[3]), ord(span[4]))
            if abs(a - b) > MAX_BRACES:
                raise ValueError("too many words in braces")
            parts = [str(n) if span[1] else chr(n) for n in range(min(a, b), max(a, b) + 1)]
        else:
            continue
        out, tails = [], braces(word[j + 1:])
        for part in parts:
            heads = braces(part)
            if len(out) + len(heads) * len(tails) > MAX_BRACES:  # before making them: {1..4000}{1..4000} is 16 million
                raise ValueError("too many words in braces")
            out += [word[:i] + head + tail for head in heads for tail in tails]
        return out
    return [word]


class Word(str):
    """One word as bash would pass it, substitutions left as written and listed in subs."""
    subs = ()


class Seg(list):
    """The words of one simple command, prefixes dropped, with what stood around it: the prefix words,
    the operators before and after it, its redirects as (operator, target), the subshell it runs in,
    the commands piped into it (feeds), whether a compound command opened on it, and, for a command of
    the line itself, its place in order and the && chain it is in."""
    prefix = redirects = scope = feeds = ()
    op = end = ""
    loose = False
    order = chain = None


class Reading:
    """A command as bash reads it: segs, the heredoc bodies that could not be read as commands
    (unread), the text without a commit message, and the variables the line sets to plain text."""

    def __init__(self, text):
        self.segs, self.unread, self.text, self.whole = [], [], text, text
        self.vars = {}  # name: (value, how many segs came before it, the && chain it needs or None)

    def fill(self, word, seg):
        """The word with each variable the line surely set by then, and nothing else can have set, filled in."""
        if seg.order is None or not self.vars:
            return word
        if "IFS" in self.whole or any(name_of(s[0]) in ("eval", "source", ".") for s in self.segs):
            return word

        def value(m):
            name = m.group(1) or m.group(2)
            text, order, chain = self.vars.get(name, (None, 0, None))
            # a second bare mention (read D, for D in, unset D, D+=x) could change it
            if (text is None or order > seg.order or chain not in (None, seg.chain)
                    or len(re.findall(rf"(?<![\w$])(?<!\$\{{){name}(?!\w)", self.whole)) != 1):
                return m.group()
            return text
        return VARIABLE.sub(value, word)


MAX_DEPTH = 40
VARIABLE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)=(.*)", re.S)
PLAIN_VALUE = re.compile(r"[\w./@%+:-]+")  # no space or glob: it stays one word unquoted; no ~user; never empty
SET_BY_BASH = {"PWD", "OLDPWD", "UID", "EUID", "PPID", "RANDOM", "SECONDS", "LINENO", "SHLVL", "BASHPID", "_"}
PLAIN = re.compile(r"[^\\\s'\"`$#&|;()<>]+")
OPERATOR = re.compile(r"&&|\|\||\|&|;;&|;;|;&|[;&|()\n]")
REDIRECT = re.compile(r"&>>?|<<<|<<-|<<|<>|<&|<|>>|>&|>\||>")
ARITHMETIC = re.compile(r"\$\(\((?:[^()`;\n]|(?<!\$)\([^()`;\n]*\))*\)\)|\$\[[^]`(]*\]")


class Lexer:
    """Reads one text. quoted False leaves substitutions in double quotes alone; comments False reads # as
    an ordinary character; nested False stops at this text's own quoting."""

    def __init__(self, text, quoted=True, comments=True, nested=True, depth=0):
        if depth > MAX_DEPTH:  # a crashed guard is no answer, so too deep to read is unreadable
            raise ValueError("nested too deep")
        self.text, self.quoted, self.comments, self.nested, self.depth = text, quoted, comments, nested, depth
        self.out = Reading(text)
        self.scope, self.ids = (), 0
        self.op, self.start, self.docs = "", 0, []
        self.chain, self.pipe, self.compound = 0, (), False
        self.word, self.redirect = None, None
        self.fresh()

    def fresh(self):
        self.words, self.redirects, self.bodies = [], [], []

    def add(self, chars, sub=None, quoted=True):
        if self.word is None:
            self.word, self.subs, self.bare = [], [], True
        self.word.append(chars.translate(HIDE) if quoted else chars)
        self.bare = self.bare and not quoted
        if sub:
            self.subs.append(sub)

    def end_word(self):
        if self.word is None:
            return
        made, self.word = "".join(self.word), None
        word = Word(made.translate(SHOW))
        word.subs = tuple(self.subs)
        if self.redirect in ("<<", "<<-"):
            self.docs.append((str(word), self.redirect == "<<-", not self.bare, self.start))
            self.redirects.append((self.redirect, word))
        elif self.redirect:
            self.redirects.append((self.redirect, word))
        elif "{" in made:
            for each in braces(made):
                word = Word(each.translate(SHOW))
                word.subs = tuple(self.subs)
                self.words.append(word)
        else:
            self.words.append(word)
        self.redirect = None

    def child(self, text, inside=True):
        """The commands of a text this one runs, in a subshell of their own unless inside is False."""
        if not self.nested:
            return
        scope = self.scope + (self.new_id(),) if inside else self.scope
        got = Lexer(text, self.quoted, depth=self.depth + 1).read()
        for seg in got.segs:
            seg.scope = scope + seg.scope
        self.out.segs += got.segs
        self.out.unread += got.unread

    def new_id(self):
        self.ids += 1
        return self.ids

    def end_command(self, operator):
        self.end_word()
        if self.redirect:
            raise ValueError("a redirect to nowhere")
        words, redirects, bodies = self.words, self.redirects, self.bodies
        self.fresh()
        if words or redirects:
            self.chain += self.op != "&&"
            self.compound = self.compound or any(w in COMPOUND for w in words)
            rest = strip_prefixes(words)
            if not rest and not redirects:
                self.assign(words, operator)
            if not rest and any(">" in op for op, _ in redirects):
                rest = [Word(":")]  # `> file` alone empties it
            if rest:
                seg = Seg(rest)
                seg.prefix, seg.redirects, seg.scope = tuple(words[:len(words) - len(rest)]), redirects, self.scope
                seg.op, seg.end = self.op, operator
                seg.loose = bool(words) and words[0] in COMPOUND
                seg.feeds = self.pipe if self.op in PIPES else ()
                self.pipe = seg.feeds + (seg,)
                if self.depth == 0:
                    seg.order, seg.chain = len(self.out.segs), self.chain
                self.out.segs.append(seg)
                self.unwrap(seg)
            elif words and words[0] in COMPOUND:
                self.out.segs.append(self.marker())
            for body in bodies:
                self.child(body)
        if operator != "\n" or words or redirects:  # a newline after && or | carries on
            self.op = operator

    def assign(self, words, operator):
        """Note D=/plain/path standing as a command of its own, where it surely runs: after ; or a newline
        outside any compound command, or inside an && chain, where it holds for the rest of that chain."""
        if (self.depth or self.scope or operator not in ("", ";", "\n", "&&")
                or self.op not in ("", ";", "\n", "&&") or self.compound):
            return
        for word in words:
            m = ASSIGNMENT.fullmatch(word)
            if not m or m.group(1) in SET_BY_BASH:
                return
            here = Seg()
            here.order, here.chain = len(self.out.segs), self.chain
            value = expand_home(self.out.fill(m.group(2), here), os.path.expanduser("~"))
            if word.subs or not PLAIN_VALUE.fullmatch(value):
                return
            self.out.vars[m.group(1)] = value, len(self.out.segs), self.chain if self.op == "&&" else None

    def marker(self):
        seg = Seg([Word(":")])
        seg.scope, seg.op, seg.loose = self.scope, self.op, True
        return seg

    def unwrap(self, seg):
        name = name_of(seg[0])
        flag = next((i for i, a in enumerate(seg[1:], 1) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a)), None)
        if name in SHELLS:
            before = len(self.out.segs)
            if flag is not None and flag + 1 < len(seg):
                self.child(seg[flag + 1])
            if "xargs" in map(name_of, seg.prefix):  # what feeds the shell feeds what it runs
                for run in self.out.segs[before:]:
                    run.prefix, run.feeds = seg.prefix + run.prefix, seg.feeds + run.feeds
            for op, target in seg.redirects:
                if op == "<<<":
                    self.child(target)
        elif name == "eval":
            self.child(" ".join(seg[1:]), inside=False)
        elif name == "find":
            for i, a in enumerate(seg):
                if a in ("-exec", "-execdir", "-ok", "-okdir"):
                    end = next((j for j in range(i, len(seg)) if seg[j] in (";", "+")), len(seg))
                    words = strip_prefixes(seg[i + 1:end])
                    if words:
                        run = Seg(words)
                        run.prefix, run.scope = (Word("xargs"),), seg.scope
                        self.out.segs.append(run)
                        self.unwrap(run)

    def substitution(self, i, j, body):
        self.add(self.text[i:j], sub=self.text[i:j])
        self.bodies.append(body)
        return j

    def double(self, i):
        """Past the double-quoted string that opens at i."""
        text, found, spans = self.text, [], []
        j = past_double(text, i + 1, found, spans=spans) if self.quoted else past(text, i + 1, '"')
        self.add("")
        at = i + 1
        for a, b in spans + [(j - 1, j - 1)]:
            self.add(re.sub(r"\\(\n|[$`\"\\])", lambda m: m.group(1).strip("\n"), text[at:a]))
            if b > a:
                self.add(text[a:b], sub=text[a:b])
            at = b
        self.bodies += [b for b in found if not is_cat_doc(b)]
        return j

    def read(self):
        text, i = self.text, 0
        while i < len(text):
            c = text[i]
            run = PLAIN.match(text, i)
            if run:
                self.add(run.group(), quoted=False)
                i = run.end()
            elif c == "\\":
                if i + 1 >= len(text):
                    raise ValueError("a trailing backslash")
                if text[i + 1] != "\n":  # backslash-newline joins two lines
                    self.add(text[i + 1])
                i += 2
            elif c == "'":
                j = past_single(text, i)
                if text[i - 1:i] == "$" and self.word and self.word[-1] == "$":
                    self.word.pop()
                    self.add(re.sub(r"\\(.)", r"\1", text[i + 1:j - 1]))
                else:
                    self.add(text[i + 1:j - 1])
                i = j
            elif c == '"':
                i = self.double(i)
            elif c == "`":
                j = past(text, i + 1, "`")
                i = self.substitution(i, j, tick_body(text[i:j]))
            elif c == "$":
                i = self.dollar(i)
            elif c in "<>" and text.startswith("(", i + 1):
                j = past_paren(text, i + 2)
                i = self.substitution(i, j, text[i + 2:j - 1])
            elif c in "<>" or text.startswith("&>", i):
                if self.word is not None and self.bare and "".join(self.word).isdigit() and c != "&":
                    self.word = None  # the file descriptor in 2>file
                self.end_word()
                if self.redirect:
                    raise ValueError("a redirect to nowhere")
                self.redirect = REDIRECT.match(text, i).group()
                i += len(self.redirect)
            elif c == "#":
                if self.comments and self.word is None:
                    end = text.find("\n", i)
                    i = len(text) if end < 0 else end
                else:
                    self.add(c, quoted=False)
                    i += 1
            elif c in SEPARATORS:
                i = self.operator(i)
            else:
                self.end_word()
                i += 1
        self.end_command("")
        return self.out

    def dollar(self, i):
        text, found = self.text, []
        sum_ = ARITHMETIC.match(text, i)
        if sum_:
            self.add(sum_.group())
            return sum_.end()
        if text.startswith("$(", i):
            j = past_paren(text, i + 2)
            return self.substitution(i, j, text[i + 2:j - 1])
        if text.startswith("${", i):
            j = past_brace(text, i + 2, found)
            self.add(text[i:j])
            self.bodies += found
            return j
        self.add("$", quoted=False)
        return i + 1

    def operator(self, i):
        op = OPERATOR.match(self.text, i).group()
        self.end_command(op)
        if op == "(":
            self.scope += (self.new_id(),)
        elif op == ")":
            self.scope = self.scope[:-1]
        i += len(op)
        if op == "\n" and self.docs:
            i = self.read_docs(i)
        self.start = i
        return i

    def read_docs(self, i):
        """Past the bodies of the heredocs the line before i opened. Each is read as commands on its own,
        since a shell may run it now or a script it writes later, so quotes in it never reach past it."""
        docs, self.docs, line = self.docs, [], self.text[:i - 1]
        for end, dash, quoted, start in docs:
            body_at, at, closed = i, i, False
            while at < len(self.text) and not closed:
                eol = self.text.find("\n", at)
                eol = len(self.text) if eol < 0 else eol
                row = self.text[at:eol]
                closed = (row.lstrip("\t") if dash else row) == end
                body_end, at = (at if closed else eol), min(eol + 1, len(self.text))
            i = at
            if at == body_at or not self.nested:
                continue
            body = self.text[body_at:body_end]
            # a commit message: git never runs it, so it is data
            if (closed and len(docs) == 1 and self.depth == 0 and "\n" not in line
                    and SAFE_BEFORE.fullmatch(line[:start]) and MESSAGE_DOC.fullmatch(line[start:])
                    and path_is_absolute()):
                self.out.text = self.out.text.replace(body, "", 1)
                continue
            try:
                Lexer(body, comments=False, nested=False).read()
            except ValueError:
                self.out.unread.append(body)
            try:
                self.child(body)
            except ValueError:
                self.out.unread.append(body)
            if not quoted:
                try:
                    found = []
                    past_double(body, 0, found, close=None)
                    for sub in found:
                        self.child(sub)
                except ValueError:
                    self.out.unread.append(body)
        return i


@functools.lru_cache(maxsize=8)
def read_shell(command, quoted=True):
    """The Reading of a command; ValueError when its quoting cannot be read."""
    try:
        return Lexer(command, quoted).read()
    except RecursionError:  # a crashed guard is no answer, so too deep to read must be unreadable instead
        raise ValueError("nested too deep") from None


def segments(command, quoted=True):
    """Simple commands as word lists, prefixes stripped. After each come the commands it carries: a sh -c
    or eval body, its substitutions (those in double quotes unless quoted is False), its heredocs."""
    return read_shell(command, quoted).segs


def read_command(command, watched):
    """The Reading of a command, or None when the line cannot be read, or when a heredoc in it cannot
    and trips watched (a test on normalised text): the guard then judges the line whole, so a
    misreading costs a block, never a bypass."""
    try:
        got = read_shell(command)
    except ValueError:
        return None
    return None if any(watched(normalise(body)) for body in got.unread) else got


def without_substitutions(words):
    """Words with their substitutions taken out; a word that was nothing else goes too."""
    out = []
    for w in words:
        left = w
        for sub in getattr(w, "subs", ()):
            left = left.replace(sub, "", 1)
        if left or not getattr(w, "subs", ()):
            out.append(left)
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
        elif w == "function":  # function NAME { COMMAND
            i += 2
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
    return (args and resolve_dir(args[0], cwd)) or cwd


TOPLEVEL = re.compile(r"(?:\$\(|`)\s*git\s+rev-parse\s+--show-toplevel\s*(?:\)|`)")


def resolve_dir(word, cwd):
    """The folder a word names from cwd (None when cwd is not known), or None when only bash can say."""
    if TOPLEVEL.fullmatch(word):
        top = cwd
        while top and not os.path.exists(os.path.join(top, ".git")):
            top = os.path.dirname(top) if top != "/" else None
        return top or cwd
    dest = os.path.expandvars(expand_home(word, os.path.expanduser("~")))
    if unknown(dest) or (cwd is None and not os.path.isabs(dest)):
        return None
    return os.path.normpath(os.path.join(cwd or "/", dest))


MAX_PLACES = 64


def follow(segs, cwd):
    """(seg, the folders it may run in) for each command but the cds. A folder of None is one only bash
    knows. A subshell's cd stays in it; a cd that may not run or may fail leaves both folders possible."""
    loose = any(seg.loose for seg in segs)
    at, seen, later = {(): [cwd]}, {(): [cwd]}, {}
    for seg in segs:
        s = seg.scope
        if s not in at:
            parent = next(s[:n] for n in range(len(s) - 1, -1, -1) if s[:n] in at)
            at[s], seen[s] = list(at[parent]), list(seen[parent])
        chained = seg.op in ("&&", "||", "|", "|&")
        if s in later and not chained:
            at[s] = later.pop(s)
        name = name_of(seg[0])
        if name not in ("cd", "pushd", "popd"):
            yield seg, at[s]
            continue
        dest = operands(seg[1:])
        if name == "popd" or dest[:1] == ["-"] or (name == "pushd" and not dest):
            new = seen[s] if len(seen[s]) > 1 else [None]
        else:
            new = [resolve_dir(dest[0] if dest else "~", p) for p in at[s]]
        new = list(dict.fromkeys(new))
        both = list(dict.fromkeys(at[s] + new))
        if len(both) > MAX_PLACES:
            both = both[:MAX_PLACES] + [None]
        seen[s] = list(dict.fromkeys(seen[s] + new))[:MAX_PLACES]
        if (loose or seg.op in ("||", "|", "|&") or seg.end in ("|", "|&", "&")
                or not all(p and os.path.isdir(p) for p in new)):
            at[s] = both
        else:
            if seg.op == "&&":  # it ran if what follows in its && chain runs; after that, maybe not
                later[s] = both
            at[s] = new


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
