"""basalt_engine — the launcher for Basalt (T1355). Every arm is pure or injected: no model is
loaded, no process is spawned, and no port, memory or GPU of this machine is asked."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from litetui import basalt_engine as eng
from litetui import ninfer_engine, strata_engine
from litetui.llm_backend import BackendError

SILENT = ("silent", None, "no answer to /health")
#: The autouse fixture below stubs the probe per test; the real one, read at load.
_REAL_PROBE = eng.probe
_REAL_RUNTIME_MISSING = eng.runtime_missing


class _Settings:
    basalt_host = ""
    basalt_root = ""
    basalt_config = ""
    basalt_max_context = None
    basalt_kv = None
    basalt_vram_reserve_mib = None
    basalt_expert_cache = None
    basalt_conversation_cache_mib = None
    basalt_spec = None
    basalt_max_running = None
    basalt_vision = None
    basalt_speed = None
    basalt_extra_settings = None


@pytest.fixture(autouse=True)
def _no_real_process_ops(monkeypatch, tmp_path):
    """No real kill, no atexit, a bounded wait, and never this machine's LiteSuite config, GPU,
    ports or CUDA install (a dev box may have a real Basalt on 8091)."""
    monkeypatch.setattr(eng, "BASALT_START_TIMEOUT_S", 0.3)
    monkeypatch.setenv("LITESUITE_LLM_DIR", str(tmp_path / "llm"))
    monkeypatch.setattr(ninfer_engine, "_kill", lambda proc: None)
    monkeypatch.setattr(strata_engine.atexit, "register", lambda *a, **k: None)
    monkeypatch.setattr(strata_engine.jobkill, "create", lambda: None)
    monkeypatch.setattr(eng, "log_path", lambda: tmp_path / "logs" / "basalt.log")
    monkeypatch.setattr(eng, "engine_process_alive", lambda: False)
    monkeypatch.setattr(strata_engine, "gpu_memory_mib", lambda: None)
    monkeypatch.setattr(eng, "probe", lambda host, timeout=2.0: SILENT)
    monkeypatch.setattr(strata_engine, "port_holder", lambda host: strata_engine.Holder())
    monkeypatch.setattr(eng, "runtime_missing", lambda root: None)


def _install(tmp_path: Path, *packs: str, folder: str = "packs") -> tuple[_Settings, list[Path]]:
    """A folder shaped like a Basalt release with its venv made, and one pack per name."""
    root = tmp_path / "basalt"
    for rel in (".venv/Scripts/python.exe", "bin/basalt.exe", "serve/server.py"):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    (root / folder).mkdir(exist_ok=True)
    paths = []
    for name in packs:
        path = root / folder / f"{name}.basalt"
        path.write_bytes(b"BASALTMF")
        paths.append(path)
    settings = _Settings()
    settings.basalt_root = str(root)
    return settings, paths


# ── which install, which model ───────────────────────────────────────────────

def test_the_install_is_the_setting_else_litesuites_else_beside_the_other_engines(tmp_path):
    settings = _Settings()
    llm = tmp_path / "llm"
    assert eng.basalt_root(settings) == llm / "basalt"
    llm.mkdir()
    (llm / "config.json").write_text('{"strataRoot": "D:/Example/Strata", "basaltRoot": " D:/Example/Basalt "}',
                                     encoding="utf-8")
    assert eng.basalt_root(settings) == Path("D:/Example/Basalt")
    settings.basalt_root = "D:/mine"
    assert eng.basalt_root(settings) == Path("D:/mine")


def test_a_model_is_a_pack_file_one_is_chosen_two_are_not_guessed(tmp_path):
    settings, (only,) = _install(tmp_path, "Qwen3.8-FN-IQ3_S")
    (only.parent / "notes.txt").write_text("not a pack", encoding="utf-8")
    (only.parent / "half.basalt.partial").write_bytes(b"x")
    assert eng.list_packs(settings) == [only] and eng.basalt_pack(settings) == only
    assert eng.read_config(only) == {"pack": str(only), "model_name": only.stem}
    assert eng.read_config(only.parent / "notes.txt") is None
    assert eng.config_context(eng.read_config(only)) is None       # the context is LiteTUI's setting
    second = only.parent.parent / "models" / "Other.basalt"        # a release's own download folder
    second.parent.mkdir()
    second.write_bytes(b"BASALTMF")
    assert eng.list_configs(settings) == sorted([only, second]) and eng.chosen_config(settings) is None
    settings.basalt_config = str(second)
    assert eng.basalt_pack(settings) == second


def test_a_second_packs_folder_is_listed_with_the_installs_own(tmp_path):
    """Ryan keeps a second pack on another drive: `/model` lists both, and neither is guessed."""
    settings, (own,) = _install(tmp_path, "Qwen3.8-FN-GSQ-IQ3_S")
    other = tmp_path / "another-drive" / "basalt"
    settings.basalt_packs_dir = str(other)                         # named but not there yet: no error
    assert eng.list_packs(settings) == [own] and eng.basalt_pack(settings) == own
    other.mkdir(parents=True)
    second = other / "Qwen3.8-FN-Uncensored-IQ3_XXS.basalt"
    second.write_bytes(b"BASALTMF")
    (other / "half.basalt.partial").write_bytes(b"x")
    assert eng.list_configs(settings) == sorted([own, second])
    assert eng.chosen_config(settings) is None                     # two packs and no choice
    settings.basalt_config = str(second)
    assert eng.basalt_pack(settings) == second
    settings.basalt_packs_dir = str(own.parent)                    # the install's own folder named twice
    assert eng.list_packs(settings) == [own]
    settings.basalt_packs_dir = "   "
    assert eng.list_packs(settings) == [own]


def test_the_host_is_the_setting_else_port_8091(tmp_path):
    settings = _Settings()
    assert eng.default_host(settings) == "http://127.0.0.1:8091"
    settings.basalt_host = "http://10.0.0.5:9000/"
    assert eng.default_host(settings) == "http://10.0.0.5:9000"


# ── the run config LiteTUI writes ────────────────────────────────────────────

def test_with_nothing_set_the_config_is_one_model_on_loopback_with_litetuis_defaults(tmp_path):
    settings, (pack,) = _install(tmp_path, "Qwen3.8-FN-IQ3_S")
    assert eng.run_config(settings, pack, 8091) == {
        "version": 2,
        "models": [{"model": str(pack), "alias": "Qwen3.8-FN-IQ3_S", "max-context": 131072, "kv": "int8",
                    "conversation-cache-mib": 8192, "max-running": 4}],
        "server": {"host": "127.0.0.1", "port": 8091, "image-remote-only": True},
    }


def test_a_short_context_keeps_basalts_own_kv_and_a_chosen_kv_always_wins(tmp_path):
    settings, (pack,) = _install(tmp_path, "m")
    settings.basalt_max_context = 8192
    assert "kv" not in eng.run_config(settings, pack, 8091)["models"][0]
    settings.basalt_kv = "fp16"
    settings.basalt_max_context = 150000
    assert eng.run_config(settings, pack, 8091)["models"][0]["kv"] == "fp16"


def test_every_load_option_lands_under_basalts_own_key(tmp_path):
    settings, (pack,) = _install(tmp_path, "m")
    settings.basalt_max_context = 150000
    settings.basalt_kv = "k8v4"
    settings.basalt_vram_reserve_mib = 2000
    settings.basalt_expert_cache = "9000"
    settings.basalt_conversation_cache_mib = 0
    settings.basalt_spec = 4
    settings.basalt_max_running = 2
    settings.basalt_vision = "dynamic"
    settings.basalt_extra_settings = '{"prefill": "auto:16384", "resident-budget-gib": 40}'
    assert eng.run_config(settings, pack, 8091)["models"][0] == {
        "model": str(pack), "alias": "m", "max-context": 150000, "kv": "k8v4", "vram-reserve-mib": 2000,
        "expert-cache": 9000, "conversation-cache-mib": 0, "spec": 4, "max-running": 2, "vision": "dynamic",
        "prefill": "auto:16384", "resident-budget-gib": 40}
    settings.basalt_expert_cache = "auto"
    assert eng.run_config(settings, pack, 8091)["models"][0]["expert-cache"] == "auto"


def test_lending_vram_turns_on_vram_elastic_with_one_slot_unless_chosen(tmp_path):
    """Ryan 2026-12-12: cap Basalt's VRAM while the UE editor and an agent run. vram-elastic drops the
    KV pool, so every slot holds its whole context: one slot unless basalt_max_running says more."""
    settings, (pack,) = _install(tmp_path, "m")
    assert "vram-elastic" not in eng.run_config(settings, pack, 8091)["models"][0]
    settings.basalt_vram_elastic = True
    entry = eng.run_config(settings, pack, 8091)["models"][0]
    assert entry["vram-elastic"] is True and entry["max-running"] == 1
    settings.basalt_max_running = 3
    assert eng.run_config(settings, pack, 8091)["models"][0]["max-running"] == 3


def test_a_packs_launch_json_sets_that_model_only_and_the_free_text_field_still_wins(tmp_path):
    """Ektome's pack runs its MTP drafter (`<pack>.launch.json`); the stock pack beside it is untouched."""
    settings, (ektome, stock) = _install(tmp_path, "Ektome-Qwen4-35B-A3B-NVFP4", "Qwen4-35B-A3B-NVFP4")
    eng.model_defaults_path(ektome).write_text('{"version": 1, "settings": {"drafter": "mtp", "kv": "fp16"}}',
                                               encoding="utf-8")
    assert eng.model_defaults_path(ektome).name == "Ektome-Qwen4-35B-A3B-NVFP4.basalt.launch.json"
    entry = eng.run_config(settings, ektome, 8091)["models"][0]
    assert entry["drafter"] == "mtp" and entry["kv"] == "fp16"            # over LiteTUI's computed int8
    assert "drafter" not in eng.run_config(settings, stock, 8091)["models"][0]
    settings.basalt_extra_settings = '{"drafter": "dflash2"}'
    assert eng.run_config(settings, ektome, 8091)["models"][0]["drafter"] == "dflash2"
    assert eng.list_packs(settings) == sorted([ektome, stock])             # the sidecar is not a model


