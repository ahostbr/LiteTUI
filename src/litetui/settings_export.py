"""LiteTUI's settings for a GUI host: `litetui --settings-schema` and `litetui --set-settings`.

Ryan 2026-12-12, on LiteSuite's Model Hub: *"non of the backends ahve there settings , and
features usable threw it ... the entire model hub needs a refresh and sync with current litetui
state of backends and models ... no longer limiting any of its features to lamma or lmstudio"*.

LiteTUI owns every engine's settings (settings.py) and their words (settings_ui_model.py, the
same copy the sidecar shows). A host renders them from this export instead of keeping its own
copy that drifts: a new engine or setting appears in the host the day LiteTUI ships it.

Both commands print ONE JSON line on stdout and never start an engine or touch VRAM.
"""
from __future__ import annotations

import json
import sys
import typing
from dataclasses import asdict, fields

from litetui import settings as st
from litetui.settings_scope import SETTING_SPECS
from litetui.sidecar_settings import is_sensitive

#: The settings tabs that belong to engines and models, in the order a host shows them.
ENGINE_TABS = ("model", "ninfer", "strata", "xolotl", "basalt", "generation")


def _hint(name: str) -> str:
    return str(next(f.type for f in fields(st.Settings) if f.name == name))


def _kind(name: str) -> str:
    """bool | int | float | text | list | dict | choice, from the declared type and the choices."""
    if _choices(name):
        return "choice"
    t = _hint(name)
    for word, kind in (("bool", "bool"), ("list", "list"), ("dict", "dict"), ("int", "int"), ("float", "float")):
        if word in t:
            return kind
    return "text"


def _choices(name: str) -> list[list[str]] | None:
    """[label, value] rows a picker offers for this field, or None for a free field."""
    if name == "backend":
        from litetui.llm_backend import visible_backends
        return [[label, key] for key, label in visible_backends()]
    if name == "basalt_kv":
        from litetui.basalt_engine import KV_CHOICES
        return [["As LiteTUI decides", ""], *([v, v] for v in KV_CHOICES)]
    if name == "basalt_speed":
        from litetui.basalt_engine import SPEED_CHOICES
        return [["The model's own default", ""], *([v, v] for v in SPEED_CHOICES)]
    if name == "basalt_vision":
        from litetui.basalt_engine import VISION_CHOICES
        return [["As LiteTUI decides", ""], *([v, v] for v in VISION_CHOICES)]
    if name == "ninfer_kv_dtype":
        return [[v, v] for v in ("fp8", "bf16", "int8", "nvfp4", "k8v4")]
    if name == "ninfer_speed_preset":
        from litetui.ninfer_engine import SPEED_PRESETS
        return [[p.label, p.key] for p in SPEED_PRESETS.values()]
    from litetui import strata_options
    opt = next((o for o in strata_options.OPTIONS if o.field == name), None)
    if opt is not None and opt.kind in ("choice", "switch"):
        return [[label, value] for label, value in strata_options.choice_labels(opt)]
    if name in st.THINKING_FIELDS:
        return None  # a level or a number: the host offers the levels the live backend reports
    hint = next(f.type for f in fields(st.Settings) if f.name == name)
    if isinstance(hint, str):
        hint = typing.get_type_hints(st.Settings).get(name)
    if typing.get_origin(hint) is typing.Literal:
        return [[str(v), str(v)] for v in typing.get_args(hint)]
    return None


def _field(spec, saved: dict, effective: dict, defaults: dict) -> dict:
    name = spec.name
    row = {
        "key": name,
        "label": spec.label,
        "help": spec.description,
        "kind": _kind(name),
        "nullable": "None" in _hint(name),
        "choices": _choices(name),
        "default": defaults.get(name),
        "applies": SETTING_SPECS[name].apply_timing if name in SETTING_SPECS else "next_turn",
    }
    if spec.path:
        row["path"] = spec.path  # "folder" or "file": draw the dialog button beside it
    if is_sensitive(name):
        row.update(sensitive=True, set=bool(effective.get(name)), value=None, saved=None)
    else:
        row.update(value=effective.get(name), saved=saved.get(name))
    return row


