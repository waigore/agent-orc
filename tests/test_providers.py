from __future__ import annotations

from agent_orc.providers import is_agy_command, render_command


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
