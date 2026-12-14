# BUGHUNT.md — T1467: Basalt engine hunt

- **Agent:** Qwen4-Coder (Linus architecture), worker tier, agent id 6cc4d1bc-6b12-4a3e-b865-48ca607a1539.
- **Worktree:** `C:\Projects\.scratch\litetui-bughunt-q4`, branch `qwen4/T-bughunt-20261214`, from develop `80bb0879`. Not pushed, not merged.
- **Wall clock (this machine, -05:00):** hunt start ≈ 2026-12-14 17:20 (first tool call; worktree dated 17:18:50; first in-hunt recorded timestamp 17:25:26) — end 17:31:04 (this record; the final commit lands just after).
- **Head-to-head note:** the kanban card T1467 read `reviewing`, assigned to `af03e3cb…` (the other model with the same brief) when I first touched it; I set it `building` at start. I did not call `complete` — that is not mine to close in a head-to-head.

## Method

Read in full: `basalt_engine.py` (638 lines), `engine_autostart.py` (270 lines), the three target
test files — plus everything the lead's message passes through: `strata_backend.py`,
`basalt_backend.py`, `strata_engine.py` (spawn/probe/wait), `engine_lifecycle.py`,
`ninfer_engine.wait_for_ready`, the `model_switch.py` start wiring, the `app.py` send path
(`_ensure_chat_ready`), `engine_status_export.py`, and every consumer of `_health_state`.
Every bug below was written test-first (red confirmed), then fixed (green), then committed
separately. Only the touched test files were run — never the full suite.

## Bugs

| id | file:line (at 80bb0879) | what goes wrong | severity | fixed | test |
| -- | -- | -- | -- | -- | -- |
| B1 | `strata_backend.py:90,114,162,255` · `basalt_backend.py:62` · `basalt_engine.py:534` | **The lead.** A server still loading its weights says `loaded:false` with `loading:true` on `/health` (and status `"loading"` on `/v1/models`), but `_health_state` collapsed both forks to `'unloaded'`. Every message built from it then lied: `_chat_ready_sync` refused a send during a load with *"the Basalt server has unloaded its model; sending would load it again"* (the exact words Ryan saw 16:25), `_ensure_running_sync` told him to load/stop a load already in flight, `engine_status` said UNLOADED, `basalt_engine.refuse_reason` advised *"load it from that server's own page"* on a server that was loading, and `--engine-status` reported the wrong state to the Model Hub. Trigger: any request while Basalt loads (e.g. after `/engine restart`, or a send from a window that is not the one waiting). | high | **y** — `5b76b9b3` | `test_basalt_backend.py::test_a_server_still_loading_is_not_ready_and_says_loading_not_unloaded` + `::test_an_unloaded_server_is_not_ready_and_says_unloaded` (split of the old conflating test); `test_strata_backend.py::test_a_server_still_loading_says_loading_not_unloaded`; `test_basalt_engine.py::test_start_refuses_before_spawning_when_a_basalt_server_already_answers` (new loading arm) |
| B2 | `engine_autostart.py:93-102` | `settings_key` listed nine **ninfer** fields by hand, so for basalt/strata/xolotl the T1338 "remembered failure" key was the backend name plus Nones: every declined send stayed declined no matter what the engine's own settings changed — the opposite of the contract *"a different setting tries again"*. Two ninfer argv settings (`ninfer_auto_long_anchors`, `ninfer_derive_session_keys`, read at `ninfer_engine.py:328-330`) were missing from the list too. Latent for basalt/strata today (see F2) but real for ninfer now. | medium | **y** — `3e544dc5` | `test_engine_words_t1338.py::test_a_basalt_failure_is_remembered_under_basalts_own_settings` + `::test_a_ninfer_setting_that_changes_the_argv_also_unblocks` |

