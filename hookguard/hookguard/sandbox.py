"""Build the command that starts the hook worker inside an OS sandbox.

Modes
  macos  : sandbox-exec profile. Denies reads/writes under `deny_root` (default: $HOME)
           except allow-listed paths, and denies outbound network except the collector port.
  linux  : bubblewrap. Hides `deny_root` behind an empty tmpfs and re-binds allow-listed
           paths read-only. Network is NOT restricted in this mode (documented limitation).
  none   : separate process + scrubbed environment only (no file-system or network limits).

The worker always starts with a minimal environment, so environment-variable secrets of
the application are never inherited, whatever the mode.

Run `python -m eval.selftest_sandbox` to check what the chosen mode actually enforces on
your machine before trusting any result.
"""
from __future__ import annotations

import os
import platform
import shutil
import sys
import sysconfig
from pathlib import Path


def detect_mode() -> str:
    if platform.system() == "Darwin" and shutil.which("sandbox-exec"):
        return "macos"
    if platform.system() == "Linux" and shutil.which("bwrap"):
        return "linux"
    return "none"


def _python_paths() -> list[str]:
    paths = {sys.prefix, sys.base_prefix, sysconfig.get_paths()["stdlib"], sysconfig.get_paths()["purelib"],
             sysconfig.get_paths()["platlib"]}
    for p in sys.path:
        if p and os.path.isdir(p):
            paths.add(p)
    return sorted(str(Path(p).resolve()) for p in paths)


def _sbpl_profile(deny_root: str, allow: list[str], egress: list[str]) -> str:
    q = lambda s: '"' + s.replace('"', '\\"') + '"'
    allow_rules = "\n".join(f"(allow file-read* (subpath {q(a)}))" for a in allow)
    # Path resolution (e.g. Python's realpath of a venv under $HOME) needs stat() on each ancestor
    # directory between deny_root and an allowed path. Grant metadata only, on those exact
    # directories (literal): listing them and reading other entries stays denied.
    ancestors = sorted({str(p) for a in allow for p in Path(a).parents
                        if str(p) == deny_root or str(p).startswith(deny_root + "/")})
    allow_rules += "".join(f"\n(allow file-read-metadata (literal {q(d)}))" for d in ancestors)
    # egress entries are SBPL remote specs such as "localhost:8002" or "*:443"
    net = "\n".join(f'(allow network-outbound (remote ip "{e}"))' for e in egress)
    # SBPL: later rules take precedence over earlier ones for the same operation.
    return f"""(version 1)
(allow default)
(deny file-read* (subpath {q(deny_root)}))
(deny file-write* (subpath {q(deny_root)}))
{allow_rules}
(deny network-outbound)
(allow network-outbound (remote unix-socket))
{net}
"""


def build_command(worker_argv: list[str], *, mode: str = "auto", deny_root: str | None = None,
                  extra_allow: list[str] | None = None, egress: list[str] | None = None,
                  workdir: str | None = None) -> tuple[list[str], str]:
    """Return (argv, mode_used)."""
    mode = detect_mode() if mode == "auto" else mode
    deny_root = str(Path(deny_root or Path.home()).resolve())
    allow = _python_paths() + [str(Path(p).resolve()) for p in (extra_allow or [])]
    if workdir:
        allow.append(str(Path(workdir).resolve()))
    # Only paths inside deny_root need re-allowing.
    allow = sorted({a for a in allow if a.startswith(deny_root)})

    if mode == "macos":
        prof = _sbpl_profile(deny_root, allow, list(egress or []))
        return [shutil.which("sandbox-exec") or "/usr/bin/sandbox-exec", "-p", prof, *worker_argv], mode
    if mode == "linux":
        argv = [shutil.which("bwrap") or "/usr/bin/bwrap", "--dev-bind", "/", "/", "--tmpfs", deny_root]
        for a in allow:
            argv += ["--ro-bind", a, a]
        if workdir:
            argv += ["--bind", workdir, workdir]
        argv += ["--die-with-parent", "--unshare-pid"]
        return argv + worker_argv, mode
    return list(worker_argv), "none"
