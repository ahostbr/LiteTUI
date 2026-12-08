"""T0331 output-containment negatives. No command strings are executed."""
import pytest

from litetui import tool_policy as tp
from litetui import worktree_scope


@pytest.fixture
def paths(tmp_path, monkeypatch):
    root = tmp_path / 'own'
    root.mkdir()
    (root / '.git').write_text('gitdir: /repo/.git/worktrees/own\n')
    temp = tmp_path / 'temp'
    temp.mkdir()
    foreign = tmp_path / 'foreign'
    foreign.mkdir()
    monkeypatch.setenv('TEMP', str(temp))
    monkeypatch.setenv('TMP', str(temp))
    return root, temp, foreign


def decide(command, root):
    return tp.evaluate(tp.INTERACTIVE, tp.SHELL_POLICY, {'command': command}, root,
                       shell='powershell', tool_name='powershell')


@pytest.mark.parametrize('shape', ['git status > {p}', 'git status 2> {p}',
                                  'git status *> {p}', 'git status >> {p}',
                                  'Get-Content a | Tee-Object -FilePath {p}'])
def test_all_file_output_forms_prove_target(paths, shape):
    root, temp, foreign = paths
    for target in (root / 'log', temp / 'log'):
        assert decide(shape.format(p='"' + target.as_posix() + '"'), root).action == tp.ALLOW
    assert decide(shape.format(p='"' + (foreign / 'log').as_posix() + '"'), root).action == tp.CONFIRM


@pytest.mark.parametrize('command', [
    'git status > $unknown/log', 'git status > $env:UNKNOWN/log',
    'git status > C:relative', 'git status > HKLM:log',
    'git status > log:stream', 'git status > ../own-other/log',
    '$env:TEMP=Get-Content config; git status > $env:TEMP/log',
    'Get-Content a | Tee-Object -Variable result -FilePath ../foreign/log',
    'Get-Content a | Tee-Object -FilePath ../foreign/log -Variable result',
    'Set-Location missing; git status > log', 'Pop-Location; git status > log',
    'git diff --output=../foreign/log > log',
    'Set-Variable env:TEMP ../foreign; git status > $env:TEMP/log',
    'Set-Item env:TEMP ../foreign; git status > $env:TEMP/log',
    'cmd /c "cd ../foreign & git status > log"',
    'Get-Content a | Tee-Object -FilePath `$env:TEMP/log',
    "Get-Content a | Tee-Object -FilePath '$env:TEMP/log'",
])
def test_unproved_output_never_uses_exception(paths, command):
    root, _, _ = paths
    assert decide(command, root).action == tp.CONFIRM


def test_literal_path_assignment_can_be_proved(paths):
    root, temp, _ = paths
    command = f"$log='{temp.as_posix()}/log'; git status > $log"
    assert decide(command, root).action == tp.ALLOW


@pytest.mark.parametrize('template', [
    "$HOME='{root}'; git status > $HOME/log",
    "$PID='{root}'; git status > $PID/log",
    "$log='{root}/log'; Get-Content config | Tee-Object -Variable log; git status > $log",
    "$log='{root}/log'; Get-Content config -OutVariable log; git status > $log",
    "$log='{root}/log'; Get-Content config -ov log; git status > $log",
    "$log='{root}/log'; Get-Content config -OutVariable:log; git status > $log",
    "$log='{root}/log'; Get-Content config -OV +log; git status > $log",
    "$log='{root}/log'; Get-Content config -PipelineVariable log; git status > $log",
    "$log='{root}/log'; Get-Content config -Pip log; git status > $log",
    "$log='{root}/log'; Get-Content config -Pipeline log; git status > $log",
    "$log='{root}/log'; Get-Content config | Tee-Object -Variable local:log; git status > $log",
    "$log='{root}/log'; Get-Content config | Tee-Object -Variable script:log; git status > $log",
    "$log='{root}/log'; Get-Content config | Tee-Object -Variable global:log; git status > $log",
    "$LASTEXITCODE='{root}/log'; git status > $LASTEXITCODE",
    'Microsoft.PowerShell.Utility\\Tee-Object -Variable log; git status > $env:TEMP/log',
    'Push-Location "{foreign}"; git status > log',
    'Microsoft.PowerShell.Management\\Set-Location "{foreign}"; git status > log',
    'Microsoft.PowerShell.Management\\Push-Location "{foreign}"; git status > log',
])
def test_review_unrepresented_state_never_proves_output(paths, template):
    root, _, foreign = paths
    command = template.format(root=root.as_posix(), foreign=foreign.as_posix())
    d = decide(command, root)
    assert d.action == tp.CONFIRM and d.danger == tp.OVERWRITE


@pytest.mark.parametrize('template', [
    "$log='{root}/log'; Get-Content config | Tee-Object -Variable other; git status > $log",
    'Push-Location "{root}"; git status > log',
    "$log='{root}/log'; Get-Content config -ReadCount 5; git status > $log",
])
def test_review_safe_state_controls(paths, template):
    root, _, _ = paths
    assert decide(template.format(root=root.as_posix()), root).action == tp.ALLOW