@pytest.mark.parametrize("body,words", [
    ("{not json", "cannot read it as JSON"),
    ('["drafter"]', "the top level is not an object"),
    ('{"settings": {"drafter": "mtp"}}', "version is None"),
    ('{"version": 1, "settings": ["drafter"]}', "must be an object of Basalt settings"),
    ('{"version": 1, "settings": {"model": "other.basalt"}}', "model is set by /model"),
    ('{"version": 1, "settings": {"parallel": 4}}', "parallel is gone since Basalt 0.7.0"),
])
def test_a_launch_json_that_cannot_be_obeyed_refuses_the_start(tmp_path, body, words):
    settings, (pack,) = _install(tmp_path, "m")
    eng.model_defaults_path(pack).write_text(body, encoding="utf-8")
    with pytest.raises(BackendError, match=words) as exc:
        eng.run_config(settings, pack, 8091)
    assert "nothing was started" in str(exc.value)


def _write_pack(path, sections):
    """A file with a real `.basalt` header (Basalt's tools/model_file.py layout) and no payload."""
    import struct
    head = struct.pack("<8sIIQ40s", b"BASALTMF", 2, len(sections), 64 << 10, b"")
    head += b"".join(struct.pack("<64sQQ32s16s", name.encode(), 0, 0, b"", b"") for name in sections)
    path.write_bytes(head.ljust(64 << 10, b"\0"))


