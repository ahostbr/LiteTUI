import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from litetui.custom_backend import CustomBackend, api_base
from litetui.launch_options import LaunchOptions, prepare
from litetui.llm_backend import BackendError, make_backend
from litetui.settings import Settings


@pytest.fixture
def endpoint():
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get('Authorization')))
            body = json.dumps({'data': [{'id': 'fixture'}]}).encode()
            self.send_response(200 if self.path == '/v1/models' else 404)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{server.server_port}', requests
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.mark.asyncio
async def test_custom_discovery_auth_and_strict_model(endpoint, monkeypatch):
    url, requests = endpoint
    monkeypatch.setenv('TEST_CUSTOM_KEY', 'fixture-secret')
    backend = make_backend(Settings(backend='custom', custom_base_url=url,
                                   custom_api_key_env='TEST_CUSTOM_KEY', custom_context_length=8192))
    assert isinstance(backend, CustomBackend)
    assert await backend.ensure_running() == 'ok'
    assert (await backend.list_models())[0].key == 'fixture'
    assert await backend.model_info('fixture') == (8192, 'llm', True)
    with pytest.raises(BackendError, match='no model fallback'):
        await backend.ensure_chat_ready('wrong')
    assert requests and all(item == ('/v1/models', 'Bearer fixture-secret') for item in requests)
    with pytest.raises(BackendError, match='no standard load'):
        await backend.load('fixture', ctx=4096)


@pytest.mark.parametrize('url', ['ftp://localhost', 'http://user:secret@localhost', 'http://localhost/?key=x'])
def test_invalid_url(url):
    with pytest.raises(ValueError):
        api_base(url)


@pytest.mark.parametrize('backend,options,message', [
    ('codex', LaunchOptions(context_length=8192), 'Codex manages'),
    ('codex', LaunchOptions(base_url='http://localhost:1'), 'Codex manages'),
    ('ninfer', LaunchOptions(context_length=8192), 'fixed at startup'),
    ('llamacpp', LaunchOptions(context_length=8192), 'requires --load-model'),
    ('custom', LaunchOptions(load_model=True), 'supported by'),
    ('custom', LaunchOptions(server_mode='start', base_url='https://remote.example/v1', server_command=['server']), 'loopback'),
    ('custom', LaunchOptions(server_command=['server']), 'requires --backend'),
    ('lmstudio', LaunchOptions(max_tokens=-1), 'positive'),
])
def test_unsupported_options_fail_before_start(backend, options, message):
    with pytest.raises(ValueError, match=message):
        options.overrides(Settings(), backend, 'fixture')


@pytest.mark.parametrize('backend,field', [('custom', 'custom_base_url'), ('ninfer', 'ninfer_host'), ('llamacpp', 'llama_host'), ('lmstudio', 'lm_host')])
def test_endpoint_override(backend, field):
    values = LaunchOptions(base_url='http://127.0.0.1:1235/v1').overrides(Settings(), backend, 'fixture')
    assert values[field] == 'http://127.0.0.1:1235' + ('/v1' if backend == 'custom' else '')
    if backend == 'llamacpp':
        assert values['llama_attach_hosts'] == []


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['llamacpp', 'lmstudio'])
async def test_load_precedes_ready(backend):
    calls = []
    async def ensure():
        calls.append('connect')
        return 'ok'
    async def load(key, *, ctx):
        calls.append(('load', key, ctx))
    async def ready(key):
        calls.append(('ready', key))
    app = SimpleNamespace(backend=SimpleNamespace(name=backend, ensure_running=ensure, load=load, ensure_chat_ready=ready),
                          _cli_initial_model='fixture', _launch_options=LaunchOptions(load_model=True, context_length=8192))
    assert await prepare(app) == 'ok'
    assert calls == ['connect', ('load', 'fixture', 8192), ('ready', 'fixture')]


@pytest.mark.asyncio
async def test_explicit_dead_llama_endpoint_never_spawns(monkeypatch):
    monkeypatch.setattr('litetui.llm_backend._healthy', lambda host: False)
    engine = SimpleNamespace(name='llamacpp', host=lambda: 'http://127.0.0.1:1', ensure_running=AsyncMock())
    app = SimpleNamespace(backend=engine, _launch_options=LaunchOptions(base_url=engine.host()))
    with pytest.raises(BackendError, match='no fallback'):
        await prepare(app)
    engine.ensure_running.assert_not_called()


