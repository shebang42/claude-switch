"""Detection of running Claude Code sessions."""

import subprocess

from claude_switch.process import running_sessions


class FakePgrep:
    def __init__(self, returncode: int = 0, stdout: str = "") -> None:
        self.result = subprocess.CompletedProcess([], returncode, stdout, "")
        self.command: list[str] | None = None

    def __call__(self, command, **kwargs):
        self.command = command
        return self.result


def test_matching_processes_are_returned_as_pids(monkeypatch):
    fake = FakePgrep(stdout="123\n456\n")
    monkeypatch.setattr(subprocess, "run", fake)

    assert running_sessions() == [123, 456]
    # -x so that a process merely containing "claude" does not count.
    assert fake.command == ["pgrep", "-x", "claude"]


def test_no_matches_reads_as_no_sessions(monkeypatch):
    monkeypatch.setattr(subprocess, "run", FakePgrep(returncode=1))
    assert running_sessions() == []


def test_unparsable_output_is_skipped_rather_than_crashing_the_switch(monkeypatch):
    monkeypatch.setattr(subprocess, "run", FakePgrep(stdout="123\nnot-a-pid\n456\n"))
    assert running_sessions() == [123, 456]


def test_a_missing_pgrep_does_not_block_the_user(monkeypatch):
    def missing(command, **kwargs):
        raise FileNotFoundError("pgrep")

    monkeypatch.setattr(subprocess, "run", missing)
    assert running_sessions() == []
