# Changelog

LiteTUI — a local-LLM TUI harness with per-conversation memory, a fleet seat,
and a real tool loop.

Versions below **0.7.0 were assigned retroactively** on 2026-08-20 from the git
history. They mark real milestones in that history, but they were never tagged
or released at the time — the project had no version at all until this file
existed. Everything from 0.7.0 onward is assigned as it happens.

Format follows [Keep a Changelog](https://keepachangelog.com). This project
uses semantic versioning; interfaces still move weekly.

The version itself lives in `version.py` and nowhere else. `tests/test_version.py`
fails if this file's top released heading disagrees with it.

---

## [Unreleased]

## [2.0.3] - 2026-12-31

- Voice input works on a PC without Microsoft's C++ runtime: LiteTUI brings the two files it needs, with nothing to click or install.
- Picking llama.cpp without its program opens the system's file dialog. The engine list speaks in plain words.
- Settings: the engine and its program stand together; cloud keys are last, as cloud accounts.
- A model that is not loaded is no longer described as loaded.
- Basalt: when a model does not fit into memory, the load says how much it wants and how much is free, and that it then runs slower. It starts all the same.
- In the old console window, one line says why some borders are boxes.
- Choosing a file or folder works again.
- Searching Settings for llama-server finds its program field.
- In the old console window, the name of the selected Settings tab can be read.
- A later start says plainly that the remembered model is not loaded, instead of speaking of a `--model` nobody typed.

## [2.0.2] - 2026-12-31

### First start
- LiteTUI says at once that it is starting.
- The first screen shows the model servers found on this PC, or offers to look again. Settings open without a model server.
- A new profile asks before it runs a command, changes or deletes a file, or sends anything off the PC. An existing profile keeps its level.
- A new window starts with the engine and model used last.

### Small models and first messages
- A first message fits small windows: the request is shorter there, and where LiteTUI can load the model it offers to load it bigger.
- The context question opens with the size a loaded model is loaded with, and says that another number loads it again.
- A server that goes away mid-answer is named, with what to do. A load refused for lack of memory offers one button to try again.

### Settings
- Every path has a file or folder dialog.

### Voice
- A download starts only on a press: "Download voice-in model" says what it gets, how big and where to.
- The Voice tab installs fixed, checksummed versions into a folder of LiteTUI's own, and can remove them.
- Two new recording cues.

## [2.0.1] - 2026-12-28

### Fixed
- **LiteTUI works on its own.** LiteHarness is optional: messages are sent on a PC without it, and with it nothing changes.
- **Your conversations, memory and settings are kept in your own folder,** `~/.litetui`. What an installed LiteTUI already has is copied there at the next start; the old copy stays. A source checkout keeps its data in the checkout, and `LITETUI_DATA_ROOT` still decides when it is set.
- **An installed LiteTUI has all its tools.** The Chrome tool, screen control, `/mark`, the conversation search and three skills were missing from the package. On a PC with LiteSuite, LiteSuite's tools are offered too.
- **The first start says what the authority level means.** LiteTUI starts as autonomous: it changes files and runs commands without asking, and only its delete tool always asks. A new install now says so, and that Shift+Tab changes it.
- **Pasting several lines keeps all of them.** They land in the message box as one line.

## [2.0.0] - 2026-12-27

Version 2.0, together with the whole Lite Suite.

## [0.35.0] - 2026-12-27

LiteTUI finds and installs Basalt by itself, runs independent tool calls at the same time, keeps your first order word for word through every compaction, and stops a local model that is stuck repeating itself. Security and stability update. Nothing here has been checked end to end by the maintainer.

### Added
- **LiteTUI installs and finds Basalt itself.** With no path set, the newest Basalt install that can run the chosen model is used. When none can, LiteTUI says what it would download and how big, and installs it after a yes (also `/engine install` or `/engine update`): the signed release from GitHub, its Python packages, and NVIDIA's cuBLAS. No Python or CUDA toolkit is needed first. `/model` lists every model once, from every install and from the `basalt-models` folder. The install-folder setting moved to Basalt > Advanced and is only for your own build.
- **A reply that gets stuck repeating itself is dropped and asked for once more.** A local model could write the same few lines until the output limit, 25,000 tokens in the case seen. LiteTUI now stops it after about 4,000 characters of repetition, says so in the transcript and in the conversation, and asks again; a second loop in a row runs on as before. Local engines only, never once a tool call has begun, off in benchmarks. On by default: Settings > Agent loop > Retry a reply that repeats itself.
- **Your first order survives every compaction word for word.** A summary retells it in the model's words, and the next one retells that. LiteTUI now puts the first message of the conversation above each summary itself, with its date and a line that newer orders beat it. On by default: Settings > Compaction > Keep the first order word for word. Codex compacts by itself and is not touched; a conversation compacted before this version has no first message left to keep.
- **A speed switch for Basalt models** (Settings > Basalt > speed: normal, mild, turbo). A pack offers its speeds in its own `.launch.json` (`{"speed": "turbo", "speeds": {"normal": {}, "turbo": {"route-prior": 0.03}}}`); blank uses the default named there, and a pack without speeds is not touched. `/engine start` says which speed it uses.
- **gpu_job.** One GPU-heavy command per call, with the seat's own engine suspended meanwhile. A program already holding more than 1 GiB of the card refuses the call by name, every call asks you first, and the engine comes back afterwards, also after a failure.
- **Local subagents start together.** When the children run on a local engine, the subagent calls of one round start at the same time so Basalt can batch them.
- **More for host programs.** `--engine-status` reports each engine's state and model, `--settings-schema` and `--set-settings` export every engine's settings, `--list-models` lists the models. A refused launch can leave its reason in a file for the program that started it.
- **More Basalt settings.** How many conversations run at once, `/engine vram N|full` to lend graphics memory to another program without a restart, and a switch for the thinking floor.
- **A benchmark mode.** `--mode litebench` gives a model only the benchmark's own prompt and tools and records every request.

### Changed
- **`litetui --litebench-info` also names the user's limits** (turns, reply tokens, thinking, compaction), so a benchmark can think, compact and stop as LiteTUI does in daily work. In `--mode litebench` a host may now switch compaction on; it stays off otherwise.
- **`turn_end` says `compacting: true`** when a turn only pauses for a compaction, and a compaction that wrote no summary now sends its `compaction` event too. A host could take the one for the end of the task and waited for the other in vain.
- **Tool calls that do not depend on each other run at the same time.** No setting. Approvals are still asked one at a time and results keep their order. Two shell commands overlap only when both are plainly read-only; writes and edits always run alone.
- **A shell command moves to the background after 5 seconds, not 30.** A saved 30, the old default, becomes 5 once; a 30 chosen afterwards stays.
- **Agents reach for a real browser first** when they read the web, and try more before they call a page unreachable.
- **Stricter checks around shell commands.** Deleting is a tool of its own that always asks.
- **Compaction works in slices.** A long conversation is summarised piece by piece with a running list of the files touched, and the rows say `Slice i/N`.
- **An interactive seat asks before it acts on an unattended turn.**
- **Inside LiteSuite the footer hides** and its rows appear in LiteSuite's terminal footer.
- **A Basalt context setting above the model's own maximum is lowered, not refused**, and the start notice says so. A model whose limit is unknown gets the number you asked for.

### Fixed
- **A large file read arrives whole.** `read` returned up to 50 KB, just over the 50,000 characters a tool result may have, so a file that filled it was cut a second time and the model saw 4,000 characters of it, while the note told it to go on after the rest. `read` now stops at 48 KB.
- **The file named "Full output" really is the full output.** A shell result was cut to its last 50 KB and an MCP result to its first 50,000 characters before it was saved, so the rest was gone. Both are now saved whole, up to 20 million characters (above that the note says its middle is cut), and keys are masked in the file as on screen. The log and the message of a command that ran in the background are masked too. A compaction in slices also keeps the end of a long tool result, where errors and test totals stand.
- **A price in a command is no longer taken for an address.** `120.50` in a file, a string or a calculation was read the way the socket layer reads it, as 120.0.0.50, and the command was refused. Short forms now count only where a host stands: a URL, an argument of a network command, a proxy, an option such as `--host=`, a call that connects. Addresses with four parts are checked everywhere, as before.
- **MCP calls to a localhost server no longer lose 2 seconds each.**
- **The context meter counts what came in since the last reply**, so a nearly full window compacts in time instead of failing.
- **Basalt:** a vision tower inside a pack turns vision on; a server that is still loading counts as starting, not as dead; a sent message starts the chosen engine; an earlier failed start no longer hides an engine's own settings.
- **A Git Bash path (`/c/...`) reaches the same file in every file tool.**
- **A long think no longer freezes the window.** `/cron list` marks a job that can never run in this seat. A background shell that died reports an error, not an empty result. A command sent as a prompt ends the host's turn.
- **A spawned seat no longer mails its spawner** about small tool errors it has already worked around.

## [0.34.0] - 2026-12-05

Engines get one-word load and unload, a Basalt pack can carry its own settings, a round that ends after thinking is continued, and a preferred model language. Parallel tool calls arrive behind a flag that is off by default. Nothing here has been checked end to end by the maintainer.

### Added
- **A Basalt pack's own settings.** A `<pack>.launch.json` beside a pack (`{"version": 1, "settings": {...}}`) sets that one model's Basalt options, for example `{"drafter": "mtp"}`, over LiteTUI's computed values; `basalt_extra_settings` still has the last word. A file that exists is used or refused with "nothing was started", never skipped.
- **`/load` and `/unload` drive an engine** (Basalt, Strata, Xolotl, NInfer). `/load` opens the engine's model picker or takes a name, asks the context like `/model`, saves the choice and starts or restarts the engine onto it. `/unload` stops the engine. `/model` alone still only chooses.
- **`/backend` then shows that backend's models**, so a backend and its model are picked in one go; `/model` on its own still overrides.
- **A preferred model language.** Settings > Model language adds one line to the system prompt asking the model to think and answer in that language if it can. A brand-new install asks for it once. The interface stays in English.
- **Parallel tool calls, behind `parallel_tool_calls` (off by default).** With it on, the model is asked to batch independent reads, a round's leading read-only calls run together, provably read-only shell commands (`cat`, `ls`, `rg`, `git status|log|diff|show`, ...) can join them, and a round's shells run side by side through the existing background tasks. Every call still goes through the same authorization, hooks and egress scan.

### Changed
- **A round that stops after its thinking, with no answer and no tool call, is sent a continue** (at most twice), with a line in the transcript saying so. A round cut by the output limit while thinking is asked to carry on.
- **Inkling 2 runs an int8 KV cache by default** when the Basalt KV setting is blank, at any context. fp16 and fp8 stay selectable; other models are unchanged.
- **The slash-command audit:** `/clear` clears the screen and keeps the conversation; `/new` is the only command that starts a new conversation and takes no name (`/agent-new NAME` makes an agent); `/reset` is gone. One `/cron` opens the scheduler; `/keys` opens `/help` with the keys first; one `/subagent` asks its scope. Old names stay typeable.

### Fixed
- **The header shows an engine backend's `/model` pick at once**, with the engine's state, instead of naming the old model until the new one has fully loaded.
- **`/engine start` with a Basalt server already tracked** now points at `/engine restart`, and `/help` names restart and every engine `/engine` drives.
- **A GGUF-converted Basalt pack reads its architecture and trained context from its source keys**, so a 1M-context Qwen4 pack is no longer capped at 262,144 tokens.

## [0.33.0] - 2026-11-28

Inkling's fine thinking numbers wherever a level is picked, no extra model call for card titles, and a bash tool that starts Git's real `bash.exe`. Nothing here has been checked end to end by the maintainer.

### Added
- **Inkling's thinking levels are offered as numbers.** On a server that carries a number (Basalt, llama.cpp), `/think` lists 0 (off), 0.1 to 0.9 and 0.99, each with its preset name, for example `0.7 · medium`. Picking one sends that number; Basalt gets it as hundredths (0.4 goes out as 40). Preset names can still be typed (`/think high`). Other models keep their named levels.
- **The same number rows in Settings and `/modelcfg`.** Settings > Thinking level, Compact thinking level and the per-model override in `/modelcfg` show the grid for those models. The number box stays for a number that is not on the grid.

### Changed
- **A card's title no longer costs a model call.** A card with a `<recap>` keeps that as its title. A card without one is titled from its first line of prose, and a thinking-only card from its first sentence. The side request that used to write titles is gone, on every engine, so it no longer breaks the engine's prompt cache between turns. Titles stored by older builds still show when a conversation is reopened.

### Fixed
- **The thinking scale is read before a model is serving.** With Basalt chosen and nothing started, the header said `think:max` and `/think` listed names. The scale is now read from the chosen pack, and read again after `/model` picks another.
- **A numeric `--thinking-level`, or a number saved for a seat, no longer blocks the launch prompt.** It was compared with the list of level names and always refused.
- **The bash tool and the monitor tool start Git's `usr\bin\bash.exe`**, not the `bin\bash.exe` launcher. On Windows each start of the launcher left one kernel Token object behind until reboot. The child gets the `MSYSTEM` and `PATH` the launcher would have set, so `git`, `curl` and the usual tools resolve as before.
- **A leftover copy of a retired prompt in a seat's folder no longer stops LiteTUI from starting.** After `card-summary.md` left the shipped prompts, a seat that still held a copy failed at startup with "Per-seat override refused: card-summary.md is global-only".

### Removed
- `prompts/card-summary.md` and `scripts/card_summary_live_check.py`, which only the removed side request used.

## [0.32.0] - 2026-11-26

Thinking levels that follow each model's own scale and take a number, an outbound blocklist for tool paths, and Inkling 2 Mini as a Basalt model. Nothing here has been checked end to end by the maintainer.

### Added
- **Thinking levels come from the model's own chat template.** `/think`, the header and Settings list the levels the loaded model accepts and show the number each one sends, for example `high · 0.9` on Inkling 2 Mini. This works on NInfer, llama.cpp and Basalt. A level saved under another model lands on the nearest level this model has, and the header says so.
- **A thinking level can be a number.** `/think 0.5`, the "number…" row in the `/think` picker, the Settings thinking boxes and the per-model override all take one, checked by one rule that says why a number is refused. llama.cpp sends the number as it is; Basalt sends Inkling's as a whole count of hundredths (0.5 goes out as 50); NInfer takes the numbers its template names.
- **An outbound blocklist for tool paths, on by default.** `web_fetch`, MCP server URLs and shell tools refuse addresses in mainland China and the listed Chinese cloud ranges and domains. `/egress` shows the status, tests an address and refreshes the lists; the `egress_allow` setting makes exceptions. Model backends are not affected. Programs that ignore proxy settings are not covered; a firewall script is included for you to read and run yourself.
- **Inkling 2 Mini runs on Basalt.** A Basalt pack is started with the limits its own architecture takes (KV type, context ceiling), and while Basalt holds an Inkling pack `/model` lists that one entry instead of every NInfer Inkling file.
- **NInfer starts Inkling 2 with `--loop-kv last-full`** when the engine lists the option in its `--help`, which lowers VRAM use at long contexts.
- **The base system prompt tells a run to show media through LiteSuite** when LiteSuite is running.

### Fixed
- **`high` on Inkling sends `high` (0.9)** on NInfer. It used to be sent as `xhigh` (0.99).
- **`minimal` reaches Inkling on Basalt as 0.1.** It used to be sent as `low` (0.2).
- **Thinking `off` reaches Inkling's template on every engine**, including llama.cpp, where it was dropped and the model thought at its default.
- **A compaction keeps the chat turn's thinking level in the same place in the request**, so the engine's prompt cache is kept.

## [0.31.0] - 2026-11-21

Faster prefill on NInfer by default, model defaults that need no engine path, Basalt as a managed engine, a context guard, and approval dialogs that keep their buttons on screen. Nothing here has been checked end to end by the maintainer.

### Added
- **NInfer starts with the fast prefill kernel** when the engine lists it in its `--help` (about 7% faster prefill; decode is not faster). Cache flags are passed only when the engine lists them, Inkling gets only a KV type it takes, and concurrency is set per model family.
- **Model defaults** (a model's `.launch.json`) need not name an engine or an executable. The Settings row and `/model` say "model defaults".
- **Basalt is a managed engine**, like Strata, Xolotl and NInfer. Image input is on by default when the pack carries its projector, packs can be listed from a second folder, and `view_image` says why a pack with a projector got no picture.
- **A context guard**: one request never carries the context past your auto-compact percent.
- **llama.cpp defaults**: embedded MTP is on for a GGUF that carries MTP heads, and q8_0 KV cache with flash attention is the default for a model with no KV setting. `ngram-mod` is an opt-in speculative type, and the Load tab has keys for MoE expert placement and the vision projector.
- **A model that can see opens a picture itself**: `read` attaches images, and `tool_search` names the tools already loaded.

### Fixed
- **A compaction round resends its own reply with the reasoning**, as a chat turn does.
- **The PowerShell tool no longer fails a command for an error the command handled.**
- **A system line said before the chat log is attached waits for it** instead of crashing the app.
- **The tool-approval dialog keeps Deny, Allow once and Always allow on screen**, even with a long argument, and opens on Deny so a blind Enter refuses.
- **An engine the window started stays stoppable after `/agent-new`** (Strata, Xolotl, Basalt), and `/agent-new` accepts the model chosen for the next engine start.
- **A tool call cut off at the output limit no longer ends the conversation**; Basalt keeps its full output cap.
- **`--start-server` for a custom server waits until the launch model is loaded.**
- **A settings save from an owned seat is accepted by the sidecar.**
- **Engine startup errors are plain**, and a start that fails the same way is not repeated.

## [0.30.1] - 2026-11-15

Thinking gets a budget with the answer's room on top of it, a model that cannot see can still use `view_image`, and engines started by an earlier session can be stopped. Nothing here has been checked end to end by the maintainer.

### Added
- **Thinking budget on NInfer and Strata.** NInfer takes a "thinking budget (tokens)" setting, sent as `thinking_budget`; Strata and Xolotl send `reasoning_budget_tokens` sized by the think level (xhigh 16,384, high 12,288, medium 8,192, low 4,096, off none). In both, `max_tokens` is the budget plus the normal answer room, so a long think can no longer use up the whole reply.
- **`view_image` for a model that cannot see.** A text-only model gets a text report of the image instead of nothing: size, background, dominant colours per region, the foreground box and its width band by band, in about 50-100 ms. An optional `compare_to` compares two images. Vision models are unchanged, and the tool is offered to every model so the tool list stays the same across `/model` switches.

### Fixed
- **`/engine stop` and `/engine restart` stop an engine an earlier LiteTUI session started** (for example after `/agent-new`), once its pid, creation time and exe match the record.
- **A foreign server on the Strata/Xolotl port no longer passes as Strata.** A server that answers `/health` there but is not Strata (whisper-server on :8080 was the case) is named, with the port to change, instead of being used.
- **The registry record of a NInfer engine that died on its own is cleared**, so LiteSuite's Model Hub and later sessions stop seeing it.

## [0.30.0] - 2026-11-14

The engine starts when you send, `/engine restart` exists, and local engines keep the conversation's prompt cache instead of recomputing it. Nothing here has been checked end to end by the maintainer; the engine-flow changes were tested with stub engines only.

### Added
- **`/engine restart`.** Stops the engine LiteTUI started, then starts it again on the current settings.
- **A send starts the engine.** Sending a message with nothing serving starts the chosen engine and sends once it has loaded, with load-progress lines. A message typed while a start is loading queues behind it (never a second start), and it returns to the input box if the start fails.
- **DSpine drafter recipes.** A DSpine launch recipe names its drafter (`--spec dspine --draft-model`) and is refused before load if the file is missing; a drafter-only `.ninfer` is no longer offered as a model in `/model`. Dflash drafts go up to 15 tokens.
- **Paid Anthropic API-key backend**, with provider keys sealed at rest.

### Changed
- **Local engines keep the prompt cache.** The conversation's prefix cache survives card summaries and side calls, survives a restart of an engine LiteTUI owns, and the router keeps a conversation's slot through side calls. The tool advertisement is frozen per conversation so the prefix stays the same. Strata runs with its conversation cache on and the effort sentence at the end.
- **The start timeout** is a no-new-output window instead of a fixed 180 s wall.
- On llama.cpp builds that removed `--mmap`/`--mlock` (b12078), the settings are written as `--load-mode`.

### Fixed
- **`/engine stop` ends a start that is stalled or busy** (the whole process tree). Strata's unload grace before the kill is 5 s instead of 30 s.
- **A dead engine registration is cleared** silently instead of showing "may still be loading".
- Prefix-cache compaction runs on every local engine with a prefix cache.
- An agent launch waits for a home another process is still creating.
- The slot-save sweep and its size cap touch only LiteTUI's own files.
- Codex mid-turn steering finds its accepted user row again.
- A saved thinking level the default list lacks stays selectable, so `/settings` opens.
- The prompt-progress failure is retried without progress reports when it arrives mid-stream, not only from the call.
- The chat's follow pass no longer folds a card it has not laid out yet.
- A conversation save never writes `subagent_model` on its own.

### Security
- pillow 13.0.0 (PYSEC-2026-4363); opentelemetry-api 1.45.2 (CVE-2026-114603); the fixed anyio, certifi and pygments in `uv.lock`.

## [0.29.1] - 2026-11-08

Compaction on a nearly full window now works on NInfer, and the prefill readout counts the same tokens its percent does.

### Fixed
- **Compaction no longer fails when the window is nearly full.** The 0.29.0 compaction request carries the whole conversation, so at about 95% it was refused as longer than the engine's context ("Compact failed - conversation unchanged"). When the engine itself refuses it, LiteTUI resends the older messages only, rendered exactly as the chat turns were (same first message, tools and reasoning effort) so the engine still restores its prefix: measured on DeepSeek, 128,138 of 129,122 prompt tokens reused, 984 computed, 45 s in total, against 106 s with no reuse.
- **A turn no longer dies when one round of large tool results overflows the window.** Below the 80% threshold, four large reads in one round could push the next request past the engine's context and end the turn with "the prompt is longer than this engine's context". On the engine's refusal LiteTUI now compacts and resumes the same turn. Nothing is estimated; the refusal is the evidence.
- **The prefill readout no longer mixes cached and new tokens.** "prefill 0% - 105k/125k" counted the 105k the engine reused while the percent was of the 20k that was new. It now reads "prefill 0% - 0/20k new - 105k cached" (and the plain "prefill 40% - 8k/20k" when nothing was cached), on turns and on the compaction card.
- **An engine "prompt-progress state" failure no longer loses the request.** NInfer can answer HTTP 500 with "invalid OpenAI Chat prompt-progress state" when it asked for progress reports; LiteTUI resends once without the progress flag and stops asking for it in that session.

## [0.29.0] - 2026-11-08

NInfer gets a speed-preset dropdown and a prefix cache that survives compaction, the `monitor` tool lets a seat be woken by a command or a file, and `studio` reaches every LiteImage feature.

### Added
- **NInfer speed preset (Settings > NInfer).** Fastest (default), Fast, Standard or Recipe: it sets how many of a DeepSeek model's experts stay in pinned RAM and the prefill chunk of the model's launch recipe, with the measured first-token times in the help text. Fastest needs 70 GiB of free RAM at launch and falls back to Fast when it is not free; the choice is logged. Measured on an RTX 5090 with the new engine build: an 83K-token prompt in about 52-70 s, against 405 s before.
- **Two experimental NInfer switches, both off by default:** `--auto-long-anchors` (the engine keeps checkpoints at message boundaries so a compacted conversation resumes from one) and `--derive-session-keys` (a session key per conversation). Each costs a saved model state.
- **`monitor` tool.** A seat watches a command's output or a file's appended lines and is woken by each event: an idle seat at once, a busy one when it finishes its turn.
- **`studio` reaches every LiteImage feature** (Generate, Face Swap, Character Sheet, video upscale and DLSS 5 upscale to an exact size) through LiteImage's bridge. Every LiteImage, Director, LiteSound and LiteModeler job runs with the seat out until it ends, and a local backend frees the seat or refuses by name.
- **NInfer launch recipes** (`<artifact>.launch.json`, `ninferArtifactRoots`): a model that needs its own build and flags names them in a sidecar file; the recipe's `maxContext` beats the global setting. NInfer also offers the thinking levels the served model's template takes.
- **Owner-approved self schedules** and a fail-closed deny floor for owner seats.
- `/resume` into another agent's conversation switches this terminal to it.

### Fixed
- **NInfer's prefix cache is no longer thrown away.** Loading a deferred tool, changing the thinking level, a compaction request with a different system text or tools, and re-snapshotting the store into message 0 each made the server re-read the whole prompt (104-405 s at 25-83K tokens). On NInfer the built-in tools are advertised from the first request, a compaction sends the last turn's exact messages, tools and reasoning effort plus one final message, and message 0 stays byte-identical across a compaction. The first turn after a compaction now starts in 14 s, not 321 s.
- Compaction: retries once at the number a server names for `max_tokens`, makes no prompt-size estimate, and a compacting seat persists to disk and stops instead of carrying on; an owner's STEP 1 turn refused by validation is no longer taken as answered, and a cancelled compaction's handoff commit lands first.
- The context reminder names the real percentage; settings that start an engine are device-wide; a saved seat name is kept and an agent seat never writes its identity into shared settings; ordinary text containing snapshot markers is preserved; user file locks stay outside worktrees.
- The cell-size fallback no longer prints a traceback after every `/quit`; the closed-app guard in a studio wait no longer divides by the poll interval; a failing GPU release never replaces a job's outcome.

## [0.28.0] - 2026-10-24

Agents you can create from inside a window (`/agent-new`), and a run of fixes
for what happens to a seat's model when you switch backends, plus Strata and
Xolotl settings that now say how and when they apply.

### Added
- **`/agent-new NAME`, and `/new NAME`.** Creates the agent home NAME (the same
  home `litetui --create-agent NAME` makes, with this seat's backend, model and
  thinking level) and continues this window as that agent. The window is
  relaunched once the old seat has released its home; the launcher process stays
  as a thin parent, so an engine LiteTUI started (Strata, NInfer) keeps running
  and the new seat attaches to it instead of reloading the model. Refused with a
  reason for a bad or existing name, a turn in flight, a spawned or headless
  seat, or a seat with no model chosen. Plain `/new`, `/clear` and `/reset` are
  unchanged.

### Changed
- **Switching backend clears the seat's model** (`model_selection: unchosen`) and
  says so: `/model` on LM Studio, Codex and the other model-listing backends, and
  "nothing is serving yet; `/engine start`" on NInfer, Strata and Xolotl. The old
  backend's model id means nothing on the new one, and it used to be saved as a
  chosen model there. A backend change also drops launch and `/model` picks made
  on the old backend.
- **Strata, Xolotl and NInfer pick their one served model themselves.** `/model`
  on an engine backend chooses the artifact or config to serve, never a model id,
  so after a reconnect the seat takes the model the engine serves.
- **Saving a setting that applies on the next start closes the dialog.** The chat
  note after Settings closes now names every restart-class setting (Strata and
  Xolotl context length, roots and configs included) and how to apply it:
  `/engine stop`, then `/engine start`.

### Fixed
- Every send on a seat whose saved model its backend does not serve failed with
  "Selected model disagrees with owned agent authority". It now says what is
  true: nothing is serving, and how to start it.
- The first send after a model was published by the app itself (connect
  replacing an unserved saved model) crashed in the launch check with "Launch
  override disagrees with agent settings".
- A seat with no model tried to register presence with `--model None`, stored
  the failure and blocked every later send with "Owned agent registration
  blocked". It is now skipped, not failed, until a model exists.
- Escape and Cancel in Settings no longer call a change that was already saved
  "unsaved".

## [0.27.0] - 2026-10-22

The Xolotl backend for DeepSeek-V4.1, the version in the footer, and a long run
of work on how a seat's role prompt is composed, revised and kept across resume.

### Added
- **The version in the footer.** The footer's lower row shows `v<version>` at its
  right edge, read from `version.py`. It is hidden first when the row is too
  narrow to hold it beside the permission label, the manager toggle and the meters.
- **Lore at seat start.** `.agents` seats get the lore file injected at start and
  after compaction; its path resolves through `lore_file` in
  `~/.liteharness/config.json`.
- **Xolotl backend** (`--backend xolotl`): DeepSeek-V4.1-Flash on one GPU, a
  pinned RAM arena and NVMe, through [Xolotl](https://github.com/Indras-Mirror/Xolotl),
  a Strata fork that serves through Strata's own server (OpenAI `/v1`, Anthropic
  `/v1/messages`). Listed in `/backend`, the Settings engine picker and its own
  Xolotl settings tab; `/model` picks a `strata-<model>.json` in the checkout and
  `/engine start` runs `serve_ds41.py` for it, refusing with the reason when the
  expert arena (`--arena-gib`), the conversation pool and the engine's own share
  will not fit in free RAM, commit or VRAM. The checkout is the `xolotl_root`
  setting, else LiteSuite's `xolotlRoot`. It is the Strata backend with its own
  launcher, settings and reasoning levels (none to max), not a copy.
- **Owner-scoped next-turn prompt overrides**, and per-home launch and live seat
  systems composed from the prompt catalog.

### Changed
- A seat's role revisions are audited before a named resume; a custom role body
  survives a default-only resume, and proved storage prefixes are kept.
- The packaged prompt catalog is pinned independently of install debris, and a
  test enforces parity between the checkout and the tracked catalog.

### Fixed
- A path token the policy cannot resolve is refused instead of crashing the seat.
- A Bash-launched LiteTUI gets its Claude spawner back only with a live
  process-ancestry proof, vendored so it runs in LiteTUI's own venv.
- Studio maps model families to the supported `lst` action.
- Footer keyboard hints are exposed to the sidecar without being treated as secrets.

## [0.26.0] - 2026-10-16

Owner mode, a restart checkpoint that waits for the seat to finish, and a long
run of fixes to how a saved conversation is resumed against its memory store.
On Windows the shell tool is now PowerShell.

### Added
- **Owner mode** (`litetui --owner NAME --memory DIR`): a seat whose long memory
  is a folder it does not own. `DIR` holds `SOUL.md`, `NOW.md` and `DOMAIN.md`;
  they are injected in place of the agent home's memory files on every backend
  (caps 8,000 / 6,000 / the new `owner_domain_cap` setting, default 30,000
  characters), and `NOW.md` and `DOMAIN.md` are writable without a prompt.
  Per launch only: nothing is saved in the agent's settings. One seat per folder
  (`DIR/.owner.lock`; a stale lock is taken over, a live one refuses the second
  launch). A compaction now has the seat rewrite `NOW.md`, checks it changed,
  commits it with `liteharness owner-handoff`, and only then truncates, with one
  retry and a visible `NOW.md was NOT committed` message if it still fails. On
  Codex a manual `/compact` first drives one STEP 1 turn; Codex's own automatic
  compaction cannot be intercepted. Owner mode also reminds you once each time
  the context rises through 70%. Needs `liteharness` installed; see the README.
- **Restart checkpoint.** A restart now waits for the seat: an idle seat stays
  idle, a seat mid-work holds until it reaches a safe boundary, and the same
  seat is compacted after it has written its handoff. The legacy RPC path and
  scoped compaction are covered too. See `Docs/restart-checkpoint.md`.

### Changed
- **PowerShell is the default shell tool on Windows**, with bash as the backup;
  macOS and Linux keep bash alone.
- **Subagent children use the subagent model you configured**, not a model id
  hard-coded in the code. A configured route wins over a legacy child model.
- **Conversation search reads an index snapshot** and never builds the index
  inline, so a lookup cannot time out on a build; refresh is its own detached
  command.

### Fixed
- **A saved conversation resumes only on the memory store it was saved with.**
  A resume that would change the store is refused. Store identity and injection
  receipts are recorded atomically with the prompt, and older launch shapes stay
  readable.
- **The memory-store snapshot survives Ctrl+T, plan mode, `/new` and
  compaction.** It is derived from message 0 instead of a flag nothing reset.
- **An inbox message from the desktop app is shown with its text**, not a blank
  body: the text is read from `payload.text` when there is no top-level `body`,
  and both approval readers share the same extraction.
- **Command policy:** pattern text quoted for a search command is no longer read
  as an owner-launcher launch, awk and sed programs count as launches, an
  escaped quote ends the launcher token, and a PowerShell command that only reads
  no longer trips the two owner-file guards.
- **Owner mode:** a stale lock is taken over under a kernel lease, so two
  launches cannot both win it, and the handoff capability probe ignores existing
  folders.
- **Ownership:** an action on a running seat's own home no longer walks every
  agent home.

## [0.25.1] - 2026-10-10

Every launch now opens an agent home under `.agents`, and conversations saved by
0.25.0 become a read-only archive (see **Changed**). Also a second local engine,
a way to hand small work to a worker seat, and tighter rules about which seat
may change settings. Two new features ship switched off: small-task dispatch and
the permission judge change nothing until configured.

### Added
- **Strata backend** (`--backend strata`): Qwen3.8-Flash-Next on one GPU plus
  system RAM, through [Strata](https://github.com/Niko1221/Strata). `/engine
  start` owns the server the way it does for NInfer and refuses, with the
  reason, when the model will not fit in free RAM, commit or VRAM. The install
  folder is the `strata_root` setting, else the one LiteSuite's Model Hub
  names; installing Strata and downloading models is done in that hub.
- **Small-task dispatch, off by default.** A leader seat can hand a small,
  bounded change to a named worker on a configured route. Nothing happens
  until the device setting `small_task_route` is set (it is `null` by
  default). The route needs an exact model id; aliases such as `haiku`,
  `sonnet`, `opus`, `auto` or `default` are refused. Any of LiteTUI's backends
  can be named. A local engine is used only when that exact model is already
  loaded and no other model is loaded or loading; otherwise the route is
  refused with "Loading needs approval: <reason>" and nothing is launched.
  See `SMALL_TASK_DISPATCH.md`.
- **Permission judge, stage 1, off by default.** The device setting
  `permission_judge` is `null` by default and changes nothing. Set to `count`,
  it writes one log row for every approval the policy asks for, on any route:
  counted (a plain read inside the seat's own folder, from LiteTUI's own bash
  or PowerShell tool on the interactive profile), not eligible, or excluded
  (anything else: another profile, a route that is not the spawner's, no current
  spawner, a tool that is not LiteTUI's own shell tool, a folder not proved, or
  a test run). It authorizes
  nothing and calls no model: every approval is asked exactly as before.
- **`--codex-engine native|http`** and `LITETUI_CODEX_ENGINE` choose the Codex
  loop for one launch; the flag wins over the variable, and nothing is saved.
- **`--mcp-servers all|none|name,name`** chooses which project MCP servers a
  seat gets, and host stdio servers now start lazily (`--mcp-start
  lazy|eager`, default lazy): `tool_search` starts the matching server when it
  is needed. Unknown names warn instead of silently disabling everything. A native
  Codex app-server still starts the servers selected for it when the thread
  opens.
- **Speech through LiteSuite first.** When LiteSuite's voice service answers
  its health check, LiteTUI speaks through it; otherwise its own engine speaks
  as before. Text LiteSuite has accepted is never spoken twice. Setting
  `tts_litesuite_first`, on by default.
- **Claude Haiku 5.5** (`claude-haiku-5-5`) is on the Claude backend's model
  list. The alias `haiku` still resolves to Haiku 4.5 with the bundled CLI;
  choose Haiku 5.5 by its id.
- **User messages fold** like assistant messages, by a click on the border and
  automatically once they scroll offscreen. A queued message has an **X** in its
  border title to cancel it; a message already being delivered says so instead.
- `LITETUI_CAPTURE_TOOL_EVENTS=1`: an off-by-default capture of Codex tool-call
  stream events for diagnosis. It records event type, sequence, call id, tool
  name and argument length only (no argument text, credentials, reasoning or
  output), capped at 1 MiB.
- `tools/merge_gate.py` (source checkout): runs the neighbouring tests on the
  exact tree about to be merged. It merges nothing.

### Changed
- **Upgrading from 0.25.0: storage moved to agent homes under `.agents`.**
  - Conversations saved by 0.25.0 (`.convos/<id>/`) are **not migrated** and
    cannot be continued. They stay on disk as a read-only archive;
    `litetui --convo <old id>` explains how to export one
    (`--export-conversation`), and `/resume` lists agents, not old conversations.
  - Every launch opens an agent home: a plain `litetui` opens `.agents/LiteTUI/`
    by default (your seat name, when set), or `LiteTUI-<8 hex>` when that home
    is busy, and `/resume` picks an agent first.
  - `memory.md`, `soul.md`, `handoff.md` and `memories/` belong to the agent and
    are shared by its conversations, not kept per conversation.
  - The agent's backend, model and thinking level are saved in its home. Resuming
    a conversation no longer restores the ones it was saved with, and a new home
    with no default model asks for `/model` before the first send.
- **A spawned worker seat never loads a local model.** A worker launched as a
  spawn on LM Studio, Strata, a single-model llama.cpp server, or a local
  custom server that reports per-model state, refuses a model request with a
  sentence when that model is not loaded at that moment, instead of loading
  it. This covers every model round of a turn, the thinking probe at launch
  and the tool-summary side call. Spawned thinkers, reviewers and leaders, and
  a person resuming such a conversation by hand, behave as before.
- **Settings files belong to the owner's seat.** The device settings file, each
  conversation's own settings file and each agent's home settings file (any
  `settings.json` under `.agents`) can be written with LiteTUI's tools (write,
  edit, bash, PowerShell) only from the owner's own seat; any other seat is
  refused on every tool profile. Reading them, and saving settings inside the
  app, are unchanged. The vendored `deny_floor.py` gains the matching `name`
  and `under` keywords.
- A small, fixed set of read-only PowerShell JSON reads no longer asks for
  approval on the interactive profile; anything outside that set still asks,
  and the deny floor still runs first.
- `/engine` is available on every machine, so Strata users can start and stop
  their server; off an RTX 5090 its text never names NInfer, and NInfer still
  cannot be selected there.
- The system prompt asks a seat to bring any worktree removal to its leader,
  the human or the orchestrator first, and to ask before creating or linking a
  junction or symlink inside a worktree. This is an instruction, not a code
  guard.
- The package page shows the README as its description.

### Fixed
- **Claude backend:** a first turn no longer fails with "Claude owns native
  turns; legacy model requests/sidecalls are unsupported."
- **Claude backend:** a seat keeps the tier role and cognitive profile it was
  launched with, and its system prompt reaches the SDK through a file. Prompts
  longer than the Windows command-line limit (32,767 characters) no longer
  fail with WinError 206 shown as "Claude Code not found".
- **Codex (OAuth Responses):** tool-call arguments delivered across several
  stream snapshots are reconciled, so a tool no longer fails with "missing
  'path'" and loops. Conflicting snapshots now raise a clear error.
- Tools a seat launches (shell tools and MCP servers) carry that seat's own
  owner id, never one inherited from the environment. An HTTP MCP server gets
  it only at the named loopback endpoint, and not on a redirect.
- Two seats starting in the same second no longer lose the catalog lock.
- A hand-launched LiteTUI keeps its seat when registration fails, and shows the
  failure as fixed diagnostics instead of crashing.
- A model chosen before the first turn no longer fails with "Selected model
  disagrees with owned agent authority".
- The approval notice names who is asked and the effective deadline, instead
  of "no frozen escalation recipient. Request remains gated."
- Skills come from the newest plugin version in the skill cache, not an older
  one.
- Sidecar: the parent answers a `jobs_request` with its current jobs, an
  unknown command is refused instead of being applied as a settings change,
  and sidecar open and close run one at a time per owner.
- Settings and modal inputs keep a steady cursor on hosted seats.

## [0.25.0] — 2026-10-04

### Added
- Native Codex steering and Claude delivery persistence retain uncertain inputs
  rather than retrying external effects blindly.
- Seat authority, fleet-floor enforcement, and scoped worktree output checks.

### Changed
- Vendored deny-floor and fleet-policy modules match the canonical LiteHarness
  0.4.4 release. Goal origins emit owner-neutral labels, with read compatibility
  for existing conversation ledgers.
- Conversation search follows the configured LiteTUI data root.
- This is a source/build release; live host and human acceptance remain separate.

### Changed
- **Splash tagline** is "a self-evolving, open-source TUI in pure Python", not
  "local-only coding agent": it now runs local, Codex OAuth and free cloud
  models (Owner, liteask a-b848bb60: "pure python opensource self-evolving TUI").

## [0.24.0] — 2026-09-18

NInfer becomes a first-class engine LiteTUI can own, and the TUI grows the two
controls Ryan kept reaching for: a pause button and a stop button.

### Added
- **`/engine start | stop | status | lanes N`** — LiteTUI starts and stops
  ninfer-serve itself (Ryan: "LiteTUI may start it"), adopts it into a
  KILL_ON_JOB_CLOSE job so the engine dies with the app even when the app is
  force-killed, registers the port for LiteSuite's Model Hub, and reads the
  running engine's `--max-concurrency` back from the process table for
  `/engine status` — the argv, never the setting.
- **`ninfer_max_concurrency`** (1..8) passed as `--max-concurrency`; lanes share
  the `--max-context` KV pool, so they cost no VRAM and divide context under
  load. Measured on the 35B-A3B: one lane serialises a second request (220 ms
  queue), four lanes admit four at once.
- **NInfer is 5090-only.** `nvidia-smi` decides — absent means no NVIDIA driver,
  so not a 5090, cleanly. Off a 5090 nothing NInfer is shown: no `/engine`, no
  backend row, no settings tab; a copied `backend: ninfer` boots LM Studio.
- **NInfer settings tab** beside Model in `/settings`, only on a 5090.
- **`/pause`** and a footer ⏸ button: the whole agent loop holds before its next
  model round; ▶ resumes.
- **✕ stop** under every row of the background-tasks panel.
- **`/model` on NInfer picks the artifact** (the model IS the file).
- `convo_search`: ranked cross-conversation search over `.convos` (FTS5).

### Fixed
- **tok/s under speculative decoding**: one SSE delta carries 1–4 accepted
  tokens, so the live rate and the thinking header counted deltas (~55) while
  the server said 152. Live count is `max(deltas, chars/4)`; headers settle on
  the server's count.
- Every finished card gets its summary line, not only the turn's last; thinking-
  only cards read `thinking: <first sentence>`; the card header names the model.
- A saved backend setting reaches the backend, not just settings.json; a refused
  `/engine start` leaves a record and never promises a start it then refuses.
- The engine's own error reason survives the client; a refused image stops
  poisoning the thread; a message bigger than the window is refused before
  sending; the context meter moves when a compaction shrinks the conversation.
- Five TUI-surface defects from one morning (error text, backend switch,
  user-bubble height, autoscroll re-lock, empty-state hint routing).
- `codex` native engine: history restart, cache parity, packaged hooks — the
  probes under `scripts/` document each.

### Changed
- `/backend` and the Engine select list only the backends this box can run.
- Every backend names itself in the header instead of one naming the rest.

## [0.23.1] — 2026-09-16

The harness is back in the driver's seat. 0.23.0 shipped the official Codex
app-server as the ONLY codex path, which meant Codex's engine — not LiteTUI's —
owned tools, the agent loop, compaction and conversation history. Ryan: "all the
good parts of the caching without losing our harness."

### Changed
- **`codex_native_engine` (Settings → Engine), default OFF.** Off, Codex runs
  through LiteTUI's own loop over the Responses API: our tools, our compaction,
  our conversations, `prompt_cache_key` on every request, cached-token
  accounting in the usage record. On, the official app-server owns the loop
  exactly as 0.23.0 did. Applies on /reconnect. Nothing from 0.23.0 is removed.
- Settings ownership labels ("Managed by the official Codex engine") and the
  "agent loop: managed by …" banner follow the engine actually in use, not the
  backend name.

The native Codex path. 0.22.x could drive Codex through the CLI; this release
makes the official app-server a first-class transport rather than a second-best
one, and most of the work is the unglamorous half — the counters, the history,
the question lifecycle and the tool contract that the CLI path already had and
the native path quietly did not.

### Added
- Async human questions survive turn completion, carry their origin through
  shared RPC events, and their saved state reaches conversation exports.
- Conversation exports retain embedded images and native activity.
- Native history refreshes when a conversation is reopened, and saved display
  traces reconcile on resume.
- Provider-owned operations appear in shared task views.
- Queued input steering with durable acceptance tracking.
- Structured LiteGUI management and shared ownership in the runtime.

### Fixed
- **tok/s on the native path, which never had any.** A counter reset now
  rebaselines the meter instead of blinding it, and usage publishes
  independently of context changes.
- Native thread history hydrates every page; recovery keeps partial history and
  reader state instead of discarding both.
- Tool registration is gated and fingerprinted, schema drift is refused before
  host execution, and unknown native tools are rejected outright.
- Compaction validates native identity first; tool events and the compaction
  lifecycle are unified; cancellation latches scope to the new operation.
- Delivery recovery no longer retries itself or crosses conversation switches.
- MCP binary payloads stay out of display traces.
- Hook failure verdicts survive Windows shells; native-supported denial is used
  when hook policy is unavailable.
- Background shells stop before process attachment, and process ownership
  survives shell promotion.

### Notes
Verified in part. Live carry-forward was observed (output 10 cumulative / 5 per
turn; cached 41728 cumulative / 29184 per turn) and per-turn `completion_tokens`
was confirmed against production `NativeUsage`, which is rebuilt per turn from
prior metadata. **Real reconnect and real compaction are untested**, the counter
reset proof is synthetic, and the native rate has not been compared against the
CLI rate. The scoped regression run was 419 pass / 7 fail; those 7 failures are
unchanged relative to d798a6e but were **not** proven pre-existing on main.

## [0.22.2] — 2026-09-01

Rendering hotfix: legacy consoles get a coherent scheme instead of broken
truecolor.

### Fixed

- **Legacy conhost renders the console's own palette.** In a plain Windows
  console (conhost — no Windows Terminal), truecolor output quantized into
  bright 16-color bands around the header and composer. Both launchers now
  probe the console at startup (`wants_ansi_fallback()`) and run Textual with
  `ansi_color=True` when VT/truecolor is unavailable, so the UI adopts the
  console's ANSI palette. Windows Terminal and ConPTY panes are unchanged.
- `LiteTUI.__init__` forwards keyword arguments to `textual.App` instead of
  swallowing them.

## [0.22.1] — 2026-09-01

Hotfix release: the wheel actually launches from PyPI, and errors speak
plain words.

### Fixed

- **The wheel ships its data (T135).** First launch from a PyPI install
  crashed at import time: `schemas/*.json` and `prompts/*.md` lived
  outside the package and were never packaged. Both trees now live inside
  `litetui/`, are declared in `[tool.setuptools.package-data]` and
  MANIFEST.in, and resolve via `importlib.resources` (with a legacy
  fallback for repo runs). A new CI gate (`tools/wheel_import_gate.py`)
  builds the wheel, verifies it contains every schema and prompt on disk,
  installs it into a scratch venv, and imports plus loads everything
  there — so this class of breakage fails in CI, not at someone's first
  launch.
- **Errors speak plain words (T137).** Every user-facing error line that
  used to carry a URL, a WinError code, or an exception repr now says what
  seems wrong and what to do — LM Studio closing mid-turn reads "LM Studio
  Seems Closed. Switch Backends Or Start LM Studio." The raw detail (host
  tried, full traceback, spawned-server log tails) goes to a NEW second
  sink, `.logs/runtime-errors.log` beside `runtime.jsonl`, via
  `runtime_log.record_error(...)`. The metadata sanitizer has always
  rejected raw text, so until now that detail went nowhere. Sites: backend
  connect / no-models / context-length / turn-open / mid-stream /
  compact-fail / settings-save / resume / harness seat (app.py), every
  BackendError message at source (llm_backend.py), listen server
  spawn/exit/inference, studio not-running, glassbox bind.

### Changed

- **Splash tagline** is "local-only coding agent", not "local-first chat"
  (T136).

## [0.22.0] — 2026-08-31

First published release (PyPI).

### Added

- **Dual-backend model control.** Two engines behind one seam
  (`src/llm_backend.py`): LM Studio desktop (control plane moved from the
  `lms load` shell-out to the official `lmstudio` SDK — load with context
  length, and for the first time UNLOAD) and **our own `llama-server` in
  router mode** — one process, a generated `--models-preset` ini covering
  every chat GGUF on the box (LiteSuite's install, LM Studio's dirs, the HF
  cache, custom roots; deduplicated; voice/embedding ggufs filtered by the
  file's own `general.architecture` header, never by name). Attaches to
  LiteSuite's server on :8088 when healthy, else spawns its own on :7470
  (detached, console-safe, log file, killed with the app). Boot loads
  NOTHING on either engine; `--models-max 2` guards VRAM.
- **`/backend`** (switch engines mid-conversation — history survives),
  **`/load`**, **`/unload`**, and **`/modelcfg`** — a per-model
  Info/Load/Inference screen with LM Studio panel parity: ctx, GPU offload,
  threads, batches, parallel slots, flash-attn, KV quantization, mlock/mmap,
  RoPE, seed, draft-model speculative decoding, vision mmproj, chat
  template, per-model sampling overrides layered over the global /settings,
  structured output (JSON schema), and named presets. Controls an engine
  cannot drive render greyed with the reason — never silently absent, never
  fake. A one-time engine picker runs at first boot when both engines are
  detected.
- The studio tool's seat suspend/resume now routes through the active
  backend (llama router natively; an attached server refuses honestly), so
  GPU generations free the right VRAM on either engine.
- **grep + edit tools** (`25e7262`) — ripgrep-via-argv search and guarded exact-byte edits. _draft · Ryan-copy pending_
- **listen tool** (`20aa2e4`) — audio perception via local Qwen2-Audio, one seat-swap per listen (banked from EvenCurve). _draft · Ryan-copy pending_

### Changed

- **The theme palette is now independent of LiteSuite's**, by Ryan's ruling
  2026-08-28: *let them diverge*. Every preset began as a token-for-token port
  of LiteSuite's `themes.ts`, and that port is now a historical fact rather
  than a live dependency — the values are frozen, and an upstream theme edit
  is no longer a defect here. The cross-repo drift gate that enforced the old
  contract is deleted; `themes.py`'s header carries the new one, including the
  divergence that occasioned it (`matrix.panel` #0D0208 here vs #04170A
  upstream, LiteSuite `cb071ea4`). Do not re-sync.

### Fixed

- **studio image-tool extension** (`6b207e3`) — full image-param passthrough (width/height/steps/guidance/negative_prompt/seed/sampler/batch/img2img) with guidance pinned to LiteImage's 3.5; banked together with its stale-test fix. _draft · Ryan-copy pending_
- Setting top_k, min_p, or repeat_penalty in /settings would have crashed
  every request: the OpenAI client's `create()` has typed params and no
  `**kwargs`, and the sampling dict was passed at the top level. Non-native
  sampling fields now ride `extra_body`.
- **The test suite could read and write the developer's own `settings.json`.**
  `conftest.py`'s `_never_write_the_live_settings` is a pytest autouse fixture,
  so it never reached the 13 script-style test files, which run as bare
  `python tests/x.py` — the same 13 `pytest -q` cannot collect, so CI never saw
  the consequence either. Four of those boot a real app and so loaded the live
  file; `test_settings_live.py` drives `/settings` through it, which is the
  exact route that once reset `tool_iterations` 100 → 48. All four now redirect
  settings to a sandbox and **assert the redirect took**, via the new
  `tests/_script_guard.py`. Evidence: the live file's md5 is unchanged across a
  full `run_all.py` run.
- The `dialog_style: "sidebar"` path — the shipped dialog mode — had no passing
  test. Two files asserted the modal path while reading whatever the developer
  happened to be running, so the suite went red on a correct build. Both now
  pin the configuration they test.
- `README.md` told new users to run `python test_convos.py`, a path that has not
  existed since the runtime moved under `src/` (`ca6fef9`), and never mentioned
  the llama.cpp backend at all.

## [0.21.0] — 2026-08-21

### Changed

- **The plugin split.** app.py went from 5,914 lines to ~4,300 by becoming a
  HOST: every capability now ships as a plugin in `src/plugins/` — the four
  floor tools (critical: their absence aborts boot), view_image, pccontrol,
  chrome, ask_user_question, studio, skills, harness, MCP (as an args-only
  dynamic provider — unifying the registries must not widen MCP's reach),
  themes, mark, misc, conversation lifecycle, model switching, help,
  settings UI, and the whole scheduler (calendar screens moved whole).
  The substrate (`plugins/__init__.py`) enforces one-owner-per-fact at load
  time: duplicate tool names, command tokens (aliases included), and
  prompt-order slots are refused, never shadowed. Per-instance registries —
  the suite builds many apps per process and they share nothing.
- **The palette derives.** LiteTUICommands rows come FROM the command
  registry (plus two explicit escape hatches); the hand-written second
  table — the drift class a source-grep test existed to police — is gone.
  The old drift gate was proven tautological by mutation and rebuilt to
  test what can still fail: derivation completeness and the one embedded
  command string nothing else exercised.
- **One home for path anchors** (`paths.py`, module-imported everywhere —
  a from-import copies the binding, which is how a live-store guard patches
  one home while code reads another) and for the shared formatter
  (`fmt.py`), the picker modal (`picker.py`), and THINKING_LEVELS
  (settings.py).

### Added

- **`/plugins`** — every plugin with its true status (active / disabled /
  failed: reason), host-registered so the readout cannot be disabled away
  with a plugin. **`settings.plugins_disabled`** skips non-critical plugins
  at boot (mirrors `mcp_disabled_servers`; hand-edited in settings.json for
  now — a per-plugin checkbox UI is a named descope).
- **Permanent gates:** the dogfood test (real capabilities counted AS
  plugins, by owner) and the re-accretion guard (app.py may import the
  substrate, never a plugin module — the road back to monolith fails CI).
  The ttyguard envelope sweep now recurses into `src/plugins/`, proven by
  a planted violation before any plugin file existed.

### Fixed

- `/mark` had a latent crash (`tempfile` import swept out with a moved
  block) — caught by a negative control that ran an enabled plugin's
  command for real; and the ask_user_question script test was found leaning
  on the old set_app global's construction-order accident — each section
  now wires its own app, which is the per-instance registry's argument
  made flesh.

## [0.20.0] — 2026-08-21

### Added

- **Glass-box compaction.** Every CLI treats compaction as a spinner and a
  prayer; LiteTUI now renders the whole act, live, in the same grammar as a
  normal turn — a `CompactionCard` marked with the warning hue, carrying:
  the plan (N messages → summary, keeping K verbatim), the EXACT compaction
  prompt in a collapsed fold, the model's thinking as a real ThinkingBlock,
  every store write as a real ToolMessage (the most interesting part of a
  compaction is the model deciding what is durable — previously invisible),
  the summary STREAMING into a markdown body, and a ledger
  (messages/chars before → after, persisted files). Autocompacts are
  marked `· automatic`. Failures are written ON the card, not swallowed.
- The compaction request itself now streams (`stream: True`) — the card's
  progress is the stream, not a fabricated percentage.
- `FoldBlock`: a generic collapsible for static payloads (ThinkingBlock's
  shape minus the timer, collapsed by default).

### Fixed

- `ThinkingBlock.reset_header` no longer dies when a fast stream ends the
  trace before the block's children compose (a pre-compose reset is a true
  no-op — caught by the render pass, not the tests).
- The compaction card is awaited onto the chat log before the stream is
  consumed — the first chunk can arrive before compose() runs.


## [0.19.0] — 2026-08-21

### Added

- **The seat suspends itself for generation** (`src/seat_guard.py`). The
  agent IS a ~29 GB resident in LM Studio, and the generation it orders
  needs that VRAM — loading beside it near-OOMed the workstation once.
  On `generate` actions the studio tool now: records the seat's live load
  config from `lms ps --json` (identifier, context, parallel), refuses if
  the model is not idle or has queued requests (parallel=4 means OTHER
  seats may be mid-stream), unloads, runs the generation TO COMPLETION
  (sound's async job is polled inside the call — the poller is the thing
  that got unloaded), then reloads at the exact recorded config.
- Safe because an LM Studio model is only busy DURING a completion: tool
  execution happens between completions, while the turn waits. The
  conversation lives in LiteTUI, not the model — what cannot survive is
  the KV cache, so the first reply after a resume re-ingests the prompt
  once. The spec says so, and the tool's result reminds the model to
  expect (and explain) the slow first token.
- Resume is the load-bearing arm: it runs in a `finally` whatever the
  generation did, retries, verifies the loaded context MATCHES the record
  (the JIT-default trap loads at the wrong window), never re-arms a TTL
  the human didn't choose, and on persistent failure leaves
  `suspended_seat.json` plus the exact `lms load` command in the
  transcript — because the model that would normally read the error is
  the thing that is missing.
- Lookup actions (status, job, gallery, models, config) never touch the
  seat. No seat injected, or seat not resident: generation runs plainly.


## [0.18.0] — 2026-08-21

### Added

- **The `studio` tool: local generation from the chat.** One tool, three
  local apps — `image` (LiteImage REST, :7426), `sound` (LiteSound REST,
  :7427, async job flow), `model` (LiteModeler via the `lst` CLI —
  prompt-to-3D). No API keys, no cloud; the machine's own GPU does the work.
  The spec description carries the working knowledge the model needs — the
  async job_id/poll contract, that the apps must be RUNNING, and to tell the
  human rather than retry blind. Offered unconditionally: availability is
  runtime state, and the tool reports its own precondition in one honest
  sentence.
- End-user correctness by construction: image/sound address PORTS (env
  overridable), so an installed app and a dev checkout are indistinguishable;
  model delegates to litesuite-tools, the single owner of find-the-CLI
  (companions: LiteSuite `1f8e16ee` — installed-copy probing +
  Electron-as-node + 17 vendored handlers that a blanket gitignore had
  silently untracked; LiteModeler `cade477` — the installer now ships the
  CLI).

### Fixed

- The `lst` spawn initially bypassed the ttyguard envelope — caught by the
  envelope sweep in test_ttyguard.py, the gate built for exactly that. Routed
  through `ttyguard.run`.


## [0.17.0] — 2026-08-21

### Added

- **The command palette knows the app.** Ctrl+P carried Textual's five stock
  commands and none of LiteTUI's — 90% of the features were undiscoverable
  from it. A `LiteTUICommands` provider now serves fifteen rows (calendar,
  new scheduled job, scheduled jobs, settings, model switch, thinking level,
  new/list conversations, compact, skills, mark the screen, tool toggle,
  clear screen, reconnect, help), each routed through the SAME
  `_handle_command` the keyboard uses, so the palette cannot grow behaviour
  of its own. A drift gate walks the table against the dispatcher source: a
  renamed command breaks a test, not a palette row.
- **The working directory is in the header** (home shown as `~`).

### Fixed

- **The header's tool count was a hardcoded literal.** `tools:4` was written
  when there were exactly four tools and stayed 4 while view_image, chrome,
  pccontrol, ask_user_question, skill, harness and the MCP set arrived. The
  count now derives from `_all_tools()` — the list the model is actually
  offered — and repaints when the harness tool joins at seat registration
  (the one tool that arrives late).
- The gate for the old literal matches the assignment, not the string: the
  comment retracting `tools:4` quotes it, and a bare grep would flag the
  retraction as the defect.


## [0.16.0] — 2026-08-21

### Added

- **A human schedule builder in the job editor.** A pattern dropdown (every
  day / weekdays / weekends / weekly / monthly / yearly / every N minutes /
  every N hours) with number tickers and selects — `−`/`+` buttons, arrow
  keys, direct typing, midnight wrap. The raw cron field became the **Custom**
  preset: still there, prefilled with whatever the builder built, so the form
  quietly teaches cron. The generated string and its live next-fire stay
  visible on every change.
- The builder is **presentation only**: it writes into the same input the
  save path has always read. The store, the tick loop, `/cron add` and the
  calendar are untouched.
- `recognize()` is a **proven inverse** of `build()` — 205 pure tests sweep
  every preset × edge params both ways — so opening an existing job populates
  the widgets from its string, and anything the builder does not fully
  understand (dow lists, dom+dow combinations, stepped minutes with fixed
  hours) opens honestly as Custom rather than being guessed at. The
  calendar's create-from-day prefill now opens as a legible "every year on
  August 15 at 09:00".
- `NumberTicker` (src/ticker.py): a reusable terminal spinner — typing and
  ticking both first-class, display normalised on blur, never mid-keystroke.

### Fixed

- Textual's `Select` echoes its initial value as a `Changed` during mount;
  treating the echo as a user action rewrote an untouched `@daily` to
  `0 0 * * *` on save. Guarded by VALUE, not timing: an event carrying the
  value already held is definitionally not a change. Untouched jobs now keep
  their exact string, aliases included.


## [0.15.1] — 2026-08-21

### Fixed

- **The day popup and job editor docked to the top-left** instead of
  centering. The house centering rule is one CSS selector list, and the three
  calendar screens were never added to it — CalendarScreen hid the defect by
  being 96%×92%, where docked and centred look identical. New gate:
  `test_modal_centering.py` asserts the POSITION of every modal box (equal
  gaps both axes, in a live app), so the next screen that forgets to join the
  selector fails a test instead of a screenshot.


## [0.15.0] — 2026-08-21

### Added

- **The calendar is clickable.** Every day cell opens a popup of that day's
  jobs; each job opens an editor; every day carries a create row, so an empty
  day is an invitation rather than a dead end. Side-pane jobs are clickable
  too. Full keyboard equivalents: arrows/enter in the popup, `n` for new,
  enter-in-any-field saves the form, escape cancels.
- **Job editor** with a live schedule preview: the next real fire of what is
  typed (including the "next year" a passed date resolves to), the per-day
  fire count, and — when it does not parse — the exact field that is wrong.
  Save refuses an empty prompt or a broken schedule with the reason visible.
  Delete takes two clicks, and the Button's own pressed-effect debounce means
  a hardware double-click cannot blow through both stages.
- Mechanism: a **hit-map built beside the paint** — the loop that emits each
  grid line appends one map entry, so the map cannot drift from the drawing.
  Verified by a triangle test (map says (x,y) → paint shows the digits at
  (x,y) → a real click there opens the day) and a negative control: a map
  shifted one line fails both legs.

### Fixed

- The day popup sorted by time alone, so a DISABLED 00:00 job outsorted every
  working one and Enter edited a job that will not fire. It now ranks what
  WILL happen: running jobs in time order, then disabled, then broken. The
  ordering test's fixture had no disabled job and could not see this — the
  render did.


## [0.14.0] — 2026-08-21

### Added

- **Cron jobs and a scheduler** (`/cron`). A scheduled prompt is an input
  nobody typed, so it rides the same held-then-flushed path as inbox mail
  rather than a second delivery route. Standard 5-field cron plus `@daily`
  and friends; `add`, `list`, `rm`, `on`, `off`, `run`.
  - Jobs fire **only while LiteTUI is open**. There is no OS-level
    registration; the store is plain JSON so a headless runner could consume
    it later.
  - A slot missed while the app was closed does **not** fire late. Waking to a
    burst of overdue prompts is worse than missing them: the burst arrives with
    nothing marking it as late and gets answered as though it were now.
  - The cron worker has its **own** worker group. In `chat` every tick would
    cancel the turn in flight — the trap autocompact fell into.
- **A month calendar** (`/calendar`, `/cal`) in the style of
  [calcure](https://github.com/anufrievroman/calcure), which is curses-based
  and therefore Linux/macOS only. This is a rebuild of the look in Textual, so
  it runs on Windows: calcure's icons and semantic colours, its cell maths
  (pane ÷ 7 wide, six week rows, height ÷ 6 tall), resolved through the active
  theme instead of fixed ANSI indices.
  - Day names fall back to `MON`/`TUE` when the cell is too narrow for the
    full word — truncating gives `WEDNE` and `THURS`, which are not words.
  - A day with more jobs than fit says `+n more` instead of dropping them. A
    calendar that hides an entry tells you the day is free.

### Fixed

- **`pytest` collected ZERO tests for the whole repository.** One test file
  ended in a bare `asyncio.run(main())` at module level, so the collector
  imported it, ran it, and took a `SystemExit`; 13 of 47 files were in that
  state. Nothing noticed because the scripts were all *passing* — they run
  standalone and exit 0, so the signal everyone looked at was green and the
  entry point nobody typed was dead. `conftest` now derives `collect_ignore`
  from whether a file defines `def test_`, and `test_collector_integrity.py`
  fails if a collected file ever runs itself on import.
  - Suite: **no tests collected → 393 passing.**
- A day's `+n more` counted against the times *fetched* rather than the one
  *displayed*, so a job firing 48 times a day read `+46` while 47 were unshown.
  The test asserted the wrong value too, which is why it survived until the
  render was looked at.


_(nothing yet)_

## [0.13.0] — 2026-08-21

### Added
- **/mark — a manual human screen-marker channel.** The marker overlay grew
  an interactive mode: a draggable ring with send/cancel buttons riding
  under it. Drag it onto the thing, click send — the overlay captures that
  monitor WITH THE RING STILL IN THE SHOT (the ring is the highlight; only
  the buttons hide), writes an atomic JSON handoff with both absolute and
  monitor-local coordinates, and LiteTUI ships screenshot + coords to the
  model as a user turn. Mid-turn it queues like inbox mail instead of
  cancelling the turn; the wait runs in its own worker group for the same
  reason. The agent-facing timed click-through marker is untouched.
  Live-drilled end to end: the reported center matched the optically
  measured ring position within one pixel, and the drill caught a real bug
  inspection missed — PowerShell writes JSON with a BOM.

## [0.12.0] — 2026-08-21

### Added
- **A terminal color picker in the theme creator** ("hex isn't enough").
  Saturation/value field with half-block doubled resolution, hue bar, the
  current theme's tokens as clickable presets, live swatch, arrow-key
  nudging — and the hex box stays as an editable escape hatch whose typed
  value wins on Enter. Every geometry mapping (click→cell→color) is pure
  and round-trips per cell, because a picker that returns a slightly
  different color than the one under the cursor lies with confidence.

### Changed
- **The runtime moved to `src/`** — run.bat stays in the root. Data
  (.convos, settings.json, skills/, systemprompt.md) stays at the repo
  root; all seven path anchors were re-based and proven by resolution.

## [0.11.0] — 2026-08-21

### Added
- **A custom theme creator, in a new Themes settings tab.** Ten token fields
  (6 accent/semantic + 4 surface/text — the full schema in
  themes.THEME_TOKENS), prefilled from the CURRENT theme so you start from
  the nearest neighbour and nudge. Name + Ctrl+S validates every hex
  (naming the bad field in the error), creates the theme, SELECTS it, and
  persists it to settings.json. An existing custom name is overwritten — the
  creator is the editor. Corrupt hand-edits cost one theme at boot, loudly,
  never the app.
- **The theme picker moved to the Themes tab** (with the creator); the
  command palette's ctrl+p quick-select stays.

### Fixed
- **Dict settings fields survive the round-trip.** settings._coerce's str()
  fallback turned a loaded {} into the STRING "{}" — caught by the existing
  round-trip contract test the moment custom_themes landed. Same
  type-roundtrip class as the known skill_roots comma-string bug, which
  remains open.

## [0.10.0] — 2026-08-21

### Added
- **The SHADES family — ten truly-gray dark themes** (obsidian, graphite,
  onyx, charcoal, gunmetal, slate, smoke, ash, pewter, iron). "It should be
  50 shades of gray" is enforced, not promised: a test bounds the channel
  spread of every core color (surfaces, text, primary, success ≤ 16/255), so
  a colorful value cannot sneak in — it caught two of the author's own on the
  first run. Semantics follow amber-ledger's rule generalized: success is a
  GRAY (healthy is colorless), warning a sand-gray, and only error keeps
  enough desaturated brick to be findable. Nothing neon, no orange, no green.

### Removed
- **Light themes stripped from the picker** (textual-light, catppuccin-latte,
  solarized-light, rose-pine-dawn, atom-one-light, and terminal-relative
  textual-ansi) — unregistered at boot and excluded from settings choices,
  with a guard so a saved light name falls back instead of crashing.

## [0.9.0] — 2026-08-21

### Added
- **Themes: the LiteSuite palette, ported** (`themes.py`) — all 12 presets
  from `LiteSuite/apps/web/src/litesuite/lib/themes.ts`, including **Matrix**
  (phosphor on black) and **Lite Suite** (gold on graphite), registered
  beside Textual's built-ins. The port is generated from the source file and
  a cross-repo test re-extracts and compares every token, so a hand-edited
  hex fails with the field named — "source of truth" as a gate, not a wish.
  Amber Ledger's success color is deliberately NOT green, per its upstream
  design rule, and a test guards the temptation.
- **The theme choice persists.** Picked from the command palette (ctrl+p →
  "Change theme") or the new /settings dropdown; either way it survives a
  restart. Before this the palette's pick silently reset to textual-dark
  every boot — a working control whose effect evaporated.


## [0.8.0] — 2026-08-21

### Added
- **Three modes for what a tool's output costs the conversation, WIRED**
  (`tool_context.py` + `_contextualise_tool_result`) — `off` (raw, the
  baseline), `llm-tool-mask` (observation masking: placeholder naming tool,
  size and sidecar path; no model call), `llm-tool-summ` (a side call
  summarises toward the task; the main conversation never holds the raw even
  once). Both processing modes park the raw under the conversation's own
  `tool-raw/` and the placeholder carries the path, so the model can `read` it
  back — the modes differ only in what reaches context, never in what
  survives. A failed or empty side call degrades to the mask, not to loss.
  Selected in /settings; results under the threshold enter verbatim.
- **Mid-turn message queue with a swappable interrupt chord.** A message sent
  while the agent is mid-turn no longer cancels the turn (that was never a
  feature — it was `@work(exclusive=True)` doing what exclusivity does).
  Default: Enter QUEUES (held, visibly, sent as a real turn when this one
  ends) and ctrl+shift+enter INTERRUPTS (partial kept, your message next).
  One setting swaps the two ends. Inbox mail from other agents queues by the
  same path — measured this week: mail appended mid-turn sat INERT in context
  for four turns while the model's own inbox tool truthfully reported "(no
  new messages)", because this monitor had already claimed it.
- **A tool cancel button** (top-left, beside the palette icon; visible only
  while a bash subprocess is actually running). Kills the process TREE —
  `shell=True` makes cmd.exe the child and the real work its grandchild, so a
  naive kill orphans exactly the thing being cancelled. The turn CARRIES ON:
  the model receives `[cancelled by user after Xs]` plus whatever the tree
  wrote before dying, and can react. Esc still stops the whole turn — two
  different verbs, deliberately. Verified against the process table with a
  negative arm, per Docs/spec-tool-cancel.md.
- **Live elapsed + tok/s on the thinking header** (6647a25) and **a projected
  ETA on the in-flight bubble** (578b436), the latter gated so a KV-cache-hit
  turn can never teach a misleading rate.
- **The seat's fleet id now derives from the conversation id** (0852dab), so
  resuming a conversation keeps its identity instead of minting a stranger
  and leaving a ghost heartbeating at nothing — one conversation produced
  three ids in one evening, and a task dispatched to the id last seen was
  silently never delivered.

### Fixed
- **Auto-compact can now fire INSIDE a turn** (464f72e). Both checks sat at
  the agent loop's `return` statements, so a turn that kept calling tools
  sailed 80 → 84 → 87% without one check; with `tool_iterations: 100` a
  single turn could eat the window. The loop now tests between iterations
  and breaks — it never starts the compaction itself, because `_compact` is
  exclusive in the same worker group and would cancel the loop that called
  it. A failed compaction also no longer retries identically with no backoff.
- **Bash timeouts now kill the process tree** — the old path reported
  `[timed out after Ns]` while the real work kept running detached.
- **Model and user text is never markup-parsed on its way to the screen**
  (885aa7a). Four sites assigned raw strings to `.content`; streamed text
  containing `[key=` matched Textual's tag grammar and killed the turn with
  `Expected markup value`. Most bracket text fails the grammar, which is why
  weeks of bracket-heavy bubbles proved nothing.

---

---

## [0.7.0] — 2026-08-20

Correctness night: two false-failure sources removed and one long-running race
closed.

### Added
- `wake_after_compact` — loop mode resumes the in-flight task after a compaction
  instead of going quiet. (`f5b17f0`)

### Fixed
- **Eight tests reported as failures that had already passed.** The child's
  stdout pipe encoded as cp1252 on Windows, so a red-circle emoji in a label
  raised `UnicodeEncodeError` *after* every check had succeeded. The tests were
  never wrong. (`4aa4f20`)
- **The AskUserQuestion step bar could paint with no active step.** The label's
  `active` class was set only in an async `on_mount`, so a caller checking the
  moment the screen was pushed saw it missing — 2 pass / 4 fail over six runs.
  Now set at compose time, matching what the body already did. 8/8 after.
  (`140b440`)

---

## [0.6.0] — 2026-08-20

Context accounting and seat identity stop lying.

### Fixed
- A stale context window persisted for the whole session, and auto-compact
  stopped firing entirely once the re-read was wired into one of three loop
  exits. (`15df95d`)
- The context length set in settings was never applied on a model switch.
  (`9917585`)
- **A resumed prompt told the model it was a seat that no longer exists.** The
  agent id is minted per process; the fleet-identity sentence is written into
  the system message after registration, so a resumed conversation replayed a
  dead process's id — and the same prompt tells the model to answer mail as
  that id. (`f75fd45`)

### Added
- Chrome relay owns its own lifecycle (`start`/`stop`/`status`), gains
  `write_text`, and a constant left pointing at a pre-move path is repointed.
  (`9c112ba`)

---

## [0.5.0] — 2026-08-20

Resume, skills discovery, and a test suite that could survive its own repo.

### Added
- `/skills` makes discovery visible; scanning several libraries takes the
  catalogue from 1 to 77, and 13% of them stopped arriving unlabelled —
  `description: >-` block scalars were being read as the value. (`c4c8713`, `a70f398`)
- Resume shows the conversation uuid and its owning seat. (`55001fa`)
- The footer shows context percent, and every field is hideable. (`68909f3`)
- A test runner that knows pytest-style from script-style files — the two
  cannot be run the same way, and running one as the other reports failure on
  working code. (`e8e6502`)

### Fixed
- **Never load model weights as a side effect.** Connecting was loading a saved
  preference's weights on every boot. Conversations are created lazily.
  (`8df2b9e`)
- **HEAD did not contain the app.** `tools/` and `ask_user_question.py` were in
  zero commits while the code needing them was committed — a fresh clone lost
  both. (`cda355b`)
- The tools/ move silently unregistered pccontrol and chrome; the existence
  gate was working perfectly against a pre-move constant. (`f35d332`)
- **The test suite was evicting the running app from the fleet.** Registration
  passed `--takeover`, which does not spare a live holder. (`a1e8686`)
- The seat now heartbeats — a live pid was not enough to stay on the roster.
  (`321f631`)

---

## [0.4.0] — 2026-08-20

Settings become real.

### Added
- `/settings` panel, auto-compact, `/clear-screen`. (`ab7ae6b`)
- Tabs, one per section, each scrolling independently. (`b41498c`)
- Tests that drive `/settings` and `/clear-screen` through a real app.
  (`229ceff`)

### Fixed
- **10 of 30 controls were dead** — wired, then guarded so they cannot silently
  die again. (`e4b235d`)
- The panel was docked top-left instead of centred. (`a51e7e2`)
- A new thinking block now jumps the log to the bottom. (`2435dc1`)

---

## [0.3.0] — 2026-08-19

Tools, and an envelope with no bypass.

### Added
- `view_image` — and it deliberately does not return the image. (`6b781ed`)
- `pccontrol` and `chrome` as verbs; the wrappers exist for the traps.
  (`b33109e`)
- ttyguard phase 2 — the child-process envelope now has no bypass, and the scan
  is green. (`ee87616`)

### Fixed
- One system turn, not two — qwen/qwen3.8-27b rejects the second. (`04fe623`)

---

## [0.2.0] — 2026-08-19

The fleet seat becomes a participant rather than a listener.

### Added
- **The agent gets the fleet verbs.** It could receive mail but not answer.
  (`3fdbc15`)
- The footer carries the seat's fleet identity. (`e86e7af`)
- tok/s in the footer. (`f743dc6`)
- ttyguard phase 1 — one envelope for every child process. (`f5779bc`)

### Fixed
- The seat reclaims its own name across restarts and reports the real one.
  (`2051d7f`)
- The seat passes its own pid, so the fleet can tell it from a corpse.
  (`1ec2aa2`)
- Terminal escapes stripped from tool results; mouse modes re-asserted.
  (`a482737`)
- Autoscroll follows the stream; thinking-off no-ops became visible.
  (`747ea2d`)
- `Seat.send` no longer passes `--priority`; this CLI has no such flag.
  (`94e59a1`)

---

## [0.1.0] — 2026-08-18

First commit 2026-08-18 23:42.

### Added
- **LiteTUI** — a local-LLM TUI harness with per-conversation memory.
  (`7046082`)
- MCP servers, skills, a harness seat, and an end to re-injecting the store.
  (`c919214`)
- Clickable modals for `/model`, `/help` and the stop dialog. (`ee5c544`)

### Fixed
- Branded as LiteTUI, and Ctrl+V / Ctrl+X actually reach the app. (`bbb967e`)
