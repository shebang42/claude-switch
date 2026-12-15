"""Keychain backends.

MacOsKeychain is exercised at the subprocess boundary rather than against the
real login keychain: the class always targets the user's default keychain, so
a live test would write to the same store Claude Code itself reads. The
contract worth pinning here is the command line, since that is what leaks (or
does not leak) a token to process monitors. InMemoryKeychain covers semantics.
"""

import subprocess
from typing import Any

import pytest

from claude_switch.keychain import InMemoryKeychain, KeychainError, MacOsKeychain


class FakeRun:
    """Records subprocess.run calls and replays canned results."""

    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.result = subprocess.CompletedProcess([], returncode, stdout, stderr)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, command, **kwargs):
        self.calls.append({"command": command, **kwargs})
        return self.result


def test_read_hex_decodes_the_stored_payload(monkeypatch):
    fake = FakeRun(stdout="7b2261223a20317d\n")  # {"a": 1}
    monkeypatch.setattr(subprocess, "run", fake)

    assert MacOsKeychain("tester").read("some-service") == '{"a": 1}'
    assert fake.calls[0]["command"] == [
        "security",
        "find-generic-password",
        "-a",
        "tester",
        "-w",
        "-s",
        "some-service",
    ]


def test_read_falls_back_to_plain_text_for_entries_not_written_as_hex(monkeypatch):
    monkeypatch.setattr(subprocess, "run", FakeRun(stdout="not-hex-at-all"))
    assert MacOsKeychain("tester").read("some-service") == "not-hex-at-all"


def test_a_missing_entry_reads_as_none(monkeypatch):
    monkeypatch.setattr(subprocess, "run", FakeRun(returncode=44))
    assert MacOsKeychain("tester").read("some-service") is None


def test_an_empty_entry_reads_as_none(monkeypatch):
    monkeypatch.setattr(subprocess, "run", FakeRun(stdout="  \n"))
    assert MacOsKeychain("tester").read("some-service") is None


def test_a_short_payload_goes_over_stdin_and_never_into_argv(monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(subprocess, "run", fake)

    MacOsKeychain("tester").write("some-service", "secret-token")

    call = fake.calls[0]
    assert call["command"] == ["security", "-i"]
    # The payload reaches security on stdin, hex encoded, never as an argument.
    assert "secret-token" not in " ".join(call["command"])
    assert b"secret-token".hex() in call["input"]
    assert call["input"].endswith("\n")


def test_an_oversized_payload_falls_back_to_argv_rather_than_being_truncated(monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(subprocess, "run", fake)

    # `security -i` reads stdin with a 4096-byte buffer; hex doubles the size.
    MacOsKeychain("tester").write("some-service", "x" * 4096)

    call = fake.calls[0]
    assert call["command"][:2] == ["security", "add-generic-password"]
    assert "-X" in call["command"]
    assert call.get("input") is None


def test_writing_an_empty_payload_is_refused_before_touching_the_keychain(monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(subprocess, "run", fake)

    with pytest.raises(KeychainError, match="refusing to write an empty payload"):
        MacOsKeychain("tester").write("some-service", "")

    assert fake.calls == []


def test_a_failed_write_raises_with_the_reason(monkeypatch):
    monkeypatch.setattr(subprocess, "run", FakeRun(returncode=1, stderr="User interaction denied"))
    with pytest.raises(KeychainError, match="User interaction denied"):
        MacOsKeychain("tester").write("some-service", "payload")


def test_delete_reports_whether_an_entry_was_actually_removed(monkeypatch):
    monkeypatch.setattr(subprocess, "run", FakeRun(returncode=0))
    assert MacOsKeychain("tester").delete("some-service") is True

    monkeypatch.setattr(subprocess, "run", FakeRun(returncode=44))
    assert MacOsKeychain("tester").delete("some-service") is False


def test_the_account_defaults_to_the_current_user(monkeypatch):
    fake = FakeRun(returncode=44)
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr("claude_switch.keychain.getuser", lambda: "someone")

    MacOsKeychain().read("some-service")

    assert "someone" in fake.calls[0]["command"]


def test_the_in_memory_double_round_trips_and_records_operations():
    keychain = InMemoryKeychain()
    assert keychain.read("a") is None

    keychain.write("a", "payload")
    assert keychain.read("a") == "payload"
    assert keychain.delete("a") is True
    assert keychain.delete("a") is False
    assert keychain.items() == {}
    assert keychain.operations == [
        ("read", "a"),
        ("write", "a"),
        ("read", "a"),
        ("delete", "a"),
        ("delete", "a"),
    ]


def test_the_in_memory_double_also_refuses_an_empty_payload():
    with pytest.raises(KeychainError):
        InMemoryKeychain().write("a", "")


def test_a_profile_slot_uses_claude_codes_hashed_service_name():
    from claude_switch.keychain import keychain_service_for_config_dir

    keychain = MacOsKeychain("tester")
    assert keychain.profile_service("~/.claude-work") == keychain_service_for_config_dir(
        "~/.claude-work"
    )
    assert keychain.profile_service(None) == "Claude Code-credentials"
