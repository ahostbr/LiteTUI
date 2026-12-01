"""T1455: which calls may run together (parallel_tools)."""

from pathlib import Path

from litetui import parallel_tools, tool_policy

WS = Path(".").resolve()
never_bg = lambda _name: False  # noqa: E731


def safe(name, args, policy, profile=tool_policy.AUTONOMOUS, bg=never_bg):
    return parallel_tools.concurrent_safe(name, args, policy, profile, WS, backgroundable=bg)


def test_reads_and_network_reads_qualify():
    assert safe("read", {"path": "a"}, tool_policy.READ_POLICY)
    assert safe("web_fetch", {"url": "https://x"}, tool_policy.NETWORK_READ_POLICY)


def test_writes_shells_and_excluded_tools_do_not():
    assert not safe("write", {"path": "a", "content": "x"}, tool_policy.WRITE_POLICY)
    assert not safe("bash", {"command": "ls"}, tool_policy.SHELL_POLICY)
    assert not safe("view_image", {"path": "a.png"}, tool_policy.READ_POLICY)
    assert not safe("ask_user_question", {}, tool_policy.USER_QUESTION_POLICY)
    assert not safe("read", {"path": "a"}, None)
    assert not safe("read", "not a dict", tool_policy.READ_POLICY)
    assert not safe("powershell", {"command": "dir"}, tool_policy.READ_POLICY, bg=lambda n: True)


def test_argument_classified_tools_follow_their_arguments():
    assert safe("chrome", {"action": "text"}, tool_policy.CHROME_POLICY)
    assert not safe("chrome", {"action": "nav"}, tool_policy.CHROME_POLICY)
    assert safe("harness", {"action": "discover"}, tool_policy.HARNESS_POLICY)
    assert not safe("harness", {"action": "send"}, tool_policy.HARNESS_POLICY)


def test_leading_batch_needs_two_and_stops_at_the_first_unsafe_call():
    assert parallel_tools.leading_batch([True, True, False, True]) == 2
    assert parallel_tools.leading_batch([True, False, True, True]) == 0
    assert parallel_tools.leading_batch([False, True, True]) == 0
    assert parallel_tools.leading_batch([True, True, True]) == 3
    assert parallel_tools.leading_batch([]) == 0