def schema(tabs: typing.Iterable[str] = ENGINE_TABS) -> dict:
    """Every engine tab of LiteTUI's settings menu, with current values."""
    from litetui.settings_ui_model import SETTINGS_TABS, settings_sections_for_tab

    s = st.load()
    effective = asdict(s)
    saved = getattr(s, "_saved_values", effective)
    defaults = asdict(st.Settings())
    wanted = list(tabs)
    out = []
    for tab in SETTINGS_TABS:
        if tab.tab_id not in wanted:
            continue
        sections = []
        for sec in settings_sections_for_tab(tab.tab_id):
            rows = [_field(f, saved, effective, defaults) for f in sec.fields if f.name in effective]
            if rows:
                sections.append({"id": sec.section_id, "title": sec.title, "summary": sec.summary, "fields": rows})
        out.append({"id": tab.tab_id, "label": tab.label, "sections": sections})
    out.sort(key=lambda t: wanted.index(t["id"]))
    return {"settingsPath": str(st.settings_path()), "backend": s.backend, "tabs": out}


def _check(name: str, value: object) -> object:
    """The value to store, or ValueError naming why it is refused (never silently coerced)."""
    if name not in SETTING_SPECS:
        raise ValueError(f"unknown setting: {name}")
    t = _hint(name)
    if name in st.THINKING_FIELDS:
        return st.coerce_thinking_level(name, value) if value is not None else None
    if value is None or value == "":
        if "None" in t:
            return None
        if value == "" and "str" in t and "list" not in t:
            return ""
        raise ValueError(f"{name} cannot be blank")
    choices = _choices(name)
    if choices is not None and str(value) not in {c[1] for c in choices}:
        raise ValueError(f"{name}: {value!r} is not one of {[c[1] for c in choices]}")
    if "bool" in t:
        if type(value) is not bool:
            raise ValueError(f"{name} takes true or false")
        return value
    if "list" in t:
        if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            raise ValueError(f"{name} takes a list of text")
        return value
    if "dict" in t:
        if not isinstance(value, dict):
            raise ValueError(f"{name} takes an object")
        return value
    if "int" in t and "float" not in t:
        try:
            if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
                raise ValueError
            return int(str(value).strip())
        except ValueError:
            if "str" in t:  # an "auto"-or-number field (int | str) keeps the word
                return str(value)
            raise ValueError(f"{name} takes a whole number") from None
    if "float" in t:
        try:
            return float(str(value).strip())
        except ValueError:
            raise ValueError(f"{name} takes a number") from None
    return str(value)


def set_settings(patch: dict) -> dict:
    """Save `patch` ({key: value}) to LiteTUI's settings.json; refuse the whole patch on any bad key."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("expected a JSON object of settings")
    s = st.load()
    checked = {name: _check(name, value) for name, value in patch.items()}
    for name, value in checked.items():
        setattr(s, name, value)
    if "default_model" in checked:
        s._baseline.pop("default_model", None)  # named with a backend switch: keep it
    from litetui import strata_options
    if any(name.startswith(strata_options.PREFIX) for name in checked):
        strata_options.validate(s)
    st.save(s)
    fresh = asdict(st.load())
    return {"saved": {k: (None if is_sensitive(k) else fresh.get(k)) for k in checked},
            "applies": {k: SETTING_SPECS[k].apply_timing for k in checked}}


def main(argv: list[str]) -> None:
    """`--settings-schema [tab ...]` or `--set-settings '<json object>'`; one JSON line out."""
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "--settings-schema":
            result = schema(rest or ENGINE_TABS)
        else:
            result = set_settings(json.loads(rest[0] if rest else sys.stdin.read()))
        print(json.dumps({"ok": True, **result}, ensure_ascii=False, default=str))
    except (ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        raise SystemExit(1) from None