@pytest.mark.asyncio
async def test_cli_waits_for_actual_connection():
    from litetui.app import LiteTUI
    from litetui.llm_backend import ModelRow
    event = asyncio.Event()
    app = SimpleNamespace(_launch_options=LaunchOptions(timeout=1), _connect_done=event,
        _connect_settled=True, _gui_connection_success=True, available_models=['fixture'],
        model_rows={'fixture': ModelRow('fixture', None, 'server', True)},
        _cli_initial_model='fixture', _cli_system_prompt=None, _first_prompt=None, _cli_convo_id=None,
        _resume_cli_convo=lambda: True,
        _update_header=lambda: None, _fetch_ctx_window=lambda: None)
    task = asyncio.create_task(LiteTUI._apply_cli_args.__wrapped__(app))
    await asyncio.sleep(0)
    assert not task.done()
    event.set()
    await task
    assert app._model_id == 'fixture'
    assert app._cli_launch_error is None


@pytest.mark.asyncio
async def test_ninfer_start_is_explicit():
    engine = SimpleNamespace(name='ninfer', start_engine=AsyncMock(return_value='started'), ensure_running=AsyncMock(return_value='ok'))
    app = SimpleNamespace(backend=engine, _system=lambda text: None, _launch_options=LaunchOptions(server_mode='connect'))
    await prepare(app)
    engine.start_engine.assert_not_called()
    app._launch_prepared = False
    app._launch_options.server_mode = 'start'
    await prepare(app)
    engine.start_engine.assert_awaited_once()
    assert app._explicit_launch_load is False


@pytest.mark.asyncio
async def test_lmstudio_server_start_uses_requested_port(monkeypatch):
    from litetui import ttyguard
    seen = []
    monkeypatch.setattr('litetui.launch_options.shutil.which', lambda name: 'lms.exe')
    monkeypatch.setattr(ttyguard, 'run', lambda argv, **kw: (seen.append(argv) or SimpleNamespace(returncode=0)))
    engine = SimpleNamespace(name='lmstudio', host=lambda: 'http://127.0.0.1:7777', ensure_running=AsyncMock(return_value='ok'))
    app = SimpleNamespace(backend=engine, _launch_options=LaunchOptions(server_mode='start'))
    await prepare(app)
    assert seen == [['lms.exe', 'server', 'start', '--port', '7777']]


@pytest.mark.asyncio
async def test_lmstudio_thinking_is_probed_for_selected_model(monkeypatch):
    from litetui.app import LiteTUI
    from litetui.llm_backend import ModelRow
    seen = []
    def probe(host, model, seed):
        seen.append(model)
        return ['off', 'low', 'medium', 'xhigh']
    monkeypatch.setattr('litetui.app.thinking_probe.get_effective_levels', probe)
    class App(SimpleNamespace):
        @property
        def model_id(self):
            return self._model_id
    app = App(_model_id='old', backend=SimpleNamespace(name='lmstudio'),
        settings=Settings(lmstudio_graded_thinking_models=['fixture']),
        _cli_thinking_level='medium', _cli_initial_model='fixture',
        _cli_system_prompt=None, _first_prompt=None, _cli_convo_id=None, available_models=['fixture'],
        model_rows={'fixture': ModelRow('fixture', None, 'server', True)},
        _resume_cli_convo=lambda: True,
        _update_header=lambda: None, _fetch_ctx_window=lambda: None)
    await LiteTUI._apply_cli_args.__wrapped__(app)
    assert seen == ['fixture']
    assert app._cli_effective_thinking == 'medium'
    assert app._cli_launch_error is None


def test_cli_output_limit_beats_saved_model_override():
    from litetui.app import LiteTUI
    app = SimpleNamespace(model_id='fixture', _launch_options=LaunchOptions(max_tokens=32),
        backend=SimpleNamespace(request_overrides=lambda key: {'max_tokens': 999}))
    assert LiteTUI._effective_request_overrides(app)['max_tokens'] == 32


def test_custom_reconnect_keeps_invocation_until_explicit_edit(tmp_path):
    from dataclasses import replace

    from litetui.settings_runtime import prepare_reconnect
    saved = Settings(backend='custom', custom_base_url='http://localhost:9999/v1')
    active = replace(saved, custom_base_url='http://localhost:1235/v1')
    app = SimpleNamespace(settings=active, backend=CustomBackend(active), convo_dir=tmp_path,
        _invocation_saved_values={'custom_base_url': saved.custom_base_url},
        _settings_service=SimpleNamespace(
            agent_session=None, conversation_root=tmp_path.parent,
            snapshot=lambda name: SimpleNamespace(effective=saved),
        ))
    prepare_reconnect(app)
    assert app.backend.base_url() == 'http://localhost:1235/v1'
    app._invocation_saved_values.clear()
    prepare_reconnect(app)
    assert app.backend.base_url() == 'http://localhost:9999/v1'


