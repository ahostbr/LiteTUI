"""Owned SDK connections, with no process-default endpoint configuration."""
from contextlib import contextmanager
from threading import RLock, Event, Thread

# The installed SDK exposes timeout only as a module-global setting. Serialize
# our synchronous control operations and restore it even on failure. This does
# not assert control over unrelated embedders calling the SDK directly.
_SDK_CONTROL_LOCK = RLock()


class ReloadFailed(Exception):
    """The bigger load failed after the model was unloaded; `back` says whether the old one is loaded again."""

    def __init__(self, old_size, back):
        super().__init__(f'reload failed (old size {old_size}, restored={back})')
        self.old_size = old_size
        self.back = back


class LMStudioSession:
    def __init__(self, host, *, timeout):
        import lmstudio
        self.sdk = lmstudio
        self.host = host
        self.timeout = timeout
        self._client = None
        self._closed = False
        self._state_lock = RLock()
        self._cleanup_done = Event()
        self.cleanup_error = None

    @contextmanager
    def _operation(self):
        with _SDK_CONTROL_LOCK:
            if self._closed:
                raise RuntimeError('LM Studio session is closed')
            previous = self.sdk.get_sync_api_timeout()
            try:
                self.sdk.set_sync_api_timeout(self.timeout)
                if self._client is None:
                    self._client = self.sdk.Client(self.host)
                yield self._client
            finally:
                self.sdk.set_sync_api_timeout(previous)

    def load(self, key, *, config=None):
        with self._operation() as client:
            want = (config or {}).get('contextLength')
            old = None
            if want:
                # .model() hands back a loaded model as it is, whatever config it is given, so a
                # model loaded too small is unloaded first. Its other load settings (how much of it
                # is on the card among them) go into the new load.
                for model in client.list_loaded_models():
                    if model.identifier == key:
                        size = model.get_context_length()
                        if size < want:
                            old = {**model.get_load_config().to_dict(), 'contextLength': size}
                            config = {**old, **config}
                            model.unload()
                        break
            try:
                client.llm.model(key, config=config)
            except Exception as failed:
                if old is None:
                    raise
                try:  # nobody is left without the model they had
                    client.llm.model(key, config=old)
                except Exception:
                    raise ReloadFailed(old['contextLength'], False) from failed
                raise ReloadFailed(old['contextLength'], True) from failed

    def unload(self, key):
        with self._operation() as client:
            for model in client.list_loaded_models():
                if model.identifier == key:
                    model.unload()
                    break

    def close(self, *, timeout=0.1):
        """Reject new work immediately; wait only a bounded time for cleanup.

        False means pending or failed, never proof that a loader stopped.
        The worker retains this session until in-flight SDK operations settle.
        """
        with self._state_lock:
            if not self._closed:
                self._closed = True
                Thread(target=self._finish_close, daemon=True,
                       name='litetui-lms-close').start()
        return self.wait_closed(timeout=timeout)

    def wait_closed(self, *, timeout=0):
        return self._cleanup_done.wait(timeout) and self.cleanup_error is None

    def _finish_close(self):
        try:
            with _SDK_CONTROL_LOCK:
                if self._client is not None:
                    self._client.close()
                self._client = None
        except BaseException as exc:
            self.cleanup_error = f'{type(exc).__name__}: {exc}'
        finally:
            self._cleanup_done.set()
