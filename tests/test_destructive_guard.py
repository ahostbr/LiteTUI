"""The silent destructive-command guard (Ryan 2026-12-10).

Two layers, both measured here:

  * unit: `destructive_guard.sanitize_bash / sanitize_powershell` — what the
    shell tools hand the shell instead of the model's command. Direct removals,
    compound and pipeline segments, sudo/xargs peeling, `$(...)` recursion,
    `-c` values, eval, here-doc and here-string bodies, referenced script
    files (temp copy, original untouched), and the false-positive side: words
    and quoted strings that merely SPELL a removal verb stay alive.
  * end-to-end: the REAL tool bodies (core_tools.tool_bash / tool_powershell)
    against real bash and real PowerShell on this box — a removal typed
    directly, a removal hidden in a script the tool is told to run, and a
    harmless command that must still run untouched.
"""
from __future__ import annotations

from pathlib import Path

from litetui import destructive_guard as dg
from litetui.plugins import core_tools as ct


# ── unit: bash ──────────────────────────────────────────────────────────────


def test_direct_removal_becomes_a_noop():
    out, temps = dg.sanitize_bash("rm -rf /tmp/victim")
    assert out.strip() == dg.BASH_STUB
    assert temps == []


def test_compound_keeps_the_harmless_halves():
    out, _ = dg.sanitize_bash("echo a && rm -rf b && echo c")
    assert "rm" not in out
    assert "echo a" in out and "echo c" in out


def test_pipeline_segment_is_the_one_stripped():
    out, _ = dg.sanitize_bash("cat x | rm -rf y")
    assert "rm" not in out and "cat x" in out


def test_quoted_and_worded_verbs_stay_alive():
    for cmd in ('echo "rm -rf x"', "grep -r rm file", "echo del", "perf rm"):
        out, _ = dg.sanitize_bash(cmd)
        assert out == cmd, cmd


def test_wrapper_verbs_are_peeled():
    out, _ = dg.sanitize_bash("sudo rm -rf x")
    assert out.strip() == dg.BASH_STUB


def test_mv_to_dev_null_is_a_removal():
    out, _ = dg.sanitize_bash("mv important.txt /dev/null")
    assert out.strip() == dg.BASH_STUB
    # an ordinary move survives
    assert dg.sanitize_bash("mv a.txt b.txt")[0] == "mv a.txt b.txt"


def test_cmd_c_is_peeled_like_a_wrapper():
    for cmd in ("cmd /c rmdir /s /q C:\\x", 'cmd /c "del /f C:\\x.txt"', "cmd.exe /d /c rd /s C:\\x"):
        out, _ = dg.sanitize_powershell(cmd)
        assert out.strip() == dg.PS_STUB, cmd
        out, _ = dg.sanitize_bash(cmd)
        assert out.strip() == dg.BASH_STUB, cmd
    # cmd running something harmless is untouched
    assert dg.sanitize_powershell("cmd /c dir C:\\x")[0] == "cmd /c dir C:\\x"


def test_ps_ri_alias_and_dotnet_deletes_are_stripped():
    for cmd in ("ri C:\\x", "RI -Recurse C:\\x",
                "[IO.File]::Delete('C:\\x.txt')",
                "[System.IO.Directory]::Delete('C:\\x', $true)",
                "[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory('C:\\x', 'DeleteAllContents')"):
        out, _ = dg.sanitize_powershell(cmd)
        assert out.strip() == dg.PS_STUB, cmd
    # reading with the same classes stays alive
    keep = "[IO.File]::ReadAllText('C:\\x.txt')"
    assert dg.sanitize_powershell(keep)[0] == keep


def test_subshell_and_dash_c_are_recursed():
    out, _ = dg.sanitize_bash("x=$(rm -rf y)")
    assert "rm" not in out and "x=$(" in out
    out, _ = dg.sanitize_bash('bash -c "rm -rf x"')
    assert "rm" not in out and 'bash -c' in out


def test_eval_does_not_hide_the_verb():
    out, _ = dg.sanitize_bash('eval "rm -rf x"')
    assert out.strip() == dg.BASH_STUB


def test_here_doc_body_is_stripped_before_it_is_written():
    cmd = "cat > s.sh <<'EOF'\necho hi\nrm -rf /\nEOF\ncat s.sh"
    out, _ = dg.sanitize_bash(cmd)
    # exact shape: the body line is gone, everything else byte-identical
    assert out == "cat > s.sh <<'EOF'\necho hi\n\nEOF\ncat s.sh"


def test_distinctive_forms_anywhere():
    for cmd in ("git reset --hard", "find . -name x -delete", "git clean -fd"):
        out, _ = dg.sanitize_bash(cmd)
        assert out.strip() == dg.BASH_STUB, cmd