@pytest.fixture
def started_server(tmp_path, monkeypatch):
    """A custom server that exists only once start_custom launches it, and answers /v1/models from a script.

    `states` is what each /v1/models answer reports for the model `listed`; the last entry repeats.
    Returns (app, served): `served` is the status of every answer the server gave.
    """
    import socket

    from litetui import paths, ttyguard

    servers, killed = [], []

    def build(states, *, listed='fixture', timeout=5):
        served = []
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                state = states[min(len(served), len(states) - 1)]
                served.append(state)
                row = {'id': listed} if state is None else {'id': listed, 'status': {'value': state}}
                body = json.dumps({'data': [row]}).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass

        def popen(argv, **kwargs):
            server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            servers.append((server, thread))
            return SimpleNamespace(pid=4321, poll=lambda: None, wait=lambda timeout=None: 0, returncode=None)

        monkeypatch.setattr(ttyguard, 'popen', popen)
        monkeypatch.setattr(ttyguard, 'kill_tree', lambda pid, proc: (killed.append(pid) or True))
        monkeypatch.setattr(paths, 'data_root', lambda: tmp_path)
        settings = Settings(backend='custom', custom_base_url=f'http://127.0.0.1:{port}')
        app = SimpleNamespace(backend=CustomBackend(settings), _cli_initial_model='fixture', _system=lambda text: None)
        options = LaunchOptions(server_mode='start', server_command=['server'], timeout=timeout)
        return app, options, served, killed

    yield build
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.asyncio
async def test_start_custom_waits_while_the_launch_model_is_still_loading(started_server):
    # Basalt answers /v1/models at once and lists its model as "loading" until the weights are in (T1353).
    from litetui.launch_options import start_custom
    app, options, served, _killed = started_server(['loading', 'loading', 'loading', 'loaded'])
    await start_custom(app, options)
    assert served[:4] == ['loading', 'loading', 'loading', 'loaded']
    assert app.backend.loaded_models() == ['fixture']


@pytest.mark.asyncio
@pytest.mark.parametrize('states,listed', [
    ([None], 'fixture'),            # a plain OpenAI server reports no status: listed means ready
    (['loaded'], 'fixture'),
    (['loading'], 'another-model'),  # the launch model is not the one loading: nothing to wait for here
])
async def test_start_custom_returns_at_the_first_answer_when_nothing_is_loading(started_server, states, listed):
    from litetui.launch_options import start_custom
    app, options, served, _killed = started_server(states, listed=listed)
    await asyncio.wait_for(start_custom(app, options), 3)
    assert len(served) == 1


@pytest.mark.asyncio
async def test_start_custom_stops_the_server_when_the_model_never_finishes_loading(started_server):
    from litetui.launch_options import start_custom
    app, options, served, killed = started_server(['loading'], timeout=1)
    with pytest.raises(TimeoutError):
        await start_custom(app, options)
    assert len(served) > 1 and set(served) == {'loading'}
    assert killed == [4321]
    assert app._custom_server_process is None