def test_blank_vision_is_on_for_a_pack_with_its_projector_and_an_explicit_off_wins(tmp_path):
    """Ryan, 2026-11-20: "turn it on in the settings by default if the mmproj is present"."""
    settings, (pack,) = _install(tmp_path, "with-eyes")
    _write_pack(pack, ["tokenizer/vocab.json", "dense", "experts", "vision/mmproj", "vision/text_vocab", "meta"])
    blind = pack.with_name("no-eyes.basalt")
    _write_pack(blind, ["tokenizer/vocab.json", "dense", "experts", "meta"])
    assert eng.pack_sections(pack)[3] == "vision/mmproj" and eng.pack_has_vision(pack)
    assert not eng.pack_has_vision(blind)

    assert eng.run_config(settings, pack, 8091)["models"][0]["vision"] == "dynamic"      # blank, projector there
    assert "vision" not in eng.run_config(settings, blind, 8091)["models"][0]           # blank, none: Basalt's off
    settings.basalt_vision = "off"
    assert eng.run_config(settings, pack, 8091)["models"][0]["vision"] == "off"         # the user's off wins
    settings.basalt_vision = "cpu"
    assert eng.run_config(settings, pack, 8091)["models"][0]["vision"] == "cpu"
    assert eng.run_config(settings, blind, 8091)["models"][0]["vision"] == "cpu"        # a choice is never rewritten


def test_a_file_that_is_not_a_readable_pack_never_turns_vision_on(tmp_path):
    settings, (pack,) = _install(tmp_path, "m")                       # 8 bytes: the magic and nothing else
    assert eng.pack_sections(pack) == [] and not eng.pack_has_vision(pack)
    assert not eng.pack_has_vision(tmp_path / "gone.basalt")
    other = pack.with_name("other.basalt")
    other.write_bytes(b"NOTBASALT" + b"vision/mmproj".ljust(4096, b"\0"))    # the name alone is not a section
    assert not eng.pack_has_vision(other)
    assert eng.effective_vision(settings, pack) is None and eng.effective_vision(settings, None) is None


def test_settings_says_what_blank_vision_means_for_the_chosen_pack(tmp_path):
    settings, (pack,) = _install(tmp_path, "Qwen3.8-FN-IQ3_S")
    assert eng.vision_blank_label(settings) == "Automatic: off (Qwen3.8-FN-IQ3_S has no image projector)"
    _write_pack(pack, ["dense", "vision/mmproj", "meta"])
    assert eng.vision_blank_label(settings) == "Automatic: dynamic (Qwen3.8-FN-IQ3_S has an image projector)"
    _write_pack(pack.with_name("second.basalt"), ["dense", "meta"])   # two packs and no choice: no pack to read
    assert eng.vision_blank_label(settings) == "Automatic: dynamic when the pack has an image projector, else off"


@pytest.mark.parametrize("field,value,words", [
    ("basalt_kv", "int4", "basalt_kv: choose one of fp16, int8, q4_0, k8v4"),
    ("basalt_vision", "gpu", "basalt_vision: choose one of off, dynamic, cpu"),
    ("basalt_speed", "warp", "basalt_speed: choose one of normal, mild, turbo"),
    ("basalt_vram_reserve_mib", 100, "refuses less than 256 MiB"),
    ("basalt_expert_cache", "lots", "write auto or a whole number"),
    ("basalt_spec", -1, "basalt_spec: must be zero or more"),
    ("basalt_max_running", 0, "basalt_max_running: write a number from 1 to 64"),
    ("basalt_max_running", 65, "basalt_max_running: write a number from 1 to 64"),
    ("basalt_extra_settings", "{not json", "basalt_extra_settings: not valid JSON"),
    ("basalt_extra_settings", '["route-tail-skip"]', "write a JSON object"),
    ("basalt_extra_settings", '{"model": "other.basalt"}', "model is set by /model, not here"),
    # Basalt 0.7.0 (#1286) stops at start on these; slots come from the KV pool, max-running caps them
    ("basalt_extra_settings", '{"slots": 4}', r"slots is gone since Basalt 0\.7\.0 .*max-running"),
    ("basalt_extra_settings", '{"batch": 8, "parallel": 2}', "batch, parallel are gone since Basalt 0.7.0"),
    ("basalt_extra_settings", '{"max-context": 300000}', "past the model's trained 262144 tokens"),
])
def test_a_load_option_basalt_would_refuse_is_refused_before_anything_starts(tmp_path, field, value, words):
    settings, (pack,) = _install(tmp_path, "m")
    _pack_with_arch(pack, "qwen4exp")
    setattr(settings, field, value)
    with pytest.raises(BackendError, match=words) as exc:
        eng.run_config(settings, pack, 8091)
    assert "nothing was started" in str(exc.value)


