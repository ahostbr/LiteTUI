"""Conversation lifecycle commands: new, system prompt, compact, list, resume.

Handler bodies moved verbatim from the chain (self -> app). These are the
command surfaces; the transcript format has one owner and it is not here.

READING AND LABELLING GO THROUGH THE PUBLIC REPOSITORY — `ConversationRepository`
for `read`/`label`/`fmt_size`/`list_all`, and `app.store` for writes and the
persist-error flag. The app still carries private aliases for those (T070 S2
removed this plugin as their last product caller), so do not reach back through
`app._*` for anything the repository already exposes.

Still app-owned and reached privately, pending the `ctx.conversation` facade:
new/resume/compact/edit/materialise and the picked-conversation callback.

⚠️ This paragraph used to list `_list_convos` among the private calls. It was
accurate when written and went stale at S2, and a `git grep app._` then counted
the PROSE as a live caller and reported this plugin as blocking that alias's
deletion. A private name written in a docstring is indistinguishable from a call
site to any text gate — which is why coupling here is counted by AST, and why
this paragraph is now kept true rather than merely informative.
"""
import time

from litetui import paths
from litetui.conversation import ConversationRepository
from litetui.picker import pick
from litetui.plugins import PluginManifest


def _convo_meta_bits(path, msgs) -> tuple[str, int, str]:
    """Timestamp, turn count, and memory badge — the three bits /convos and
    /resume both compute per row, from the same path+messages pair."""
    stamp = time.strftime("%m-%d %H:%M", time.localtime(path.stat().st_mtime))
    turns = sum(1 for m in msgs if m.get("role") in ("user", "assistant"))
    mem_dir = path.parent / paths.MEMORIES_DIR
    n_mem = len(list(mem_dir.glob("*.md"))) if mem_dir.exists() else 0
    badge = f" ✎{n_mem}" if n_mem else "   "
    return stamp, turns, badge


def _cmd_agent_new(app, _name: str, arg: str) -> None:
    """/agent-new NAME. Any failure is said in the chat: an exception that escaped a command
    handler ended the whole app, which the user saw as a silent drop back to the shell."""
    try:
        _create_agent_and_relaunch(app, arg)
    except Exception as exc:  # noqa: BLE001 - this is the boundary between a typed command and the process
        app._relaunch_argv = None
        app.system_message(f"/agent-new failed, nothing was changed: {type(exc).__name__}: {exc}")


def _create_agent_and_relaunch(app, arg: str) -> None:
    """Create the agent home NAME and continue this window as that agent.

    Same path as `litetui --create-agent NAME`: the new home takes this seat's backend, model and thinking
    level. The window is relaunched (the cli does it once this app has released its own home), because an
    agent is one process's owned home and cannot be swapped under a running seat. The module is `litetui.cli`:
    the package has no `__main__`, so `-m litetui` exits at once with "No module named litetui.__main__".
    """
    import sys
    import uuid

    from litetui.agent_store import AgentStore, StoreError, name_key, valid_name
    from litetui.paths import data_root

    wanted = arg.strip()
    if not wanted:
        app.system_message("Usage: /agent-new NAME  (creates the agent home NAME and switches this window to it)")
        return
    try:
        wanted = valid_name(wanted)
    except StoreError:
        app.system_message(f"{wanted!r} cannot be an agent name: it must be one valid folder name "
                           "(no slashes, colon, * ? < > | or quotes; no leading or trailing space or dot).")
        return
    if getattr(app, "_chat_running", lambda: False)():
        app.system_message("Finish or stop the current turn before switching agents.")
        return
    session = getattr(app, "_agent_session", None)
    if session is None or getattr(app, "_rpc", False) or getattr(app, "_spawned_marker", False):
        app.system_message("This terminal is an agent-spawned or headless seat, so it keeps its agent. To make a new "
                           "agent, open a new LiteTUI terminal yourself (the + on a terminal pane) and run "
                           "/agent-new NAME there.")
        return
    authority = session.authority
    model = authority.model
    if model is None:
        # On an engine backend /model records which model the next /engine start serves; nothing is
        # served yet, so the authority has none. That choice IS the seat's model (T1355, Ryan: /model
        # then /agent new answered "Choose a model first").
        chosen = getattr(getattr(app, "backend", None), "chosen_model", None)
        model = chosen(getattr(app, "settings", None)) if callable(chosen) else None
    if model is None:
        app.system_message("Choose a model first (/model, or /engine start on an engine backend): "
                           "a new agent is created with this seat's backend, model and thinking level.")
        return
    try:
        existing = AgentStore(data_root()).list_agents()
    except (StoreError, OSError) as exc:
        app.system_message(f"Cannot read the agent catalog: {exc}")
        return
    if any(name_key(agent.name) == name_key(wanted) for agent in existing):
        app.system_message(f"An agent named {wanted} already exists. Open it with: litetui --agent {wanted}")
        return
    app._relaunch_argv = [
        sys.executable, "-m", "litetui.cli", "--create-agent", wanted, "--agent-id", str(uuid.uuid4()),
        "--backend", authority.backend, "--model", model,
        "--thinking-level", authority.thinking_level,
    ]
    app._relaunch_env = _relaunch_env(app)
    app.system_message(f"Creating agent {wanted} ({authority.backend} / {model}) and switching this window to it ...")
    app.exit()


