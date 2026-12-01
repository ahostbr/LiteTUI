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


def test_shell_read_only_accepts_plain_reads():
    for cmd in ("cat a.txt", "ls -la src", "rg -n foo src | head -20", "git log --oneline -5",
                "git status", "git diff HEAD~1 -- a.py", "git show 03f1099:src/x.py", "wc -l a b",
                "grep -rn 'a|b' src", "tail -n 50 build.log", "findstr /n foo a.txt", "type a.txt"):
        assert parallel_tools.shell_read_only(cmd, "bash"), cmd
    for cmd in ("Get-Content x.txt -TotalCount 20", "Get-ChildItem src -Recurse | Select-String foo",
                "gci C:\\Projects\\x", "sls pattern file.txt", "dir"):
        assert parallel_tools.shell_read_only(cmd, "powershell"), cmd


def test_shell_read_only_refuses_anything_it_cannot_prove():
    for cmd in ("cat a > b", "cat a >> b", "ls; rm x", "ls && rm x", "ls || true", "ls &", "rm a",
                "cat a | tee b", "ls | xargs rm", "git push", "git -C x log", "git", "git diff --output=x",
                "git log --output x", "git diff --ext-diff", "rg --pre sh foo", "rg -z foo",
                "tail -f log", "echo $(rm x)", "cat `rm x`", "FOO=1 cat a", "cat a\nrm b", "", "   ",
                "./cat a", "C:/tools/cat.exe a", "cat 'a", "cat <(rm x)", "cat a |", "| cat a", "ls !(x)",
                None):
        assert not parallel_tools.shell_read_only(cmd, "bash"), cmd
    for cmd in ("Get-Content x -Wait", "ls | % { $_.Delete() }", "Get-ChildItem | Remove-Item",
                "gci | ForEach-Object Delete", "& notepad", ". ./x.ps1", "Get-Content @args",
                "Get-ChildItem | Set-Content y", "Out-File x"):
        assert not parallel_tools.shell_read_only(cmd, "powershell"), cmd


class _StubPolicy:
    def __init__(self, caps):
        self.caps = frozenset(caps)

    def classify(self, args, workspace, *, shell=None, trusted_interpreters=()):
        return self.caps


def test_shell_reads_qualify_only_when_auto_allowed():
    yes, no = (lambda n, a: True), (lambda n, a: False)
    shell = tool_policy.SHELL_POLICY
    assert parallel_tools.concurrent_safe("bash", {"command": "ls src"}, shell, tool_policy.AUTONOMOUS, WS,
                                          backgroundable=lambda n: True, auto_allowed=yes)
    assert parallel_tools.concurrent_safe("powershell", {"command": "Get-Content a.txt", "timeout": 30}, shell,
                                          tool_policy.AUTONOMOUS, WS, backgroundable=lambda n: True,
                                          auto_allowed=yes)
    # a prompt would be needed, no answer, or not a provable read: runs in order as before
    assert not parallel_tools.concurrent_safe("bash", {"command": "ls"}, shell, tool_policy.AUTONOMOUS, WS,
                                              backgroundable=never_bg, auto_allowed=no)
    assert not safe("bash", {"command": "ls"}, shell)
    assert not parallel_tools.concurrent_safe("bash", {"command": "rm -rf x"}, shell, tool_policy.AUTONOMOUS, WS,
                                              backgroundable=never_bg, auto_allowed=yes)
    # background runs and extra arguments never join
    assert not parallel_tools.concurrent_safe("bash", {"command": "ls", "background": True}, shell,
                                              tool_policy.AUTONOMOUS, WS, backgroundable=never_bg, auto_allowed=yes)
    assert not parallel_tools.concurrent_safe("bash", {"command": "ls", "cwd": "C:/"}, shell,
                                              tool_policy.AUTONOMOUS, WS, backgroundable=never_bg, auto_allowed=yes)
    # whatever the deny floor flags (classify_shell -> DESTRUCTIVE_IRREVERSIBLE) stays out
    flagged = _StubPolicy({tool_policy.PROCESS_EXECUTION, tool_policy.DESTRUCTIVE_IRREVERSIBLE})
    assert not parallel_tools.concurrent_safe("bash", {"command": "ls"}, flagged, tool_policy.AUTONOMOUS, WS,
                                              backgroundable=never_bg, auto_allowed=yes)
    # an auto_allowed that raises fails closed
    def boom(n, a):
        raise RuntimeError("x")
    assert not parallel_tools.concurrent_safe("bash", {"command": "ls"}, shell, tool_policy.AUTONOMOUS, WS,
                                              backgroundable=never_bg, auto_allowed=boom)


def test_prompt_note_names_shell_reads():
    assert "read-only shell commands" in parallel_tools.PROMPT_NOTE
    assert "git status/log/diff/show" in parallel_tools.PROMPT_NOTE


def test_leading_batch_needs_two_and_stops_at_the_first_unsafe_call():
    assert parallel_tools.leading_batch([True, True, False, True]) == 2
    assert parallel_tools.leading_batch([True, False, True, True]) == 0
    assert parallel_tools.leading_batch([False, True, True]) == 0
    assert parallel_tools.leading_batch([True, True, True]) == 3
    assert parallel_tools.leading_batch([]) == 0
