#!/usr/bin/env python3
"""Read-only diagnostic collector for the Billy staking bot.

Collects code, config, schedule, logs and current balances into ONE text file,
with secrets scrubbed, so it can be pasted into a chat safely.

This script CHANGES NOTHING.  It issues no stake, unstake, swap or transfer
command.  Every btcli call it makes is a read.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

WALLET = os.environ.get("BILLY_WALLET", "tao_main")
OUT = os.path.abspath("billy_diagnostic.txt")

SECRET_PATTERNS = [
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"), "[ANTHROPIC_KEY_REDACTED]"),
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_\-]{30,}\b"), "[TELEGRAM_TOKEN_REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), "[API_KEY_REDACTED]"),
    # Consume the REST OF THE LINE after a secret-ish key, not just the next
    # token.  A mnemonic assignment is many whitespace-separated words, and
    # stopping at the first one leaks the other eleven.
    (re.compile(
        r"""(?im)^(\s*["']?(?:api[_-]?key|auth[_-]?token|token|secret"""
        r"""|password|passwd|mnemonic|seed[_-]?phrase|private[_-]?key"""
        r"""|cold-?key[_-]?mnemonic|hot-?key[_-]?mnemonic)["']?\s*[:=]\s*).*$"""),
     r"\1[REDACTED]"),
]

# A bare seed phrase on its own line has no key to match on, so catch it
# structurally: a line that is ONLY a BIP39-length run of short lowercase
# words.  Requiring an exact word count leaves ordinary prose log lines alone.
BIP39_LENGTHS = {12, 15, 18, 21, 24}


def _is_mnemonic_line(line: str) -> bool:
    words = line.strip().strip("\"',").split()
    return (len(words) in BIP39_LENGTHS
            and all(w.isalpha() and w.islower() and 3 <= len(w) <= 8
                    for w in words))


def scrub(text: str) -> str:
    for pat, repl in SECRET_PATTERNS:
        text = pat.sub(repl, text)
    return "\n".join("[MNEMONIC_REDACTED]" if _is_mnemonic_line(ln) else ln
                     for ln in text.split("\n"))


SEARCH_DIRS = [
    os.getcwd(), os.path.expanduser("~"),
    os.path.expanduser("~/billy"), os.path.expanduser("~/tao"),
    os.path.expanduser("~/Documents"), os.path.expanduser("~/Desktop"),
    "C:\\billy", "C:\\tao",
]
CODE_NAMES = ("tao.py", "billy.py")
CONFIG_NAMES = ("config.json", "config.yaml", "config.yml", "billy.json",
                "settings.json", ".env", ".tao_secrets", "tao_config.json")
LOG_HINTS = ("tao", "billy", "stake", "trade")
SKIP_DIRS = {".git", "node_modules", "__pycache__", "venv", ".venv",
             "site-packages", "Library", "AppData", ".cache"}


def run(cmd: list[str], timeout: int = 90) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (p.stdout or "") + (("\n[stderr]\n" + p.stderr) if p.stderr else "")
    except FileNotFoundError:
        return f"[not installed: {cmd[0]}]"
    except subprocess.TimeoutExpired:
        return f"[timed out after {timeout}s]"
    except Exception as exc:
        return f"[error: {exc}]"


def _walk(root_dir, max_depth=3):
    base = root_dir.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root_dir):
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.startswith(".")]
        if dirpath.count(os.sep) - base >= max_depth:
            dirnames[:] = []
        yield dirpath, filenames


def find(names):
    hits = []
    for root_dir in SEARCH_DIRS:
        if not os.path.isdir(root_dir):
            continue
        for dirpath, filenames in _walk(root_dir):
            for fn in filenames:
                if fn in names:
                    p = os.path.join(dirpath, fn)
                    if p not in hits:
                        hits.append(p)
    return hits


def find_logs():
    hits = []
    for root_dir in SEARCH_DIRS:
        if not os.path.isdir(root_dir):
            continue
        for dirpath, filenames in _walk(root_dir):
            for fn in filenames:
                low = fn.lower()
                looks_like_log = (low.endswith((".log", ".jsonl", ".ndjson"))
                                  or ("log" in low and low.endswith(".txt")))
                if looks_like_log and (any(h in low for h in LOG_HINTS)
                                       or "log" in low):
                    p = os.path.join(dirpath, fn)
                    if p not in hits:
                        hits.append(p)
    return hits