def test_the_lossy_settings_are_named_only_when_one_is_on():
    settings = _Settings()
    assert eng.lossy_settings(settings) == []
    settings.basalt_extra_settings = '{"prefill": "auto", "route-tail-skip": false, "route-prior": 0}'
    assert eng.lossy_settings(settings) == []
    settings.basalt_extra_settings = '{"route-tail-skip": 7, "relaxed-drafting": true}'
    assert eng.lossy_settings(settings) == ["route-tail-skip", "relaxed-drafting"]


# ── the speed switch ─────────────────────────────────────────────────────────

SPEEDS = {"version": 1, "settings": {"kv": "fp8"}, "speed": "turbo",
          "speeds": {"normal": {}, "mild": {"route-tail-skip": 12},
                     "turbo": {"route-prior": 0.03, "route-tail-skip": 12}}}


def _lossy_part(settings, pack):
    model = eng.run_config(settings, pack, 8091)["models"][0]
    return {k: model[k] for k in eng.LOSSY_KEYS if k in model}


def test_the_speed_switch_picks_one_of_the_packs_speeds_and_blank_is_the_packs_default(tmp_path):
    settings, (pack, other) = _install(tmp_path, "Hy", "Other")
    eng.model_defaults_path(pack).write_text(json.dumps(SPEEDS), encoding="utf-8")
    settings.basalt_config = str(pack)
    got = {}
    for speed in (None, *eng.SPEED_CHOICES):
        settings.basalt_speed = speed
        got[speed] = _lossy_part(settings, pack)
        assert eng.run_config(settings, pack, 8091)["models"][0]["kv"] == "fp8"
        assert _lossy_part(settings, other) == {}, "a pack without speeds is not touched"
    turbo = {"route-prior": 0.03, "route-tail-skip": 12}
    assert got == {None: turbo, "normal": {}, "mild": {"route-tail-skip": 12}, "turbo": turbo}
    assert eng.speed_blank_label(settings) == "The model's own default (Hy: turbo)"
    settings.basalt_config = str(other)
    assert "one speed only" in eng.speed_blank_label(settings)


@pytest.mark.parametrize("change, words", [
    ({"speeds": {"warp": {}}}, "among normal, mild, turbo"),
    ({"speed": "fastest"}, "must name one of its speeds"),
    ({"speeds": {"turbo": {"model": "x"}}}, "set by /model"),
])
def test_a_wrong_speeds_part_refuses_the_start(tmp_path, change, words):
    settings, (pack,) = _install(tmp_path, "Hy")
    eng.model_defaults_path(pack).write_text(json.dumps({**SPEEDS, **change}), encoding="utf-8")
    with pytest.raises(BackendError, match=words):
        eng.run_config(settings, pack, 8091)


# ── the launch plan ──────────────────────────────────────────────────────────

def test_launch_plan_runs_the_server_itself_on_a_config_written_beside_the_log(tmp_path):
    settings, (pack,) = _install(tmp_path, "Qwen3.8-FN-IQ3_S")
    before = sorted(p.name for p in pack.parent.parent.rglob("*") if p.is_file())
    argv, cwd, cfg, host = eng.launch_plan(settings)
    root = Path(settings.basalt_root)
    ran = eng.log_path().with_name("Qwen3.8-FN-IQ3_S.litetui.json")
    assert argv == [str(root / ".venv" / "Scripts" / "python.exe"), "-m", "serve.server",
                    "--engine-bin", str(root / "bin" / "basalt.exe"), "--config", str(ran)]
    assert cwd == root and host == "http://127.0.0.1:8091" and cfg["model_name"] == "Qwen3.8-FN-IQ3_S"
    assert json.loads(ran.read_text(encoding="utf-8")) == eng.run_config(settings, pack, 8091)
    assert sorted(p.name for p in root.rglob("*") if p.is_file()) == before, "nothing is written into the install"


def test_what_is_missing_is_said_in_words(tmp_path, monkeypatch):
    settings = _Settings()
    settings.basalt_root = str(tmp_path / "nowhere")
    with pytest.raises(BackendError, match="own Basalt build at .* is incomplete"):
        eng.launch_plan(settings)
    settings, (first, _second) = _install(tmp_path, "a", "b")
    with pytest.raises(BackendError, match="/model to pick one"):
        eng.launch_plan(settings)
    settings.basalt_config = str(first.with_name("gone.basalt"))
    with pytest.raises(BackendError, match="no Basalt model chosen"):
        eng.launch_plan(settings)
    settings.basalt_config = str(first)
    settings.basalt_host = "http://127.0.0.1"
    with pytest.raises(BackendError, match="names no port"):
        eng.launch_plan(settings)
    settings.basalt_host = ""
    monkeypatch.setattr(eng, "runtime_missing", lambda root: "the CUDA 13 runtime (cudart64_13.dll) is missing; nothing was started.")
    with pytest.raises(BackendError, match="CUDA 13 runtime"):
        eng.launch_plan(settings)