The fix for B1 adds a `"loading"` health state where the server itself reports it (`loaded:false`
+ `loading`), keeps "not ready for a turn" exactly as before, and gives the loading case its own
words in all four message sites. Consumers checked: `engine_autostart.nothing_serving` (`!= "loaded"`,
unchanged), `engine_status_export` (passes the state through — the Model Hub now sees `loading`;
`subagent_local.py` already treats `"loading"` as a valid state), `prefix_persist` (`== "loaded"`),
`model_switch`/`stop_engine` (`is not None`), Xolotl (inherits the shared code; its fake reports no
`loading`, behavior unchanged). **Real-server evidence:** this box's live Basalt answered
`GET /health` with `{"loaded":true,"loading":false,"service":"basalt",…}` — the `loading` field the
fix keys on is the real server's schema, not a test-fake invention.

## Found, deliberately NOT fixed (reported, not silently changed)

| id | file:line | finding | why not fixed |
| -- | -- | -- | -- |
| F1 | `basalt_engine.py:391-395` vs `:445-452` | `validate()` rejects `basalt_kv="fp8"` (not in `KV_CHOICES`) before `run_config`'s arch branch can accept it, so the documented Inkling fp8 path ("its engine takes fp16 or fp8 or int8", #552) is dead code and a hand-set fp8 gets the wrong refusal. The Settings UI only offers `KV_CHOICES`, so only a hand-edited settings file reaches it. | The fix is a product decision (offer fp8 in the UI? make `validate` arch-aware? drop fp8 from the docs?). Flagged for the leader. |
| F2 | `strata_engine.py` `spawn_server` → `_fail_start` (no `reason`) + `engine_autostart.remember_failure` | The T1338 "don't retry the same failing start" block only ever fires for errors carrying `.reason` — only ninfer's `start` sets those. Basalt/Strata/Xolotl failures are never remembered, so the five-spawns-in-six-minutes pain T1338 measured is still available to them. | Whether their failures should be remembered (and in what vocabulary — `engine_words.explain_failure` is ninfer-specific) is a design question. B2 made the key correct for every engine, so the mechanism works the day a reason is set. |
| F3 | `basalt_engine.py:492-500` | `engine_process_alive` matches process name `basalt`, but the server runs as `python -m serve.server`; between the spawn and the engine binary appearing (or the port binding), a second `/engine start` is not blocked by the process check. The probe/port checks catch it once `/health` answers — the window is small. | When Basalt spawns `basalt.exe` is not knowable from this repo; the strata fork has the same shape. Noted, not fixed on a guess. |
| F4 | `basalt_engine.py:564-575` | `runtime_missing` checks only `cudart64_13.dll` but the refusal text names `cublas64_13.dll` and `cublasLt64_13.dll` too: cudart present + cublas absent passes the gate and the engine dies at load. The message over-claims relative to the check. | Cannot verify Basalt's real DLL dependency set from here; widening the check could refuse working installs. Noted. |
| F5 | `engine_autostart.py:141-158` | `settle` (async worker `finally`) calls `nothing_serving`, which does a synchronous HTTP probe — up to the 2 s timeout inside the event loop. | Perf wart, not a correctness bug; local refused connections answer in ms. Noted. |
| F6 | `basalt_engine.py:285` | `_ARCH_CACHE` never evicts: keyed on (path, mtime, size), an entry is added whenever a pack is rewritten. | Negligible for a desktop app. Noted. |

Also observed (test infrastructure, not product): two concurrent pytest runs in one worktree plus a
test-file edit tripped the conftest checkout-root guard once; it did not reproduce in isolation and
no product test was affected. The old `test_a_server_still_loading_or_unloaded_is_not_ready_for_a_turn`
codified B1's conflation in its docstring; the fix splits it into the two tests above.

## Validation

- Red confirmed before each fix: B1's two new basalt tests + the refuse_reason arm failed with the
  old "unloaded"/"load it" words; B2's two tests failed with the stale block.
- Green after: `tests\test_basalt_engine.py tests\test_basalt_backend.py tests\test_basalt_thinking_floor.py
  tests\test_strata_backend.py tests\test_engine_words_t1338.py` — **145 passed** (combined final run).
- Baselines before the hunt: 101 passed (three basalt files), 40 passed + 1 unrelated guard error
  (the concurrent-run artifact above; the single test passes in isolation).
- Not run: the full suite (per the brief), and `C:\Projects\LiteTUI` itself was never touched.