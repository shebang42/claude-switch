"""Detection of running Claude Code sessions.

Swapping credentials underneath a live session is unsafe. Claude Code memoises
the OAuth tokens per process and writes refreshed tokens back to the live
credential slot, so a session started under one account can overwrite whichever
account was swapped in behind it.
"""

import subprocess


def running_sessions() -> list[int]:
    """PIDs of Claude Code processes currently running.

    Returns:
        Matching PIDs, excluding this process. Empty when none are found or
        when ``pgrep`` is unavailable.
    """
    try:
        result = subprocess.run(
            ["pgrep", "-x", "claude"], capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        return []
    if result.returncode != 0:
        return []
    pids = []
    for line in result.stdout.split():
        try:
            pids.append(int(line))
        except ValueError:
            continue
    return pids