def test_the_cuda_runtime_counts_beside_the_exe_or_in_a_path_folder(tmp_path, monkeypatch):
    """Basalt 0.7.0's archive ships no CUDA DLLs; the toolkit's bin\\x64 on PATH is enough. shutil.which never
    matches a .dll (PATHEXT), which refused every 0.7.0 start (2026-12-05). cuBLAS is what every release
    needs; the CUDA runtime only for a build whose executable names it."""
    monkeypatch.setattr(eng.os, "name", "nt")
    root = tmp_path / "basalt"
    (root / "bin").mkdir(parents=True)
    cuda = tmp_path / "cuda" / "bin" / "x64"
    cuda.mkdir(parents=True)
    monkeypatch.setenv("PATH", str(tmp_path / "elsewhere"))
    assert "cublas64_13.dll" in _REAL_RUNTIME_MISSING(root)
    for name in eng.CUBLAS_DLLS:
        (cuda / name).write_bytes(b"")
    monkeypatch.setenv("PATH", f"{tmp_path / 'elsewhere'}{eng.os.pathsep}{cuda}{eng.os.pathsep}")
    assert _REAL_RUNTIME_MISSING(root) is None                                  # on PATH
    monkeypatch.setenv("PATH", "")
    for name in eng.CUBLAS_DLLS:
        (root / "bin" / name).write_bytes(b"")
    assert _REAL_RUNTIME_MISSING(root) is None                                  # beside the exe
    (root / "bin" / "basalt.exe").write_bytes(b"MZ\0cudart64_13.dll\0")
    assert "cudart64_13.dll" in _REAL_RUNTIME_MISSING(root)


def test_a_venv_older_than_the_servers_own_minimum_is_refused_before_a_start(tmp_path):
    """Basalt 0.7.0's serve/server.py stops at once under Python 3.11 (#1259); the minimum is the server's own
    guard, so an install without one (0.6.x) is never refused."""
    settings, _packs = _install(tmp_path, "m")
    root = Path(settings.basalt_root)
    cfg = root / ".venv" / "pyvenv.cfg"
    assert eng.python_too_old(root) is None                                   # no pyvenv.cfg, no guard
    cfg.write_text("home = C:\\Python311\nversion = 3.11.9\n", encoding="utf-8")
    assert eng.python_too_old(root) is None                                   # 0.6.x: no guard in server.py
    (root / "serve" / "server.py").write_text(
        'import sys\nif sys.version_info < (3, 12):\n    print("[server] error: Python 3.12 or newer is required")\n',
        encoding="utf-8")
    with pytest.raises(BackendError, match=r"needs Python 3\.12 or newer and its \.venv is 3\.11.*nothing was started"):
        eng.launch_plan(settings)
    cfg.write_text("home = C:\\Python312\nversion = 3.12.9\n", encoding="utf-8")
    assert eng.python_too_old(root) is None
    cfg.write_text("home = /usr\nversion_info = 3.13.1.final.0\n", encoding="utf-8")   # uv writes version_info
    assert eng.python_too_old(root) is None
    eng.launch_plan(settings)


# ── start ────────────────────────────────────────────────────────────────────

class _Proc:
    pid = 4343

    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


def _never(*a, **k):
    pytest.fail("spawned")


def test_start_refuses_before_spawning_when_a_basalt_server_already_answers(tmp_path, monkeypatch):
    settings, _ = _install(tmp_path, "m")
    noticed = []
    with pytest.raises(BackendError, match="a Basalt server is already answering at http://127.0.0.1:8091 — attach"):
        eng.start(settings, healthy=lambda host: True, spawn=_never, notice=lambda: noticed.append(1))
    assert noticed == [] and "REFUSED" in eng.log_path().read_text(encoding="utf-8")
    # Up, but its model is unloaded or still loading: a second server could not bind the port.
    monkeypatch.setattr(eng, "probe", lambda host, timeout=2.0: ("basalt", {"service": "basalt", "loaded": False}, ""))
    with pytest.raises(BackendError, match="already answering at .* without its model loaded"):
        eng.start(settings, healthy=lambda host: False, spawn=_never)
    # Up and its weights are loading RIGHT NOW (the server says `loading`): the refusal must not
    # tell him to load a model that is already loading (Ryan 2026-12-14).
    monkeypatch.setattr(eng, "probe", lambda host, timeout=2.0:
                        ("basalt", {"service": "basalt", "loaded": False, "loading": True}, ""))
    with pytest.raises(BackendError, match="already answering at .* still loading its model"):
        eng.start(settings, healthy=lambda host: False, spawn=_never)


def test_a_foreign_server_on_the_port_is_refused_naming_the_process(tmp_path, monkeypatch):
    settings, _ = _install(tmp_path, "m")
    monkeypatch.setattr(eng, "probe", lambda host, timeout=2.0: ("foreign", {"service": "strata"}, "/health says service='strata'"))
    monkeypatch.setattr(strata_engine, "port_holder", lambda host: strata_engine.Holder(True, 20044, "python.exe"))
    with pytest.raises(BackendError) as exc:
        eng.start(settings, healthy=lambda host: False, spawn=_never)
    assert str(exc.value) == (
        "port 8091 is held by python.exe (pid 20044), which is not a Basalt server (/health says service='strata') "
        "— stop it or change basalt_host in /settings; nothing was started.")
    monkeypatch.setattr(eng, "probe", lambda host, timeout=2.0: SILENT)
    monkeypatch.setattr(strata_engine, "port_holder", lambda host: strata_engine.Holder(True, 777, "nginx.exe"))
    with pytest.raises(BackendError, match=r"held by nginx\.exe \(pid 777\), which does not answer HTTP like a Basalt server"):
        eng.start(settings, healthy=lambda host: False, spawn=_never)


def test_a_basalt_still_loading_and_a_held_card_are_refused_in_their_own_words(tmp_path, monkeypatch):
    settings, _ = _install(tmp_path, "m")
    monkeypatch.setattr(eng, "engine_process_alive", lambda: True)
    with pytest.raises(BackendError, match="a Basalt process is already running .*still loading"):
        eng.start(settings, healthy=lambda host: False, spawn=_never)
    monkeypatch.setattr(eng, "engine_process_alive", lambda: False)
    monkeypatch.setattr(strata_engine, "gpu_memory_mib", lambda: (9000, 32607))
    with pytest.raises(BackendError, match="something else holds the card"):
        eng.start(settings, healthy=lambda host: False, spawn=_never)