def _relaunch_env(app):
    """Environment for the relaunched agent window, or None to inherit this process's.

    This app exports LITETUI_AGENT_SHELL=1 into its own environment (app.py, every seat), so an inherited
    child reads itself as agent-launched and every CONFIRM is refused (T1049). A hand-launched seat's child is
    a hand launch too: drop the marker. An agent-launched seat keeps it, and so does a spawned one.
    """
    if getattr(app, "_agent_launched", True) or getattr(app, "_spawned_seat", True):
        return None
    from litetui import harness
    from litetui.agent_supervisor import child_process_env

    env = child_process_env()
    env.pop(harness.AGENT_SHELL_MARKER, None)
    return env


def _switch_window_to(app, agent_name: str, conversation_id: str | None) -> None:
    """Continue this terminal as another owned agent, and its conversation when one was picked.

    Same relaunch as /agent-new: cli.py runs `litetui.cli --agent NAME [--convo ID]` in this console after
    this app releases its leases. No spawn, no split pane, no second window.
    """
    import sys

    if getattr(app, "_chat_running", lambda: False)():
        app.system_message("Finish or stop the current turn before switching agents.")
        return
    if getattr(app, "_rpc", False) or getattr(app, "_spawned_marker", False):
        app.system_message("This terminal is an agent-spawned or headless seat, so it keeps its agent. To switch "
                           "agents, open a new LiteTUI terminal yourself (the + on a terminal pane) and do it there.")
        return
    argv = [sys.executable, "-m", "litetui.cli", "--agent", agent_name]
    if conversation_id is not None:
        argv.extend(["--convo", conversation_id])
    app._relaunch_argv = argv
    app._relaunch_env = _relaunch_env(app)
    app.system_message(f"Switching this window to {agent_name} ...")
    app.exit()


def _cmd_new(app, name: str, arg: str) -> None:
    if arg.strip():
        # Ryan, 2026-12-04 (audit page, new_agent = "agent_only"): only /agent-new makes agents. A word after
        # /new used to make one; now it does nothing and says which command does.
        app.system_message(f"/new takes no name. /agent-new {arg.strip()} makes that agent; "
                           "/new alone starts a new conversation.")
        return
    app.conversation.clear()
    app._new_convo()  # a fresh file — never reuse the old one
    app._load_system_prompt()
    app.query_one("#chat-log").remove_children()
    app.system_message(
        f"New conversation — {app.convo_id}\n"
        f"  store: {app.convo_dir}\n"
        + (f"  SOUL.md · NOW.md · DOMAIN.md in {app._owner_memory_dir}"
           if getattr(app, '_owner_memory_dir', None) is not None
           else f"  memory.md · soul.md · handoff.md · {paths.MEMORIES_DIR}/")
    )


