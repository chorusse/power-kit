#!/usr/bin/env python3
"""Ask-first: hold commands that are hard to take back for the user's yes.

Four kinds: a deploy, a publish, a push to a protected branch, and a
destructive database change. Commands are read with the same parser as the
guards, so sh -c, bash -lc, eval, $(...), chained commands, git aliases,
npm/pnpm/yarn/bun run scripts and make targets are looked through. A watched
tool whose arguments hold a variable cannot be judged, so it is held too.
A --dry-run is let through.

Run by bash_gate.py, which turns a hold into Claude Code's permission prompt
(permissionDecision "ask"): auto mode does not decide it, and a headless run
denies it.
"""
import json
import os
import re

from guard_push import destinations, find_push, git_calls, protected, UNREADABLE
from shellparse import expand_home, follow, name_of, normalise, read_command, unknown, without_substitutions

PUBLISH = {
    "npm": {"publish", "unpublish", "deprecate"}, "pnpm": {"publish"}, "yarn": {"publish"},
    "bun": {"publish"}, "cargo": {"publish"}, "twine": {"upload"}, "gem": {"push"},
    "poetry": {"publish"}, "uv": {"publish"}, "flit": {"publish"}, "hatch": {"publish"},
    "docker": {"push"}, "podman": {"push"},
}
DEPLOY = {
    "wrangler": {"deploy", "publish", "rollback"}, "fly": {"deploy", "destroy"}, "flyctl": {"deploy", "destroy"},
    "firebase": {"deploy"}, "kubectl": {"apply", "delete", "replace", "patch", "scale", "create", "edit", "drain",
                                         "set"},
    "helm": {"install", "upgrade", "uninstall", "rollback", "delete"},
    "terraform": {"apply", "destroy", "import"}, "tofu": {"apply", "destroy", "import"},
    "terragrunt": {"apply", "destroy", "run-all"}, "pulumi": {"up", "update", "destroy"},
    "cdk": {"deploy", "destroy"}, "serverless": {"deploy", "remove"}, "sls": {"deploy", "remove"},
    "heroku": {"apps:destroy", "releases:rollback", "pg:reset"},
}
CLOUD_VERBS = re.compile(r"^(create|delete|update|put|deploy|terminate|stop|remove|set|add-iam|detach|attach|rm$|rb$|mv$)")
SQL_CLIENTS = {"psql", "mysql", "mariadb", "sqlite3", "duckdb", "clickhouse-client", "sqlcmd", "cockroach",
               "mongosh", "mongo", "redis-cli"}
DESTRUCTIVE_SQL = re.compile(
    r"\bDROP\s+(?:MATERIALIZED\s+VIEW|TABLE|DATABASE|SCHEMA|VIEW|INDEX|FUNCTION|PROCEDURE|TRIGGER|ROLE|USER"
    r"|SEQUENCE|TYPE|EXTENSION|COLUMN|COLLECTION)\b"
    r"|\bTRUNCATE\b|\bALTER\s+(?:TABLE|DATABASE|SCHEMA)\b[^;]*\bDROP\b|\bALTER\s+(?:ROLE|USER)\b"
    r"|\bDELETE\s+FROM\b(?:(?!\bWHERE\b)[^;])*(?:;|$)|\bDELETE\s+FROM\b[^;]*\bWHERE\s+(?:1\s*=\s*1|TRUE)\b"
    r"|\bUPDATE\s+\S+\s+SET\b(?:(?!\bWHERE\b)[^;])*(?:;|$)"
    r"|\.drop(?:Database)?\(|\.deleteMany\(\s*\{\s*\}\s*\)|\bFLUSHALL\b|\bFLUSHDB\b", re.I)