def test_the_servers_own_ready_line_is_not_ready_the_weights_line_is(tmp_path):
    """Basalt prints `ready` at once and loads behind it; a turn sent then would wait out the load."""
    settings, _ = _install(tmp_path, "m")

    def early(cmd, **kw):
        kw["stdout"].write("[server] ready    http://127.0.0.1:8091/v1  openai+anthropic\n"
                           "[server] loading weights into cuda0      [=====>   ]  9.0/26.4 GiB\n")
        kw["stdout"].flush()
        return _Proc()

    with pytest.raises(BackendError, match="Basalt did not become ready"):
        eng.start(settings, healthy=lambda host: False, spawn=early)

    noticed, seen = [], {}

    def loaded(cmd, **kw):
        seen.update(cmd=cmd, cwd=kw["cwd"])
        kw["stdout"].write("[server] ready    http://127.0.0.1:8091/v1  openai+anthropic\n"
                           "[server] weights  loaded, ctx=131072 images=off\n")
        kw["stdout"].flush()
        return _Proc()

    owned = eng.start(settings, healthy=lambda host: False, spawn=loaded, notice=lambda: noticed.append(1))
    assert owned.host == "http://127.0.0.1:8091" and owned.model_id == "m" and noticed == [1]
    assert seen["cwd"] == settings.basalt_root and seen["cmd"][1:3] == ["-m", "serve.server"]


def test_an_engine_that_dies_first_says_its_own_last_words(tmp_path):
    settings, _ = _install(tmp_path, "m")

    def dies(cmd, **kw):
        kw["stdout"].write("basalt: this build needs a Blackwell GPU (compute capability 12.0); found 8.9\n")
        kw["stdout"].flush()
        return _Proc(code=1)

    with pytest.raises(BackendError, match="Basalt exited before it was ready — .*needs a Blackwell GPU"):
        eng.start(settings, healthy=lambda host: False, spawn=dies)


def test_only_a_server_that_names_itself_basalt_is_one(monkeypatch):
    monkeypatch.setattr(eng, "probe", _REAL_PROBE)      # the real probe, against fake /health answers
    answers = {}
    monkeypatch.setattr(strata_engine, "_get", lambda url, timeout: answers["health"])
    answers["health"] = (None, None)
    assert eng.probe("http://127.0.0.1:1")[0] == "silent"
    answers["health"] = (200, {"status": "ok", "loaded": False, "loading": True, "service": "basalt"})
    assert eng.probe("http://127.0.0.1:1")[0] == "basalt"
    answers["health"] = (200, {"status": "ok", "loaded": True, "service": "strata"})
    assert eng.probe("http://127.0.0.1:1")[::2] == ("foreign", "/health says service='strata'")
    answers["health"] = (200, {"status": "ok"})
    assert eng.probe("http://127.0.0.1:1")[::2] == ("foreign", "/health: 200, with no service name")


# ── per-model limits: Inkling 2 Mini's engine takes fp16 or fp8 only and trains to 1M tokens ──────────

def _pack_with_arch(path, arch):
    """A `.basalt` file whose `meta` section names `arch` (Basalt's tools/model_file.py layout)."""
    import struct
    body = json.dumps({"format": "basalt", "version": 2, "arch": arch, "tensors": {}}).encode()
    head = struct.pack("<8sIIQ40s", b"BASALTMF", 2, 1, (64 << 10) + len(body), b"")
    head += struct.pack("<64sQQ32s16s", b"meta", 64 << 10, len(body), b"", b"")
    path.write_bytes(head.ljust(64 << 10, b"\0") + body)


def test_pack_arch_is_the_meta_sections_arch_and_none_for_anything_else(tmp_path):
    _, (stub, other) = _install(tmp_path, "stub", "other")
    _pack_with_arch(other, "inkling2")
    assert eng.pack_arch(other) == "inkling2"
    assert eng.pack_arch(stub) is None                                  # 8 bytes: the magic and nothing else
    assert eng.pack_arch(tmp_path / "gone.basalt") is None
    _write_pack(stub, ["dense", "meta"])                                # a meta entry of size 0
    assert eng.pack_arch(stub) is None
    _pack_with_arch(stub, "qwen4exp")
    assert eng.pack_arch(stub) == "qwen4exp"


def test_an_inkling_pack_defaults_to_int8_kv_and_may_run_past_262k(tmp_path):
    settings, (pack,) = _install(tmp_path, "Inkling-2-Mini-NVFP4-MX8")
    _pack_with_arch(pack, "inkling2")
    settings.basalt_max_context = 150000
    assert eng.run_config(settings, pack, 8091)["models"][0]["kv"] == "int8"      # blank setting: Inkling's int8 default
    settings.basalt_max_context = 4096
    assert eng.run_config(settings, pack, 8091)["models"][0]["kv"] == "int8"      # at any context, not only past 8,192
    settings.basalt_max_context = 420000
    assert eng.run_config(settings, pack, 8091)["models"][0]["max-context"] == 420000
    settings.basalt_max_context = 1048577
    assert eng.run_config(settings, pack, 8091)["models"][0]["max-context"] == 1048576
    settings.basalt_max_context = 150000
    settings.basalt_kv = "fp16"
    assert eng.run_config(settings, pack, 8091)["models"][0]["kv"] == "fp16"
    settings.basalt_kv = "int8"                                                    # Basalt 0.5.7+ (#552)
    assert eng.run_config(settings, pack, 8091)["models"][0]["kv"] == "int8"
    settings.basalt_kv = "q4_0"
    with pytest.raises(BackendError, match="basalt_kv q4_0 is not an option for inkling2.*fp16 or fp8 or int8"):
        eng.run_config(settings, pack, 8091)