def _cmd_system(app, name: str, arg: str) -> None:
    if arg:
        if hasattr(app, "_seat_prompt_role"):
            from litetui.seat_prompts import set_system_body
            set_system_body(app, arg)
            message = app._host_prompt_message()
            if app.conversation and app.conversation[0]["role"] == "system":
                app.conversation[0] = message
                app._edit(0, "system body changed; actual role retained")
            else:
                app.conversation.insert(0, message)
                app._snapshot("system body inserted; actual role retained")
            app.system_message("System body updated for this agent home; actual role/method retained")
            return
        app._store_injected = False  # the replacement contains no host store snapshot
        if app.conversation and app.conversation[0]["role"] == "system":
            app.conversation[0] = {"role": "system", "content": arg}
            app._edit(0, "system prompt changed")
        else:
            app.conversation.insert(
                0, {"role": "system", "content": arg}
            )
            # An insertion shifts the old first message; an edit would lose it on replay.
            app._snapshot("system prompt inserted")
        preview = arg[:80] + ("..." if len(arg) > 80 else "")
        app.system_message(f"System prompt set: {preview}")
    else:
        app.system_message("Usage: /system <prompt>")


def _cmd_compact(app, name: str, arg: str) -> None:
    app._compact(arg)


def _open_convos_picker(app, agent_id=None) -> None:
    """Pick an authoritative agent first, then one of its conversations."""
    from litetui.agent_store import AgentStore, StoreError
    from litetui.storage_catalog import conversations
    session = getattr(app, '_agent_session', None)
    root = session.store.data_root if session is not None else paths.data_root()
    store = AgentStore(root)
    try:
        if agent_id is None:
            agents = store.list_agents()
            if not agents:
                app.system_message('No ready owned agents. Legacy conversations are read-only archives; use catalog/export.')
                return
            title = 'Choose an agent'
            if app.store.persist_error:
                title += '  [!] SAVING IS BROKEN'
            pick(app, title, [(a.agent_id, a.name) for a in agents],
                 lambda selected: _open_convos_picker(app, selected) if selected else None,
                 current=session.authority.agent_id if session is not None else None)
            return
        agent = store.find_agent(agent_id=agent_id)
        locations = conversations(root, agent_id=agent.agent_id)
        rows = [(row.transcript, *ConversationRepository.read(row.transcript)) for row in locations]
        rows.sort(key=lambda row: row[0].stat().st_mtime, reverse=True)
    except (StoreError, OSError) as exc:
        app.system_message(f'Agent catalog blocked: {exc}')
        return
    if session is None or session.authority.agent_id != agent.agent_id:
        # Another agent's conversation: this terminal switches to it, through the same relaunch /agent-new uses.
        items = [(row[0].parent.name, ConversationRepository.label(row[1], row[2])) for row in rows]
        if not items:
            items = [('new', 'Start a new conversation')]
        def choose(selected):
            if not selected:
                return
            _switch_window_to(app, agent.name, None if selected == 'new' else selected)
        pick(app, f'{agent.name}: choose a conversation', items, choose)
        return
    if not rows:
        app.system_message("Nothing to resume.")
        return
    # Same picker as /model, so the two interactions cannot drift.
    items = []
    for path, meta, msgs in rows[:40]:
        stamp, turns, badge = _convo_meta_bits(path, msgs)
        # The conversation's own uuid — on disk all along, never shown.
        cid = path.parent.name[:8]
        # The owning seat, only for conversations written since v3
        # meta. Older ones show blanks rather than a fabricated name.
        who = str(meta.get("agent_name") or "")[:10]
        aid = str(meta.get("agent_id") or "")[:8]
        owner = f"{who} {aid}".strip() or "—"
        items.append(
            (
                str(path),
                f"{stamp}  {cid}  {owner:<19}  {turns:>3} msg{badge}  "
                f"{ConversationRepository.fmt_size(path.stat().st_size):>7}  "
                f"{ConversationRepository.label(meta, msgs)}",
            )
        )
    title = "Resume a conversation"
    if app.store.persist_error:
        # _note_persist_error announces the FIRST save failure and is
        # never heard from again; this badge is the on-demand
        # re-statement, on the exact surface the user is looking at.
        title += "  [!] SAVING IS BROKEN"
    pick(
        app,
        title,
        items,
        app._on_convo_picked,
        current=str(app.convo_path) if app.convo_path else None,
    )


def _cmd_convos(app, name: str, arg: str) -> None:
    # The picker UI, same as /resume with no argument - the old behaviour
    # printed the rows into the chat, which is what the modal already is.
    _open_convos_picker(app)

#: Same cap the derived title uses, so a named row cannot blow the column
#: apart when every other row is bounded.
_NAME_MAX = 60


