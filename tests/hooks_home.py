"""The hooks as an install lays them out, <claude home>/power-kit/hooks, in a
temp folder, so a test's gate never takes the repo's parent for the Claude
home (it would under ship's /tmp snapshot)."""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_top = tempfile.mkdtemp(prefix="pk-hooks-")
atexit.register(shutil.rmtree, _top, True)
HOOKS = os.path.join(_top, "claude", "power-kit", "hooks")
shutil.copytree(os.path.join(ROOT, "hooks"), HOOKS)
GATE = os.path.join(HOOKS, "bash_gate.py")


def run_gate(command, *pieces, tool="Bash", cwd=None, env=None, raw=None, gate=GATE):
    """Feed the gate one hook payload, as Claude Code does; raw sends the stdin as given."""
    payload = raw if raw is not None else json.dumps(
        {"tool_name": tool, "tool_input": {"command": command}, "cwd": cwd})
    return subprocess.run([sys.executable, "-B", gate, *pieces], input=payload,
                          capture_output=True, text=True, env=env)