def test_another_architecture_keeps_litetuis_int8_default_and_its_262k_ceiling(tmp_path):
    settings, (pack,) = _install(tmp_path, "Qwen3.8-FN-IQ3_S")
    _pack_with_arch(pack, "qwen4exp")
    settings.basalt_max_context = 150000
    assert eng.run_config(settings, pack, 8091)["models"][0]["kv"] == "int8"
    settings.basalt_max_context = 262145
    assert eng.run_config(settings, pack, 8091)["models"][0]["max-context"] == 262144


def _gguf_pack(path, arch, context=None, extra=None):
    """A `.basalt` file converted from GGUFs: no `arch` key, only the source's `gguf_kv`."""
    import struct
    kv = {"general.architecture": arch}
    if context is not None:
        kv[f"{arch}.context_length"] = context
    kv.update(extra or {})
    body = json.dumps({"format": "basalt", "version": 2, "gguf_kv": kv, "tensors": {}}).encode()
    head = struct.pack("<8sIIQ40s", b"BASALTMF", 2, 1, (64 << 10) + len(body), b"")
    head += struct.pack("<64sQQ32s16s", b"meta", 64 << 10, len(body), b"", b"")
    path.write_bytes(head.ljust(64 << 10, b"\0") + body)


def test_a_vision_tower_inside_the_pack_turns_blank_vision_on(tmp_path):
    """Mistral 5 (NemoChonk) keeps its 30-block tower in the pack, with no `vision/mmproj` section:
    every start ran images=off until Ryan asked (2026-12-18) "fix the check ... set that to Vision Dynamic"."""
    settings, (pack, text) = _install(tmp_path, "NemoChonk-Nano", "text-only")
    _gguf_pack(pack, "mistral5", extra={"mistral5.vision.block_count": 30})
    _gguf_pack(text, "mistral5")
    assert eng.pack_has_vision(pack) and not eng.pack_has_vision(text)
    assert eng.run_config(settings, pack, 8091)["models"][0]["vision"] == "dynamic"
    assert "vision" not in eng.run_config(settings, text, 8091)["models"][0]
    assert eng.pack_arch(pack) == "mistral5" and eng.pack_trained_context(pack) is None


def test_a_gguf_converted_pack_takes_its_arch_and_trained_context_from_the_source_keys(tmp_path):
    # Qwen4-35B-A3B (llama.cpp GGUF -> convert.py --gguf): arch qwen4exp like Flash-Next, but trained to 1M tokens
    settings, (pack, fn) = _install(tmp_path, "Qwen4-35B-A3B-UD-Q4_K_M", "Qwen3.8-FN-GGUF")
    _gguf_pack(pack, "qwen4exp", 1048576)
    assert eng.pack_arch(pack) == "qwen4exp"
    assert eng.pack_trained_context(pack) == 1048576
    settings.basalt_max_context = 500000
    run = eng.run_config(settings, pack, 8091)["models"][0]
    assert run["max-context"] == 500000 and run["kv"] == "int8"
    settings.basalt_max_context = 1048577
    assert eng.run_config(settings, pack, 8091)["models"][0]["max-context"] == 1048576
    # a GGUF pack whose source names no context keeps the table's ceiling
    _gguf_pack(fn, "qwen4exp")
    assert eng.pack_arch(fn) == "qwen4exp" and eng.pack_trained_context(fn) is None
    settings.basalt_max_context = 262145
    assert eng.run_config(settings, fn, 8091)["models"][0]["max-context"] == 262144


def test_the_context_setting_is_a_wish_and_the_models_own_maximum_is_the_limit(tmp_path):
    settings, (pack,) = _install(tmp_path, "m")
    _gguf_pack(pack, "qwen4exp", 262144)
    settings.basalt_config = str(pack)

    def sent():
        return eng.run_config(settings, pack, 8091)["models"][0]["max-context"]

    settings.basalt_max_context = 100000
    assert sent() == 100000 and eng.context_note(settings) is None
    settings.basalt_max_context = 500000
    assert sent() == 262144
    assert eng.context_note(settings) == (
        "Context: 262,144 tokens, the most this model takes (500,000 was asked for).")
    sidecar = eng.model_defaults_path(pack)
    sidecar.write_text('{"version": 1, "settings": {"max-context": 200000}}', encoding="utf-8")
    assert sent() == 200000 and eng.context_note(settings) is None        # the pack's file still wins
    sidecar.write_text('{"version": 1, "settings": {"max-context": 400000}}', encoding="utf-8")
    assert sent() == 262144 and "400,000 was asked for" in eng.context_note(settings)
    settings.basalt_extra_settings = '{"max-context": 150000}'
    assert sent() == 150000 and eng.context_note(settings) is None        # the free-text field, over both
    settings.basalt_extra_settings = '{"max-context": 300000}'
    with pytest.raises(BackendError, match="basalt_extra_settings: max-context 300000 is past"):
        sent()


