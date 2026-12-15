"""
Cross-platform process tree kill.

Used by the cancel endpoints to stop an in-flight matcher subprocess.
The wrapper script we spawn for each match-run itself spawns child
processes (filter_charities, match_charities, match_advertised), so a
naive `os.kill(pid, SIGTERM)` only kills the wrapper and leaves its
children running — Sonnet keeps getting called, the cost meter keeps
ticking. We need to kill the whole tree.

Two platforms to support:

  - Windows: `taskkill /F /T /PID <pid>`. The `/T` flag walks the
    tree and kills children too; `/F` forces immediate termination.
    Subprocess must have been started without any special flags —
    Windows tracks the parent-child relationship via the kernel.
  - POSIX (Linux, macOS): `os.killpg(os.getpgid(pid), SIGTERM)`.
    Requires the subprocess to have been started with
    `start_new_session=True` so it has its own process group; without
    that, killing the group would also kill the uvicorn parent.

Both code paths are tolerant of "already dead" — if the PID is no
longer running, the call silently no-ops rather than raising. That's
the right behaviour for a cancel endpoint: the user pressed Cancel,
the goal is achieved either way.

In addition to PID-based kill, this module exposes a candidate-id-
based sweep (`kill_matchers_for_candidate`) which finds every
python.exe whose command line references the candidate id and kills
them. Cancel uses both kill paths — the PID-based kill is the fast
path for a single-wrapper run; the sweep is a belt-and-braces cleanup
for situations where multiple matcher subprocesses got spawned (in-
flight guard races, browser double-click, reload-restart orphaning
a previous run's wrapper, etc.) so the user's Cancel always actually
stops every matcher for that candidate, not just the one whose pid
is currently recorded in the status file.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys


def kill_process_tree(pid: int) -> None:
    """Best-effort kill of a process and all its children.

    Never raises — a cancel that fails to find the process is treated
    as success. Callers should still update the status file to
    "cancelled" regardless of this function's outcome.
    """
    if pid is None or pid <= 0:
        return

    if sys.platform == "win32":
        _kill_windows(pid)
    else:
        _kill_posix(pid)


def _kill_windows(pid: int) -> None:
    """Windows: `taskkill /F /T /PID <pid>` walks the process tree."""
    try:
        # `/F` = force, `/T` = kill children too. Discard output.
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=5,
        )
    except Exception:
        # Cancel is best-effort; never let a kill failure crash the API.
        pass


def _kill_posix(pid: int) -> None:
    """POSIX: kill the entire process group with SIGKILL.

    SIGKILL not SIGTERM — task #12 (21 May 2026, the £20-of-Sonnet-
    runaway incident). SIGTERM gets queued by Python during blocking
    httpx calls to Anthropic; with 8 concurrent in-flight calls per
    worker, by the time SIGTERM was delivered another call had
    already fired. SIGKILL can't be ignored — the kernel terminates
    the process unconditionally. We don't need a clean matcher
    shutdown; we need the cost to STOP.

    Requires the subprocess to have been spawned with
    `start_new_session=True` so it has its own process group.
    Falls back to a single-process SIGKILL if the group lookup fails.
    """
    try:
        pgid = os.getpgid(pid)
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        # Process is already gone — that's fine, the cancel achieved
        # its goal.
        pass
    except PermissionError:
        # Process owned by a different user — shouldn't happen in our
        # deployment (uvicorn spawns the matcher, so same uid), but
        # don't crash if it does.
        pass
    except Exception:
        # Fall back to a single-process SIGKILL if the group lookup
        # failed for any other reason. Better than nothing.
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass


def kill_matchers_for_candidate(candidate_id: str) -> list[int]:
    """Find every matcher python.exe running for `candidate_id` and
    kill them. Returns the list of PIDs that were targeted (best-
    effort — some may have died on their own before we got to them).

    Matches by `--candidate <id>` in the command line, OR by the
    wrapper script's `cid = '<id>'` literal embedded in the inline
    `-c` source. Both shapes are how the trigger endpoint launches
    matcher work, so this catches wrappers, filter_charities, and
    match_charities subprocesses indiscriminately.

    Used by Cancel as the belt-and-braces complement to the PID-
    based kill: the PID-based path is the fast happy case; this is
    the cleanup that catches zombies from earlier runs whose pids
    are no longer recorded in the status file.
    """
    if sys.platform == "win32":
        return _kill_matchers_windows(candidate_id)
    return _kill_matchers_posix(candidate_id)


def _kill_matchers_windows(candidate_id: str) -> list[int]:
    """Windows: query WMI for python.exe whose CommandLine references
    the candidate id, then taskkill /F /PID each one."""
    killed: list[int] = []
    try:
        # PowerShell one-liner: get-process by command line, return
        # PIDs only. We then kill each via taskkill (more reliable
        # than Stop-Process in odd edge cases).
        ps_script = (
            "Get-WmiObject Win32_Process -Filter \"Name = 'python.exe'\" "
            "| Where-Object { "
            f"$_.CommandLine -like '*--candidate {candidate_id}*' "
            f"-or $_.CommandLine -like \"*cid = '{candidate_id}'*\" "
            "} | ForEach-Object { $_.ProcessId }"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        for line in (result.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                pid = int(line)
            except ValueError:
                continue
            # taskkill /F /T to walk the tree (catches grandchildren
            # if any), tolerant of "already gone".
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
            )
            killed.append(pid)
    except Exception:
        # Best-effort — never let a sweep failure crash the cancel
        # endpoint. The PID-based kill earlier is the primary path.
        pass
    return killed


def _kill_matchers_posix(candidate_id: str) -> list[int]:
    """POSIX: pgrep for python processes whose command line contains
    `--candidate <id>` or `cid = '<id>'`, then SIGKILL the entire
    process group of each so children die too.

    Task #12 fix (21 May 2026): the previous version sent SIGTERM
    to single pids only. That left two failure modes:
      1. SIGTERM was queued during a blocking Sonnet httpx call and
         never honored before another call fired (the £20 runaway).
      2. Single-pid kill left child match_charities processes
         orphaned when the wrapper died.
    SIGKILL on the process group fixes both.
    """
    killed: list[int] = []
    try:
        # pgrep -f matches against the full command line. We do two
        # searches to cover both invocation shapes (Popen flag vs
        # inline -c source) and dedupe pids.
        seen: set[int] = set()
        for pattern in (f"--candidate {candidate_id}", f"cid = '{candidate_id}'"):
            result = subprocess.run(
                ["pgrep", "-f", pattern],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            for line in (result.stdout or "").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    pid = int(line)
                except ValueError:
                    continue
                if pid in seen:
                    continue
                seen.add(pid)
                try:
                    # Kill the whole process group via SIGKILL — same
                    # logic as `_kill_posix` but discovered by pgrep
                    # instead of from the status file pid.
                    pgid = os.getpgid(pid)
                    os.killpg(pgid, signal.SIGKILL)
                    killed.append(pid)
                except ProcessLookupError:
                    # Already gone — fine.
                    pass
                except Exception:
                    # Fall back to single-pid SIGKILL if pgid lookup
                    # failed (e.g. process exited between pgrep and
                    # getpgid). Better than nothing.
                    try:
                        os.kill(pid, signal.SIGKILL)
                        killed.append(pid)
                    except Exception:
                        pass
    except Exception:
        # Best-effort, same rationale as the Windows path.
        pass
    return killed


# Platform-specific Popen kwargs to make `kill_process_tree` work.
# Callers pass these as **POPEN_PROCESS_GROUP_KWARGS to Popen.
def popen_process_group_kwargs() -> dict:
    """Return the Popen kwargs that put the new subprocess in its own
    process group / job. Needed for `kill_process_tree` to be able to
    reach the whole tree later.

    Windows: no flags needed — taskkill /T uses the kernel's
    parent-child links, which exist regardless of how we spawned.
    POSIX: `start_new_session=True` puts the child in a new session
    (and thus a new process group), so `os.killpg` doesn't accidentally
    take uvicorn down with it.
    """
    if sys.platform == "win32":
        return {}
    return {"start_new_session": True}