def section(fh, title):
    fh.write("\n\n" + "=" * 78 + f"\n{title}\n" + "=" * 78 + "\n")


def emit_file(fh, path, max_bytes, tail=False):
    try:
        size = os.path.getsize(path)
        fh.write(f"\n--- {path}  ({size} bytes)\n")
        with open(path, "r", errors="replace") as src:
            if tail and size > max_bytes:
                src.seek(size - max_bytes)
                fh.write(f"[tail {max_bytes} of {size} bytes]\n")
            data = src.read(max_bytes)
        fh.write(scrub(data))
    except Exception as exc:
        fh.write(f"\n--- {path}  [could not read: {exc}]\n")


def btcli_reads(fh):
    exe = shutil.which("btcli")
    if exe:
        base = [exe]
    else:
        fh.write("\nbtcli not on PATH; trying the Python module instead.\n")
        base = [sys.executable, "-m", "bittensor.cli"]

    fh.write("\n[version]\n" + run(base + ["--version"], 60))

    # Subcommand names differ across btcli versions, so try both spellings.
    # Whichever one the installed version accepts, its output lands here.
    reads = [
        ("stake list", ["stake", "list", "--wallet.name", WALLET]),
        ("stake show (older btcli)", ["stake", "show", "--wallet.name", WALLET]),
        ("wallet overview", ["wallet", "overview", "--wallet.name", WALLET]),
        ("wallet balance", ["wallet", "balance", "--wallet.name", WALLET]),
        ("subnets list", ["subnets", "list"]),
    ]
    for label, args in reads:
        cmd = base + args
        fh.write(f"\n\n[{label}]\n$ {' '.join(cmd)}\n")
        fh.write(run(cmd))


def main() -> int:
    with open(OUT, "w") as fh:
        fh.write("BILLY DIAGNOSTIC BUNDLE  (read-only; nothing was changed)\n")
        fh.write(f"generated : {datetime.now(timezone.utc).isoformat()}\n")
        fh.write(f"wallet    : {WALLET}\n")
        fh.write(f"platform  : {platform.platform()}\n")
        fh.write(f"python    : {sys.version.split()[0]}\n")
        fh.write(f"cwd       : {os.getcwd()}\n")

        section(fh, "1. BOT CODE")
        code = find(CODE_NAMES)
        fh.write(f"found: {code or 'NONE'}\n")
        for p in code[:3]:
            emit_file(fh, p, 120_000)

        section(fh, "2. CONFIG  (secrets scrubbed)")
        cfg = find(CONFIG_NAMES)
        fh.write(f"found: {cfg or 'NONE'}\n")
        for p in cfg[:8]:
            emit_file(fh, p, 20_000)

        section(fh, "3. SCHEDULE (cron / launchd / task scheduler)")
        if os.name == "posix":
            fh.write("\n[crontab -l]\n" + run(["crontab", "-l"]))
            la = os.path.expanduser("~/Library/LaunchAgents")
            if os.path.isdir(la):
                fh.write(f"\n[{la}]\n" + run(["ls", "-la", la]))
        else:
            fh.write("\n[schtasks]\n"
                     + run(["schtasks", "/query", "/fo", "LIST", "/v"], 120))

        section(fh, "4. LOGS AND TRADE HISTORY  (secrets scrubbed)")
        logs = find_logs()
        fh.write(f"found: {logs or 'NONE'}\n")
        for p in logs[:10]:
            emit_file(fh, p, 400_000, tail=True)

        section(fh, "5. CURRENT BALANCES  (read-only btcli)")
        btcli_reads(fh)

        section(fh, "END")
        fh.write("Nothing in this run changed any stake.\n")

    print(f"\nWrote {OUT}  ({os.path.getsize(OUT):,} bytes)")
    print("\nSecrets were scrubbed, but SKIM IT before sharing. Confirm:")
    print("  - no API keys, no bot token, no passwords")
    print("  - no seed phrase / mnemonic")
    print("\nIf it is too large to paste, send sections 3, 4 and 5.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
