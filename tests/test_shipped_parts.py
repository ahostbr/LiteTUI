"""An installed LiteTUI has the tools, skills and the LiteSuite server that a checkout has."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from litetui import mcp_client, paths, skills

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from setup import SHIPPED  # noqa: E402


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    """site-packages as pip leaves it, without a build: the package and litetui/shipped."""
    site = tmp_path_factory.mktemp("env") / "Lib" / "site-packages"
    shutil.copytree(ROOT / "src" / "litetui", site / "litetui", ignore=shutil.ignore_patterns("__pycache__"))
    for name in SHIPPED:
        target = site / "litetui" / "shipped" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    return site


def _python(site: Path, home: Path, code: str) -> str:
    env = {k: v for k, v in os.environ.items() if k != "LITETUI_DATA_ROOT"}
    env |= {"PYTHONPATH": str(site), "USERPROFILE": str(home), "HOME": str(home)}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=90)
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout.strip()


def test_every_shipped_file_exists():
    assert [n for n in SHIPPED if not (ROOT / n).is_file()] == []


def test_every_tool_script_is_found_in_an_installed_copy(installed, tmp_path):
    out = _python(installed, tmp_path, """
from litetui import chrome_tool, pccontrol_tool
from litetui.monitor import probe
from litetui.plugins import convo_search, mark_plugin
for p in (chrome_tool.SCRIPT, pccontrol_tool.SCRIPT, pccontrol_tool.SCREENSHOT, mark_plugin.MARK_SCRIPT,
          convo_search.CLI, probe._DEFAULT_BRIDGE_DIR / 'bridge.py'):
    print(p.is_file(), p)
""")
    assert [line for line in out.splitlines() if not line.startswith("True")] == []


def test_the_scripts_themselves_run_there(installed, tmp_path):
    shipped = installed / "litetui" / "shipped" / "tools"
    env = os.environ | {"PYTHONPATH": str(installed), "USERPROFILE": str(tmp_path), "HOME": str(tmp_path)}
    for script in ("chrome-bridge/bridge.py", "pccontrol/pccontrol.py", "convo_search.py"):
        done = subprocess.run([sys.executable, shipped / script, "--help"], env=env, capture_output=True, text=True, timeout=60)
        assert "usage:" in (done.stdout + done.stderr).lower(), (script, done.stderr[-800:])


def test_the_skills_are_there_and_a_checkout_does_not_get_them_twice(installed, tmp_path):
    code = "from litetui import skills, paths; print(sorted(s.name for s in skills.discover_all(paths.data_root(), [])))"
    wanted = sorted(n.split("/")[1] for n in SHIPPED if n.startswith("skills/"))
    assert _python(installed, tmp_path, code) == str(wanted)
    names = [s.name for s in skills.discover_all(paths.ROOT, [])]
    assert len(names) == len(set(names)) and not [n for n in names if "@" in n]


def test_litesuites_tools_are_offered_where_litesuite_is_and_nowhere_else(installed, tmp_path):
    code = ("from litetui import mcp_client, paths; "
            "print(sorted(mcp_client.read_server_configs(mcp_client.config_files(paths.data_root()))[0]))")
    assert _python(installed, tmp_path, code) == "[]"
    (tmp_path / ".litesuite").mkdir()
    assert _python(installed, tmp_path, code) == "['litesuite-tools']"
    own = tmp_path / ".litetui" / "mcp.json"
    own.parent.mkdir(exist_ok=True)
    own.write_text(json.dumps({"mcpServers": {"litesuite-tools": {"url": "http://mine"}}}), encoding="utf-8")
    code = code.replace("[0])", "[0]['litesuite-tools']['url'])").replace("sorted(", "str(")
    assert _python(installed, tmp_path, code) == "http://mine"


def test_a_checkout_reads_its_own_files_only():
    assert paths.SHIPPED == paths.ROOT
    assert mcp_client.config_files(paths.ROOT).count(paths.ROOT / ".mcp.json") == 1


def test_nothing_private_goes_out():
    for name in SHIPPED:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert not re.search(r"\bRyan\b|C:[\\/]+Users[\\/]|C:[\\/]+Projects", text), name


def test_the_source_package_names_the_same_files():
    """Without them a wheel cannot be built from it; with all of tools/ it carries what no customer needs."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    shipped = re.findall(r'^    "([^"]+)",$', (root / "setup.py").read_text(encoding="utf-8"), re.M)
    named = re.findall(r"^include (\S+)$", (root / "MANIFEST.in").read_text(encoding="utf-8"), re.M)
    assert len(shipped) > 10 and sorted(named) == sorted(["setup.py", *shipped])
    assert all((root / name).is_file() for name in shipped)
