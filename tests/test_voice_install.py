import os
import subprocess
import sys
import pytest
from litetui import voice_install


def test_nothing_is_installed_into_the_persons_python():
    commands = voice_install.install_commands('voice-edge')
    make, fetch = commands
    assert make[1] == 'venv' and make[2] == str(voice_install.folder())
    assert fetch[1:5] == ['pip', 'install', '--python', str(voice_install.interpreter())]
    assert fetch[5:] == voice_install.locked('voice-edge')


def test_the_voice_folder_is_asked_first_and_only_by_voice(monkeypatch):
    own = voice_install.interpreter()
    own.parent.mkdir(parents=True)
    own.write_bytes(b'')
    monkeypatch.setattr(voice_install.optional_python, 'supports', lambda exe, modules: exe == str(own))
    monkeypatch.setattr(voice_install.optional_python, 'resolve', lambda *m: 'the-persons-python')
    assert voice_install.resolve('edge_tts') == str(own)
    monkeypatch.setattr(voice_install.optional_python, 'supports', lambda exe, modules: False)
    assert voice_install.resolve('edge_tts') == 'the-persons-python'


def test_remove_takes_the_voice_folder_and_nothing_else():
    own = voice_install.interpreter()
    own.parent.mkdir(parents=True)
    own.write_bytes(b'x' * 3_000_000)
    beside = voice_install.folder().parent / 'keep.txt'
    beside.write_text('mine', encoding='utf-8')
    assert 'Removed' in voice_install.remove()
    assert not voice_install.folder().exists() and beside.read_text(encoding='utf-8') == 'mine'
    assert 'no voice folder' in voice_install.remove()


def test_already_installed_does_not_run_installer(monkeypatch):
    monkeypatch.setattr(voice_install, 'edge_available', lambda: True)
    monkeypatch.setattr('subprocess.run', lambda *a, **k: pytest.fail('unnecessary install'))
    assert 'already installed' in voice_install.install_edge()


def test_failure_reports_stderr(monkeypatch):
    monkeypatch.setattr(voice_install, 'edge_available', lambda: False)
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, ['installer'], stderr='No module named pip')
    monkeypatch.setattr('subprocess.run', fail)
    assert 'No module named pip' in voice_install.install_edge()


def test_success_requires_importable_dependencies(monkeypatch):
    monkeypatch.setattr(voice_install, 'edge_available', lambda: False)
    monkeypatch.setattr('subprocess.run', lambda *a, **k: subprocess.CompletedProcess(a[0], 0, '', ''))
    assert 'not importable' in voice_install.install_edge()


@pytest.mark.parametrize('name, pin', [('voice-edge', 'edge-tts==7.3.1'), ('voice-stt', 'faster-whisper==1.2.1')])
def test_every_package_in_our_lists_is_pinned_and_checksummed(name, pin):
    args = voice_install.locked(name)
    assert '--require-hashes' in args and args[args.index('--only-binary') + 1] == ':all:'
    with open(args[-1], encoding='utf-8') as listed:
        entries = listed.read().replace('\\\n', ' ').splitlines()
    packages = [line for line in entries if line and not line.startswith('#')]
    assert any(line.startswith(pin) for line in packages)
    assert all('==' in line and '--hash=sha256:' in line for line in packages), packages


@pytest.mark.skipif(os.name != 'nt', reason="Microsoft's runtime is a Windows matter")
def test_an_install_brings_microsofts_runtime_and_loads_it_where_the_pc_has_none(monkeypatch):
    import ctypes

    monkeypatch.setattr(voice_install, 'install_commands', lambda name: [['installer']])
    monkeypatch.setattr('litetui.ttyguard.run', lambda *a, **k: subprocess.CompletedProcess(a[0], 0, '', ''))
    voice_install.install('voice-stt', timeout=5)
    folder = voice_install.folder()
    line = (folder / 'Lib' / 'site-packages' / 'litetui-vcruntime.pth').read_text(encoding='utf-8')
    assert line.startswith('import ') and line.count('\n') == 1      # site.py runs one line

    asked = []

    def load(name):
        asked.append(name)
        if not os.path.dirname(name):
            raise OSError('not on this PC')
        assert os.path.isfile(name)

    monkeypatch.setattr(ctypes, 'WinDLL', load)
    monkeypatch.setattr(sys, 'prefix', str(folder))
    exec(line, {})
    brought = folder / 'vcruntime'
    assert asked == ['msvcp140.dll', str(brought / 'msvcp140.dll'), 'msvcp140_1.dll', str(brought / 'msvcp140_1.dll')]