MIGRATIONS = [
    ("prisma", re.compile(r"\bmigrate\s+(deploy|reset)\b|\bdb\s+push\b.*--(force-reset|accept-data-loss)")),
    ("alembic", re.compile(r"\b(upgrade|downgrade)\b")),
    ("rails", re.compile(r"\bdb:(drop|reset|migrate|rollback|schema:load|purge|seed:replant)\b")),
    ("rake", re.compile(r"\bdb:(drop|reset|migrate|rollback|schema:load|purge)\b")),
    ("supabase", re.compile(r"\bdb\s+(reset|push)\b")),
    ("knex", re.compile(r"\bmigrate:(latest|rollback|down|up)\b")),
    ("sequelize", re.compile(r"\bdb:(migrate|drop)\b")),
]
RISKY_WORDS = {"publish", "deploy", "push", "apply", "destroy", "upload", "release", "drop", "delete"}
RUNNERS = {"npx", "bunx"}
SQL_WORDS = {"drop", "delete", "truncate", "update", "alter", "flushall", "flushdb", "deletemany"}
DRY_VALUES = {"true", "1", "yes", "client", "server"}
VALUE_OPTS = {"--otp", "--tag", "--manifest-path", "-w", "--workspace", "--prefix", "--context", "-C", "-H", "--host", "-c", "--config", "--registry",
              "--userconfig", "--cwd", "--dir"}
PKG_RUN = {"npm", "pnpm", "yarn", "bun"}
DEPTH = 3


def dry_run(args):
    return any(a == "--dry-run" or (a.startswith("--dry-run=") and a.split("=", 1)[1].lower() in DRY_VALUES)
               for a in args)


def words(args):
    return [a for a in args if not a.startswith("-")]


def subcommand(args):
    """The first word that is not an option or an option's value: npm -w pkg publish is a publish."""
    i = 0
    while i < len(args):
        if not args[i].startswith("-"):
            return args[i]
        i += 2 if args[i] in VALUE_OPTS else 1
    return ""


def watched_names():
    return (set(PUBLISH) | set(DEPLOY) | SQL_CLIENTS | RUNNERS | PKG_RUN
            | {"aws", "gcloud", "az", "gh", "vercel", "netlify", "rsync", "make"}
            | {tool for tool, _ in MIGRATIONS} | {"manage.py"})


def unwrap(name, args):
    """npx/bunx/pnpm dlx/yarn dlx/python -m run the next word as the command."""
    if name in RUNNERS and words(args):
        rest = args[args.index(words(args)[0]):]
        return name_of(rest[0]), rest[1:]
    if name in ("pnpm", "yarn") and args[:1] == ["dlx"] and len(args) > 1:
        return name_of(args[1]), args[2:]
    if re.fullmatch(r"python3?(\.\d+)?", name) and "-m" in args and args.index("-m") + 1 < len(args):
        i = args.index("-m")
        return args[i + 1], args[i + 2:]
    return name, args