def test_a_context_picked_for_the_model_beats_the_packs_file(tmp_path):
    """Ryan 2026-12-29: 500,000 picked in /model, 150,000 in the pack's file, and the engine got 150,000."""
    from litetui import context_choice
    from litetui.settings import Settings
    pack = tmp_path / "big.basalt"
    _pack_with_arch(pack, "deepseek41")
    eng.model_defaults_path(pack).write_text(
        '{"version": 1, "settings": {"max-context": 150000, "spec": 3}}', encoding="utf-8")
    settings = Settings(basalt_config=str(pack), basalt_max_context=32000)
    assert eng.run_config(settings, pack, 8091)["models"][0]["max-context"] == 150000     # nothing picked: the file
    settings = context_choice.settings_after(settings, "basalt", eng.model_name(pack), 500000)
    sent = eng.run_config(settings, pack, 8091)["models"][0]
    assert sent["max-context"] == 500000 and sent["spec"] == 3


@pytest.mark.parametrize("kind", ["linear", "yarn"])
def test_rope_scaling_goes_past_the_trained_context_on_purpose(tmp_path, kind):
    settings, (pack,) = _install(tmp_path, "m")
    _gguf_pack(pack, "qwen4exp", 262144)
    settings.basalt_config = str(pack)

    def sent():
        return eng.run_config(settings, pack, 8091)["models"][0]["max-context"]

    settings.basalt_extra_settings = '{"max-context": 400000}'
    with pytest.raises(BackendError, match="add rope-scaling to the free-text field to go past it"):
        sent()
    settings.basalt_extra_settings = json.dumps({"max-context": 400000, "rope-scaling": kind})
    assert sent() == 400000 and eng.context_note(settings) is None
    settings.basalt_extra_settings = json.dumps({"rope-scaling": kind})
    settings.basalt_max_context = 500000
    assert sent() == 500000 and eng.context_note(settings) is None
    settings.basalt_extra_settings = settings.basalt_max_context = None
    eng.model_defaults_path(pack).write_text(
        json.dumps({"version": 1, "settings": {"max-context": 400000, "rope-scaling": kind}}), encoding="utf-8")
    assert sent() == 400000 and eng.context_note(settings) is None


def test_the_start_notice_and_the_model_pick_say_the_number_that_is_sent(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from litetui.basalt_backend import BasaltBackend
    from litetui.plugins import model_switch
    from litetui.settings import Settings

    mine, (pack,) = _install(tmp_path, "m")
    _gguf_pack(pack, "qwen4exp", 262144)
    settings = Settings(backend="basalt", basalt_root=mine.basalt_root, basalt_config=str(pack),
                        basalt_max_context=500000)
    sent = eng.run_config(settings, pack, 8091)["models"][0]["max-context"]
    assert f"Context: {sent:,} tokens" in BasaltBackend(settings).start_notice

    said = []
    app = SimpleNamespace(backend=BasaltBackend(settings), settings=settings, system_message=said.append)
    monkeypatch.setattr(model_switch, "_record_engine_pick", lambda *a: None)
    monkeypatch.setattr(model_switch, "_typed_row", lambda app, rows, typed, label: str(pack))
    monkeypatch.setattr(model_switch.context_choice, "ask", lambda app, b, m, then: then(500000))
    model_switch._pick_server_config(app)
    assert f"Context: {sent:,} tokens" in said[-1] and "at 500,000 tokens" not in said[-1]


@pytest.mark.parametrize("arch,stated,asked,sent", [
    ("somethingnew", None, 500000, 500000),
    ("somethingnew", None, 4000000, 4000000),
    ("hy4flash", None, 500000, 500000),
    ("hy4flash", None, 2000000, 1048576),
    ("somethingnew", 262144, 500000, 262144),
])
def test_only_a_known_limit_lowers_the_context(tmp_path, arch, stated, asked, sent):
    settings, (pack,) = _install(tmp_path, "m")
    _gguf_pack(pack, arch, stated)
    settings.basalt_config = str(pack)
    settings.basalt_max_context = asked
    assert eng.run_config(settings, pack, 8091)["models"][0]["max-context"] == sent
    assert (eng.context_note(settings) is None) == (sent == asked)
    settings.basalt_max_context = None
    settings.basalt_extra_settings = json.dumps({"max-context": asked})
    if sent == asked:
        assert eng.run_config(settings, pack, 8091)["models"][0]["max-context"] == asked
    else:
        with pytest.raises(BackendError, match=f"past the model's trained {sent}"):
            eng.run_config(settings, pack, 8091)


def test_has_inkling_pack_looks_at_every_listed_pack(tmp_path):
    settings, (a, b) = _install(tmp_path, "a", "b")
    _pack_with_arch(a, "qwen4exp")
    assert not eng.has_inkling_pack(settings)
    _pack_with_arch(b, "inkling2")
    assert eng.has_inkling_pack(settings)



def test_the_memory_note_is_said_once_while_loading_with_the_engines_numbers(tmp_path):
    """The line as Basalt printed it; nothing is said when it is missing."""
    line = ("[server] warning: model 63.8 GiB, free VRAM + RAM 57.5 GiB: the rest is read from the SSD "
            "while generating (slow)\n")
    assert eng.memory_note("weights  loaded\n") is None
    log = tmp_path / "basalt.log"
    log.write_text(line, encoding="utf-8")
    said = []
    state = iter([None, None])
    proc = type("Proc", (), {"poll": lambda self: next(state, 0)})()
    outcome, _ = ninfer_engine.wait_for_ready(log, 0, proc, "http://127.0.0.1:9", healthy=lambda host: False,
                                              ready_marker="weights  loaded", stall_s=30, interval=0.01,
                                              progress=said.append, early=eng.memory_note)
    assert outcome == "exited"
    assert said == ["This model wants 63.8 GiB of memory, 57.5 GiB are free. It runs, but slower, "
                    "because the rest is read from the SSD."]
