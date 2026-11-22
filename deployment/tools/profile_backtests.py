"""Measure peak resident memory of one serial backtest or request in a child process."""

import argparse
from contextlib import suppress
import json
import os
import signal
import subprocess
import sys
import time

import psutil


def limit_reached(pid: int, start: float, seconds: float, mib: int) -> str | None:
    """Return the breached limit while the measured process is still available."""
    if time.monotonic() - start >= seconds:
        return "time limit"
    with suppress(psutil.NoSuchProcess, ProcessLookupError):
        if psutil.Process(pid).memory_info().rss > mib * 2 ** 20:
            return "RSS limit"
    return None


def print_measurement(reason: str | None, code: int, start: float, peak: int) -> None:
    """Convert kernel peak RSS units to MiB and report the child result."""
    unit = 1 if sys.platform == "darwin" else 1024
    print(json.dumps({"outcome": reason or ("completed" if code == 0 else "failed"),
                      "exit_code": code, "elapsed_seconds": round(time.monotonic() - start, 3),
                      "peak_rss_mib": round(peak * unit / 2 ** 20, 2)}), flush=True)


def main() -> int:
    """Run a serial command and print OS-reported peak RSS, elapsed time and outcome."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--mib", type=int, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.seconds <= 0 or args.mib <= 0:
        parser.error("positive limits and a command are required")
    start = time.monotonic()
    process = subprocess.Popen(command, start_new_session=True)
    reason = None
    try:
        while True:
            pid, status, usage = os.wait4(process.pid, os.WNOHANG)
            if pid:
                process.returncode = os.waitstatus_to_exitcode(status)
                break
            if reason is None:
                reason = limit_reached(process.pid, start, args.seconds, args.mib)
                if reason:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
            time.sleep(0.05)
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    code = os.waitstatus_to_exitcode(status)
    print_measurement(reason, code, start, usage.ru_maxrss)
    return 124 if reason else code


if __name__ == "__main__":
    raise SystemExit(main())