def classify(name, args, cwd, depth):
    """Why this one simple command waits for the user, or None."""
    name, args = unwrap(name, args)
    w = words(args)
    if unknown(name) and RISKY_WORDS & set(w):
        return f"{name} {' '.join(w[:2])}: a command held in a variable, so it cannot be checked"
    if dry_run(args):
        return None
    watched = name in PUBLISH or name in DEPLOY or name in SQL_CLIENTS or name in ("aws", "gcloud", "az")
    # a $(...) is read for what it runs, so as an option's value it passes: docker run -v "$(pwd):/app"
    shown = args if name in SQL_CLIENTS else without_substitutions(args)
    first = subcommand(args)
    if watched and (unknown(first) or any(map(unknown, shown))):
        return f"{name} with a variable in its arguments, so it cannot be checked"
    if name in PUBLISH:
        hit = first if first in PUBLISH[name] else next((x for x in w[:3] if x in PUBLISH[name]), None)
        if hit:
            return f"{name} {hit} (publish)"
    if name == "npm" and first == "dist-tag" and len(w) > 1 and w[1] in ("add", "rm"):
        return f"npm dist-tag {w[1]} (publish)"
    if name == "yarn" and w[:2] == ["npm", "publish"]:
        return "yarn npm publish (publish)"
    if name in ("docker", "podman") and "--push" in args:
        return f"{name} build --push (publish)"
    if name == "gh" and w[:2] in (["release", "create"], ["release", "upload"], ["release", "delete"]):
        return f"gh {' '.join(w[:2])} (publish)"
    if name == "gh" and w[:2] == ["repo", "create"] and {"--public", "--push"} & set(args):
        return "gh repo create (publish)"
    if name == "gh" and w[:2] == ["repo", "edit"] and ("--visibility=public" in args or "public" in w):
        return "gh repo edit --visibility public (publish)"
    if name == "gh" and w[:2] == ["workflow", "run"]:
        return "gh workflow run (deploy)"
    if name in DEPLOY:
        hit = next((x for x in w if x in DEPLOY[name]), None)
        if name == "kubectl" and any(w[i:i + 2] in (["rollout", "restart"], ["rollout", "undo"]) for i in range(len(w))):
            hit = "rollout"
        if hit:
            return f"{name} {hit} (deploy)"
    if name == "vercel" and ("--prod" in args or first in ("promote", "rollback", "remove", "rm")):
        return f"vercel {first or '--prod'} (deploy)"
    if name == "netlify" and ((first == "deploy" and ("--prod" in args or "-p" in args)) or first == "sites:delete"):
        return f"netlify {first} (deploy)"
    if name in ("aws", "gcloud", "az") and any(CLOUD_VERBS.match(x) for x in w[1:]):
        return f"{name} {' '.join(w[:3])} (changes cloud resources)"
    if name == "rsync" and "--delete" in " ".join(args) and any(re.match(r"^[^/\s]+:", x) for x in w):
        return "rsync --delete to a remote host (deploy)"
    for tool, pat in MIGRATIONS:
        if (name == tool or (tool == "rails" and name.endswith("rails"))) and pat.search(" ".join(args)):
            return f"{tool} {' '.join(w[:2])} (database migration)"
    if name.startswith("manage.py") or (re.fullmatch(r"python3?(\.\d+)?", name) and w[:1] == ["manage.py"]):
        cmd = w[1] if name.startswith("python") and len(w) > 1 else first
        if cmd in ("migrate", "flush", "reset_db", "sqlflush"):
            return f"manage.py {cmd} (database migration)"
    if name in SQL_CLIENTS:
        text = " ".join(args)
        for i, a in enumerate(args):
            path = args[i + 1] if a in ("-f", "--file", "-i") and i + 1 < len(args) else (
                a.split("=", 1)[1] if a.startswith("--file=") else None)
            if path:
                text += " " + read(os.path.join(cwd, expand_home(path, os.path.expanduser("~"))))
        m = DESTRUCTIVE_SQL.search(text)
        if m:
            return f"{name} running {m.group(0).strip()[:40]} (destructive database change)"
    if name in PKG_RUN and depth < DEPTH:
        script = first if first != "run" else (w[1] if len(w) > 1 else "")
        body = package_script(cwd, script) if script and (first == "run" or name != "npm") else None
        if body:
            why = judge(body, cwd, depth + 1)
            if why:
                return f"{name} run {script}, which runs {why}"
    if name == "make" and depth < DEPTH:
        for target in [x for x in w if "=" not in x] or [""]:  # VAR=value is not a target
            why = make_target(cwd, target, depth)
            if why:
                return f"make {target}, which runs {why}".replace("make ,", "make,")
    return None