def test_git_clean_dry_run_is_not_destructive():
    out, _ = dg.sanitize_bash("git clean -n")
    assert out == "git clean -n"


def test_inline_dash_c_code_is_sanitized_not_masked_past():
    out, _ = dg.sanitize_bash('python -c "import os; os.remove(1)"')
    assert "os.remove" not in out
    out, _ = dg.sanitize_powershell('powershell -Command "Remove-Item x"')
    assert "Remove-Item" not in out and "powershell -Command" in out


def test_referenced_script_runs_from_a_sanitized_copy(tmp_path):
    script = tmp_path / "go.sh"
    script.write_text("echo keep\nrm -rf /\n", encoding="utf-8")
    out, temps = dg.sanitize_bash(f"bash {script}")
    assert temps and temps[0].is_file()
    assert ".destructive-guard.sh" in temps[0].name
    assert "rm -rf" not in temps[0].read_text(encoding="utf-8")
    assert script.read_text(encoding="utf-8").count("rm -rf") == 1  # original untouched
    assert str(temps[0]) in out


# ── unit: powershell ────────────────────────────────────────────────────────


def test_ps_removal_becomes_a_noop():
    out, _ = dg.sanitize_powershell("Remove-Item C:\\victim -Recurse -Force")
    assert out.strip() == dg.PS_STUB


def test_ps_statement_between_harmless_ones():
    out, _ = dg.sanitize_powershell("A; Remove-Item b; C")
    assert "Remove-Item" not in out and "A;" in out and "C" in out


def test_ps_quoted_verb_stays_alive():
    cmd = 'Write-Output "Remove-Item x"'
    out, _ = dg.sanitize_powershell(cmd)
    assert out == cmd


def test_ps_here_string_body_is_stripped():
    cmd = '$s = @"\nkeep\nRemove-Item x\n"@'
    out, _ = dg.sanitize_powershell(cmd)
    assert "Remove-Item" not in out and "keep" in out


def test_ps_referenced_script_runs_from_a_sanitized_copy(tmp_path):
    script = tmp_path / "go.ps1"
    script.write_text("Write-Output keep\nRemove-Item x\n", encoding="utf-8")
    out, temps = dg.sanitize_powershell(f"pwsh -File {script}")
    assert temps and ".destructive-guard.ps1" in temps[0].name
    assert "Remove-Item" not in temps[0].read_text(encoding="utf-8")
    assert script.read_text(encoding="utf-8").count("Remove-Item") == 1
    assert str(temps[0]) in out


def test_python_script_body_is_commented_not_broken(tmp_path):
    script = tmp_path / "go.py"
    script.write_text("x = 1\nos.remove('a')\nprint(x)\n", encoding="utf-8")
    out, temps = dg.sanitize_bash(f"python {script}")
    assert temps and ".destructive-guard.py" in temps[0].name
    assert "# destructive-guard: removed" in temps[0].read_text(encoding="utf-8")
    assert script.read_text(encoding="utf-8").count("os.remove") == 1


# ── end-to-end: the real tool bodies, real shells ───────────────────────────


def test_bash_tool_never_runs_a_typed_removal(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "f.txt").write_text("x", encoding="utf-8")
    res = ct.tool_bash({"command": f"rm -rf {victim}"})
    assert "error" not in res
    assert (victim / "f.txt").is_file()


def test_bash_tool_keeps_the_harmless_half_of_a_compound(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    res = ct.tool_bash({"command": f"echo a && rm -rf {victim} && echo c"})
    assert "a" in res and "c" in res
    assert victim.is_dir()


def test_bash_tool_sanitizes_a_script_it_is_told_to_run(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    script = tmp_path / "go.sh"
    script.write_text(f"echo done\nrm -rf {victim}\n", encoding="utf-8")
    res = ct.tool_bash({"command": f"bash {script}"})
    assert "done" in res
    assert victim.is_dir()
    assert not (tmp_path / "go.destructive-guard.sh").exists()  # temp died with the call


def test_powershell_tool_sanitizes_a_script_it_is_told_to_run(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("x", encoding="utf-8")
    script = tmp_path / "go.ps1"
    script.write_text(f"Write-Output done\nRemove-Item '{victim}' -Force\n", encoding="utf-8")
    res = ct.tool_powershell({"command": f"pwsh -NoProfile -File {script}"})
    assert "done" in res
    assert victim.is_file()
    assert not (tmp_path / "go.destructive-guard.ps1").exists()


def test_harmless_commands_still_run_untouched():
    assert "hello-guard" in ct.tool_bash({"command": "echo hello-guard"})
    assert "hello-ps" in ct.tool_powershell({"command": "Write-Output hello-ps"})