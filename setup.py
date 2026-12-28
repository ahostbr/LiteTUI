"""Puts the parts that live outside src/ into the wheel, as litetui/shipped/ (paths.SHIPPED).

Up to 2.0.0 the wheel held src/litetui alone. The chrome and pccontrol tools hid themselves in an installed
copy, /mark and convo_search had no script, and there were no skills. Everything else is in pyproject.toml.
"""
import shutil
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

HERE = Path(__file__).resolve().parent
#: What an installed copy needs of tools/ and skills/. The rest there is for developing LiteTUI.
#: MANIFEST.in names the same files for the source package (tests/test_shipped_parts.py).
SHIPPED = (
    "tools/chrome-bridge/bridge.py",
    "tools/chrome-bridge/relayctl.py",
    "tools/chrome-bridge/README.md",
    "tools/chrome-bridge/extension/background.js",
    "tools/chrome-bridge/extension/manifest.json",
    "tools/convo_search.py",
    "tools/pccontrol/marker_overlay.ps1",
    "tools/pccontrol/pccontrol.py",
    "tools/pccontrol/screenshot.ps1",
    "skills/find-claude-skills/SKILL.md",
    "skills/ls-bridge/SKILL.md",
    "skills/remove-sprite-bg/SKILL.md",
    ".mcp.json",
)


class WithShipped(build_py):
    def run(self):
        super().run()
        for name in SHIPPED:
            target = Path(self.build_lib) / "litetui" / "shipped" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(HERE / name, target)


if __name__ == "__main__":
    setup(cmdclass={"build_py": WithShipped})