def _cmd_rename(app, name: str, arg: str) -> None:
    """Name the CURRENT conversation, so it can be found by what it was for."""
    wanted = " ".join(arg.split())          # collapse newlines and runs of spaces
    if not wanted:
        current = ""
        if app.convo_path is not None and app.convo_path.exists():
            try:
                meta, _msgs = ConversationRepository.read(app.convo_path)
                current = str(meta.get("name") or "")
            except OSError:
                current = ""
        app.system_message(
            f"This conversation is named {current!r}." if current
            else "This conversation has no name. Give it one with /rename <name>."
        )
        return
    if len(wanted) > _NAME_MAX:
        wanted = wanted[:_NAME_MAX].rstrip() + "\u2026"
    # A conversation staged but not yet on disk has nowhere to put the record.
    # Materialising first means naming a fresh conversation works exactly like
    # naming an old one, instead of silently doing nothing.
    app._materialise_convo()
    if app.convo_path is None:
        app.system_message("No conversation to name yet.")
        return
    app.store.write_record({"type": "rename", "name": wanted})
    app.system_message(f"Named this conversation {wanted!r}. It shows in /convos and /resume.")


def _cmd_resume(app, name: str, arg: str) -> None:
    if not arg:
        _open_convos_picker(app)
        return
    from litetui.storage_catalog import conversations
    session = getattr(app, '_agent_session', None)
    if session is None:
        app.system_message('Choose an owned agent first with /resume; archives are read-only.')
        return
    try:
        rows = [(row.transcript, *ConversationRepository.read(row.transcript))
                for row in conversations(session.store.data_root, agent_id=session.authority.agent_id)]
        rows.sort(key=lambda row: row[0].stat().st_mtime, reverse=True)
    except (OSError, ValueError) as exc:
        app.system_message(f'Agent conversations blocked: {exc}')
        return
    target = None
    if arg.isdigit():
        idx = int(arg) - 1
        if 0 <= idx < len(rows):
            target = rows[idx]
    elif arg:
        # Match on the uuid FOLDER, not the transcript stem — every
        # transcript is named convo.jsonl, so stems no longer identify.
        for row in rows:
            uid = row[0].parent.name
            if uid == arg or uid.startswith(arg):
                target = row
                break
    if target is None and arg:
        app.system_message(
            f"No conversation matches {arg!r}. Run /resume with no argument to pick one."
        )
        return
    if target is None:
        _open_convos_picker(app)
        return
    app._resume(target[0])


def _cmd_claude(app, _name: str, arg: str) -> None:
    from litetui.claude_turn import command

    command(app, arg)


def _register(ctx) -> None:
    ctx.command(
        ("/claude",), _cmd_claude,
        palette="Claude session",
        help="Native Claude session: status | resolve (no replay) | continue | new.",
        group="convo",
        order=45,
    )
    # Ryan, 2026-12-04 (audit page, clear_name = "screen"): "remove /reset only /new start a new convo".
    # /clear now clears the screen (misc.py, with /clear-screen and /cls).
    ctx.command(
        ("/new",), _cmd_new,
        palette="New conversation",
        help="Start fresh. This chat is saved first.",
        group="convo",
        order=10,
    )
    ctx.command(
        ("/agent-new",), _cmd_agent_new,
        palette="New agent",
        help="/agent-new NAME creates that agent (its own folder) and switches this window to it.",
        group="convo",
        order=11,
    )
    ctx.command(
        ("/system",), _cmd_system,
        palette="System prompt",
        help="/system <text> replaces this conversation's system prompt.",
        group="convo",
        order=50,
    )
    ctx.command(
        ("/compact",), _cmd_compact,
        palette="Compact conversation",
        help="Makes room to keep going by summarising older messages. Nothing is deleted.",
        group="convo",
        order=30,
    )
    ctx.command(
        ("/convos", "/conversations", "/list"), _cmd_convos,
        palette="Conversations",
        help="Reopen an earlier chat.",
        group="convo",
        order=20,
    )
    ctx.command(
        ("/resume",), _cmd_resume,
        palette="Resume conversation",
        help="Pick an earlier chat, or /resume N or /resume <id> to jump straight in.",
        group="convo",
        order=21,
    )
    ctx.command(
        ("/rename",), _cmd_rename,
        palette="Rename conversation",
        help="Give this chat a name so you can find it later.",
        group="convo",
        order=40,
    )


PLUGIN = PluginManifest(id="convo", register=_register)