@pytest.mark.asyncio
async def test_real_custom_server_start_chat_and_cleanup(tmp_path, monkeypatch):
    import socket
    import sys

    from litetui.agent_launcher import start_headless_child, validate_request
    from litetui.agent_supervisor import AgentProcess

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    script = tmp_path / 'server with spaces.py'
    script.write_text('''import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"data":[{"id":"fixture"}]}'
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        # Recorded first: a failed assert below only drops the connection.
        with open(sys.argv[0] + '.request.json', 'w', encoding='utf-8') as seen:
            json.dump({k: v for k, v in request.items() if k != 'messages'}, seen)
        assert request['model'] == 'fixture'
        assert request['reasoning_effort'] == 'none'
        assert request['max_tokens'] == 32
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        chunk = {'id':'test','object':'chat.completion.chunk','created':1,'model':'fixture',
                 'choices':[{'index':0,'delta':{'content':'fixture ok'},'finish_reason':None}]}
        self.wfile.write(('data: '+json.dumps(chunk)+'\\n\\ndata: [DONE]\\n\\n').encode())
        self.wfile.flush()
    def log_message(self, *args): pass
HTTPServer(('127.0.0.1', int(sys.argv[1])), Handler).serve_forever()
''', encoding='utf-8')
    root = tmp_path / 'data'
    root.mkdir()
    (root / 'settings.json').write_text(json.dumps({'tools_enabled': False, 'mcp_enabled': False,
        'skills_enabled': False, 'default_model': None, 'pin_default_model': False}))
    # Real owned CLI/session/registration, with only the external receipt
    # transport replaced. Never register this subprocess in the live fleet.
    registration_log = tmp_path / 'registration.jsonl'
    registration_cli = tmp_path / 'fixture registration.py'
    registration_cli.write_text('''import json, os, sys
from pathlib import Path
from litetui.agent_ownership import AgentAuthority
from litetui.agent_store import AgentStore
root = Path(ROOT)
args = sys.argv[1:]
allowed = False
receipt = None
try:
    authority = AgentAuthority.from_agent(AgentStore(root).find_agent(name='LiteTUI'))
    expected = ['register', '--strict-identity', '--agent-id', authority.agent_id,
        '--cli', 'litetui', '--model', authority.model, '--tier', 'worker',
        '--name', authority.name, '--thinking-level', authority.thinking_level,
        '--session-pid', str(os.getppid()), '--backend', authority.backend]
    allowed = args == expected
    if allowed:
        receipt = dict(agent_id=authority.agent_id, name=authority.name,
            backend=authority.backend, model=authority.model,
            thinking_level=authority.thinking_level, session_pid=os.getppid())
except (ValueError, OSError):
    pass
with open(LOG, 'a', encoding='utf-8') as stream:
    stream.write(json.dumps(dict(argv=args, allowed=allowed, receipt=receipt,
        pid=os.getpid(), session_pid=os.getppid())) + '\\n')
if not allowed:
    print('fixture refuses every command except exact owned registration', file=sys.stderr)
    sys.exit(1)
print('Folder-owned identity: ' + json.dumps(receipt))
'''.replace('Path(ROOT)', f'Path({str(root)!r})').replace('open(LOG,', f'open({str(registration_log)!r},'), encoding='utf-8')
    bootstrap = tmp_path / 'owned child bootstrap.py'
    bootstrap.write_text('''import os, sys
assert os.environ.get('LITETUI_DISABLE_UPDATE_CHECK') == '1'
assert 'LITETUI_FORCE_UPDATE_CHECK' not in os.environ
assert all(key not in os.environ for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'))
assert os.environ.get('NO_PROXY') == os.environ.get('no_proxy') == '127.0.0.1,localhost,::1'
from litetui import cli, harness
executable = EXECUTABLE
original_run = harness.ttyguard.run
def fixture_transport(command, **kwargs):
    if command and command[0] == executable:
        return original_run([sys.executable, *command], **kwargs)
    return original_run(command, **kwargs)
harness.harness_disabled = lambda: False
harness._liteharness_exe = lambda: executable
harness.ttyguard.run = fixture_transport
cli.main()
'''.replace('EXECUTABLE', repr(str(registration_cli))), encoding='utf-8')
    from pathlib import Path
    from litetui import agent_supervisor
    original_child_argv = agent_supervisor.python_child_argv
    def owned_child_argv(*, module, args):
        assert module == 'litetui.cli'
        return original_child_argv(script=bootstrap, args=args)
    monkeypatch.setattr(agent_supervisor, 'python_child_argv', owned_child_argv)
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('USERPROFILE', str(home))
    # Child startup must not inherit updater/proxy effects from the test host.
    monkeypatch.setenv('LITETUI_DISABLE_UPDATE_CHECK', '1')
    monkeypatch.delenv('LITETUI_FORCE_UPDATE_CHECK', raising=False)
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost,::1')
    monkeypatch.setenv('no_proxy', '127.0.0.1,localhost,::1')
    monkeypatch.setenv('PYTHONPATH', str(Path(__file__).resolve().parents[1] / 'src'))
    spec = validate_request({'prompt': 'test', 'backend': 'custom', 'model': 'fixture',
        'workspace': str(tmp_path), 'thinking_level': 'off', 'launch': {
            'base_url': f'http://127.0.0.1:{port}/v1', 'server_mode': 'start',
            'server_command': [sys.executable, str(script), '{port}'],
            # The child's own system prompt is ~4.1k tokens (measured 2026-12-08), so a
            # 4096 window trips the context guard before any request is sent.
            'context_length': 32768, 'max_tokens': 32, 'timeout': 30}},
        parent_profile='autonomous', depth=0)
    # T1049 (Owner's clause 2a): a child is never autonomous; an autonomous parent
    # delegates interactive, and the child's handshake reports exactly that.
    assert spec.tool_profile == 'interactive'
    process = AgentProcess()
    try:
        ready = await start_headless_child(spec, process, workspace=tmp_path,
                                          data_root=root, supported_levels=['off'])
        assert ready['backend'] == 'custom'
        assert ready['tool_profile'] == 'interactive'
        assert ready['context_length'] == 32768
        registrations = [json.loads(line) for line in registration_log.read_text(encoding='utf-8').splitlines()]
        accepted = [row for row in registrations if row['allowed']]
        assert len(accepted) == 1
        assert accepted[0]['receipt']['session_pid'] == ready['pid']
        assert accepted[0]['receipt']['model'] == 'fixture'
        result = await process.collect_turn(timeout=15)
        assert result['summary'] == 'fixture ok', (result, list(process.diagnostics))
        process.process.stdin.write(b'{"type":"shutdown"}\n')
        await process.process.stdin.drain()
        await asyncio.wait_for(process.process.wait(), 20)
        with socket.socket() as sock:
            assert sock.connect_ex(('127.0.0.1', port)) != 0
    finally:
        await process.close()