def read(path, limit=1_000_000):
    try:
        with open(path, errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def package_script(cwd, script):
    try:
        return json.loads(read(os.path.join(cwd, "package.json")) or "{}").get("scripts", {}).get(script)
    except (ValueError, AttributeError):
        return None


def make_rule(cwd, target):
    """(recipe lines, prerequisites) of a make target (the first target when none is named)."""
    text = read(os.path.join(cwd, "Makefile")) or read(os.path.join(cwd, "makefile"))
    lines, out, prereqs, on = text.splitlines(), [], [], False
    for line in lines:
        if line.startswith("\t"):
            if on:
                out.append(line.strip().lstrip("@-+"))
            continue
        m = re.match(r"^([A-Za-z0-9_.%/-][^:=]*):(?!=)(.*)", line)
        if m:
            names = m.group(1).split()
            if on:
                break
            on = (target in names) if target else not names[0].startswith(".")
            if on:
                prereqs = m.group(2).split(";")[0].replace("|", " ").split()
    return "\n".join(out), prereqs


def make_target(cwd, target, depth):
    """Why running this make target waits, its prerequisites' recipes included."""
    recipe, prereqs = make_rule(cwd, target)
    why = judge(recipe, cwd, depth + 1)
    if why or depth + 1 >= DEPTH:
        return why
    for pre in prereqs:
        why = make_target(cwd, pre, depth + 1)
        if why:
            return f"{pre}, which runs {why}"
    return None


def names_watched(gone):
    return bool(set(re.findall(r"[\w.:-]+", gone.lower())) & (watched_names() | RISKY_WORDS | SQL_WORDS | {"git"}))


def judge(command, cwd, depth=0):
    """Why this command line waits for the user, or None."""
    if not command:
        return None
    got = read_command(command, names_watched)
    if got is None:
        names = set(re.findall(r"[\w.:-]+", normalise(command)))
        hit = sorted(names & watched_names()) or (["git push"] if {"git", "push"} <= names else [])
        return f"a command naming {hit[0]} that could not be read (could not be checked)" if hit else None
    segs, command = got.segs, got.text
    home = os.path.expanduser("~")
    if any(name_of(seg[0]) in SQL_CLIENTS for seg in segs):
        # the whole line, and files fed in by < or cat: SQL can arrive in a heredoc or a pipe
        fed = re.findall(r"<\s*([^\s<>|;&]+)", command)
        fed += [a for seg in segs if name_of(seg[0]) == "cat" for a in seg[1:] if not a.startswith("-")]
        m = DESTRUCTIVE_SQL.search(command + "\n" + "\n".join(
            read(os.path.join(cwd, expand_home(p, home))) for p in fed))
        if m:
            return f"a database client running {m.group(0).strip()[:40]} (destructive database change)"
    for args, repos, moves, unclear in git_calls(segs, cwd):
        if unclear and "push" in args:
            return "a git push from a folder that cannot be worked out (could not be checked)"
        for where in repos:
            push = find_push(args, where)
            if push == UNREADABLE:
                return "a git alias that runs a shell command (could not be checked)"
            if push and not push["dry"]:
                why = protected_push(push, where, moves[where].on if where in moves else None)
                if why:
                    return why
    for seg, places in follow(segs, cwd):
        if name_of(seg[0]) == "git":
            continue
        for place in [p for p in places if p] or [cwd]:
            why = classify(name_of(seg[0]), seg[1:], place, depth)
            if why:
                return why
    return None


def protected_push(push, where, switched=None):
    _, pushes = destinations(push, where, switched and switched[0])
    keep = protected(where)
    if push["mirror"] or push["all"]:
        return "git push --all or --mirror, which updates protected branches (push to a protected branch)"
    hit = next((dst for _, dst in pushes if dst in keep or "*" in dst or unknown(dst)), None)
    return f"git push to {hit} (push to a protected branch)" if hit else None


def ask(command, cwd):
    """The reason this command waits for the user's yes, or None."""
    why = judge(command, cwd)
    if not why:
        return None
    return (f"power-kit ask-first: {why}. This is hard to take back, so it waits for the user's yes. "
            "They can run power-kit disable ask-first to stop these checks.")