def test_cd_tracks_output_location(paths):
    root, temp, foreign = paths
    assert decide(f'Set-Location "{temp.as_posix()}"; git status > log', root).action == tp.ALLOW
    assert decide(f'Set-Location "{foreign.as_posix()}"; git status > log', root).action == tp.CONFIRM


def test_symlink_escape_not_a_contained_output(paths):
    root, _, foreign = paths
    link = root / 'linked'
    try:
        link.symlink_to(foreign, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f'symlink creation unavailable: {exc}')
    assert decide('git status > linked/log', root).action == tp.CONFIRM


def test_card_scratch_derived_from_own_tree_only(paths, monkeypatch):
    root, _, foreign = paths
    base = root / 'scratch'
    card = base / 'T0331' / 'LiteTUI'
    monkeypatch.setenv('LITETUI_OUTPUT_SCRATCH_ROOTS', str(base))
    monkeypatch.setattr(worktree_scope, 'own_roots', lambda *args: [card])
    roots, _ = worktree_scope.output_context(root, None)
    assert card.parent.resolve() in roots
    assert (base / 'T0332').resolve() not in roots
    monkeypatch.setattr(worktree_scope, 'own_roots', lambda *args: [foreign])
    roots, _ = worktree_scope.output_context(root, None)
    assert foreign.parent not in roots


# ── D4(a) (2026-12-08): the writer verbs join the output exemption ──────────
# Sender ruling: Set-Content / Add-Content / Out-File with LITERAL targets
# under a trusted root are exempt like `>` redirects and tee; copy/move are
# NEVER exempt; variable or ambiguous targets still confirm.

WRITER_POSITIVES = [
    'Set-Content -Path "{p}" -Value "x"',
    'Set-Content -LiteralPath "{p}" -Value "x"',
    'Set-Content "{p}" -Value "x"',
    'Set-Content -Path "{p}" -NoNewline -Value "x"',
    'Set-Content -Path "{p}" -Encoding utf8 -Value "x"',
    'Add-Content -Path "{p}" -Value "more"',
    'Add-Content "{p}" -Value "more"',
    'Out-File -FilePath "{p}" -InputObject "x"',
    'Out-File -FilePath "{p}" -Append -InputObject "x"',
]


@pytest.mark.parametrize('template', WRITER_POSITIVES)
def test_literal_writer_targets_under_trusted_roots_are_exempt(paths, template):
    root, temp, _ = paths
    for target in (root / 'log', temp / 'log'):
        command = template.format(p=target.as_posix())
        assert decide(command, root).action == tp.ALLOW, command


@pytest.mark.parametrize('template', WRITER_POSITIVES)
def test_writer_targets_outside_trusted_roots_still_confirm(paths, template):
    root, _, foreign = paths
    command = template.format(p=(foreign / 'log').as_posix())
    d = decide(command, root)
    assert d.action == tp.CONFIRM, command


def test_tracked_literal_assignment_proves_a_writer_target(paths):
    root, temp, _ = paths
    # Double-quoted content: the pre-existing mixed-quote guard ("$" and "'"
    # in one part, without an assignment fullmatch) is deliberately NOT
    # relaxed here -- decoding erases whether $ was quoted or escaped.
    command = f'$log=\'{temp.as_posix()}/log\'; Set-Content -Path $log -Value "x"'
    assert decide(command, root).action == tp.ALLOW


NEVER_EXEMPT_WRITERS = [
    'Copy-Item -Path "{p}" -Destination "{p}.2"',
    'Move-Item -Path "{p}" -Destination "{p}.2"',
    'cp "{p}" "{p}.2"',
    'mv "{p}" "{p}.2"',
    'New-Item -Path "{p}" -ItemType File',
    'sed -i s/a/b/ "{p}"',
]


@pytest.mark.parametrize('template', NEVER_EXEMPT_WRITERS)
def test_copy_move_and_friends_never_gain_the_exemption(paths, template):
    root, temp, _ = paths
    command = template.format(p=(temp / 'log').as_posix())
    d = decide(command, root)
    assert d.action == tp.CONFIRM, command
    assert d.danger == tp.OVERWRITE, command


@pytest.mark.parametrize('template', [
    'Set-Content -Path $unknown/log -Value "x"',
    'Set-Content -Path $env:UNKNOWN/log -Value "x"',
    # A bare `Set-Content a b` ALONE rides the pre-existing T0246 worktree
    # confinement (bare names, own tree) -- that exemption is out of D4(a)'s
    # scope. The redirect pins this to the OUTPUT proof, which must refuse:
    # two bare positionals are an unrepresented binding (path array vs
    # path+content), so the output path cannot prove them.
    'Set-Content a b > "{p}"',
    'Set-Content -Path "{p}" -WeirdParam x',
    'Set-Content -Path "{p}" -Value "x" > "{q}"',
])
def test_unproved_writer_targets_still_confirm(paths, template):
    root, temp, foreign = paths
    command = template.format(p=(temp / 'log').as_posix(),
                              q=(foreign / 'out').as_posix())
    assert decide(command, root).action == tp.CONFIRM, command


def test_a_second_danger_row_defeats_the_writer_exemption(paths):
    root, temp, _ = paths
    command = f'Set-Content -Path "{temp.as_posix()}/log" -Value "x"; Remove-Item z'
    d = decide(command, root)
    assert d.action == tp.CONFIRM, command
