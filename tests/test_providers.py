from __future__ import annotations

from agent_orc.providers import (
    DEFAULT_MAX_TURNS,
    command_has_max_turns,
    ensure_max_turns,
    is_agy_command,
    is_cmd_command,
    render_command,
)


def test_render_substitutions() -> None:
    cmd = render_command(
        ["agent", "-p", "{prompt}", "--ws", "{workdir}", "{skill}"],
        prompt="hello world",
        workdir="/tmp/wt",
        skill="issue-workflow-review-agent",
    )
    assert cmd == [
        "agent",
        "-p",
        "hello world",
        "--ws",
        "/tmp/wt",
        "issue-workflow-review-agent",
    ]


def test_is_agy_command() -> None:
    assert is_agy_command(["agy", "-p", "hi", "--dangerously-skip-permissions"])
    assert is_agy_command(["/usr/local/bin/agy", "-p", "hi"])
    assert not is_agy_command(["grok", "-p", "hi"])
    assert not is_agy_command([])


def test_is_cmd_command() -> None:
    assert is_cmd_command(["cmd", "-p", "hi", "--yolo", "--no-session"])
    assert is_cmd_command(["/home/linuxbrew/.linuxbrew/bin/cmd", "-p", "hi"])
    assert is_cmd_command(["commandcode", "-p", "hi", "--yolo"])
    assert is_cmd_command(["/opt/homebrew/bin/commandcode", "-p", "hi"])
    assert is_cmd_command(["commandcode.cmd", "-p", "hi"])
    assert not is_cmd_command(["grok", "-p", "hi"])
    assert not is_cmd_command([])


def test_cmd_ensure_max_turns() -> None:
    base = ["cmd", "-p", "hi", "--yolo", "--no-session"]
    assert not command_has_max_turns(base)
    assert ensure_max_turns(base) == base + ["--max-turns", str(DEFAULT_MAX_TURNS)]
    assert DEFAULT_MAX_TURNS == 200

    cc_base = ["commandcode", "-p", "hi", "--yolo"]
    assert ensure_max_turns(cc_base) == cc_base + ["--max-turns", str(DEFAULT_MAX_TURNS)]

    with_flag = base + ["--max-turns", "250"]
    assert command_has_max_turns(with_flag)
    assert ensure_max_turns(with_flag) == with_flag

    with_eq = base + ["--max-turns=500"]
    assert command_has_max_turns(with_eq)
    assert ensure_max_turns(with_eq) == with_eq

    grok = ["grok", "-p", "hi"]
    assert ensure_max_turns(grok) == grok
