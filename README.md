# Nova

A voice-only sci-fi AI companion. Tap or hold **Space**, talk, and Nova answers
out loud while a reactive orb shows her listening, thinking and speaking.

- Ears: faster-whisper (`small`, CPU)
- Brain: switchable (see Brains): Claude via the Claude Code CLI login (`claude -p`), or a local
  uncensored model on llama.cpp through llama-swap (Qwen 3.5 9B abliterated)
- Voice: Kokoro-82M (`af_heart` English, `ff_siwis` French)
- Face: Quickshell overlay (`face/`): a GPU shader orb on a Wayland layer surface, full screen or a
  floating mini orb; the old web page (`web/`) still works in a browser at http://127.0.0.1:8765

## Run
    ./run.sh

Controls:
- `SUPER + A`: open Nova, then switch between full screen and the mini orb (top right)
- Talking works the same on every talk key (Space, the mini orb, `F8`): **hold** it and
  she sends when you let go, or **tap** it and she keeps listening until your next press. A release
  within 0.35 s is a tap; recordings under 0.4 s are dropped (`Nova.ptt()`). The tray's "Talk" and
  `POST /api/talk` are one-shot toggles.
- `F8`: talk from anywhere
- Full screen: Space to talk, Esc to stop her, M to go mini, T to switch theme, N for a new
  conversation, B to switch brain, Ctrl+Q to quit
- Mini orb: click or hold the mouse on it to talk, double-click to go full screen; the rest is click-through
- Subtitles: your words appear live while you talk (a quick draft, then the exact text when you
  release), and hers appear word by word in step with her voice, in full screen and under the mini orb
- She can shrink herself, come back, or open files/URLs to show you (`[[mini]]`, `[[full]]`,
  `[[open:…]]` markers in her replies)
- Greeting: when Nova starts she says a short hello on her own (a different one each time, in
  her language, coloured by the time of day); after a self-restart she says she is back instead.
  She waits for the face to connect (up to 30 s, then voice only) and skips it if you are already
  talking. Super+A on a running Nova only toggles the window, so it never greets. All in `Nova.greet()`.
- New conversation: tray menu "New conversation", N in full screen, `POST /api/new`, or say "start
  over" (she writes `[[new-conversation]]`). It stops her, drops the Claude session (no resume; the local
  model forgets its messages), clears the subtitles and she says she starts fresh. Her `memory/` is kept.
  Everything goes through `Nova.new_conversation()`.

## Control panel
Tray menu "Control panel…" (or `POST /api/panel`) opens http://127.0.0.1:8765/panel in the browser
and shrinks her to the mini orb. `panel.py` serves it, `web/panel.html` is the page.
- Brains: one card per brain: rename it, pick its voice and speed per language (▶ plays a short
  hello in that voice; picking a voice plays it too), switch to it. Changes are saved in
  `config.json` and show live (name on her face and in the tray, voice on her next sentence).
- History: every transcript in `history/`, newest first, opened as a chat; search looks inside
  conversations too. Greeting-only sessions are hidden unless "Show greeting-only" is ticked.
  `/panel#history` opens this tab directly.
- Only answers requests addressed to 127.0.0.1/localhost, and writes only as JSON, so other web
  pages can't read your transcripts or change settings.

## Brains
Nova can run on different models, set as presets in `config.json`'s `brains` (`brain` is the
current one, saved when you switch). Each brain is its own character with its own `name` and
`voices` (laid over the top-level `voices`, per language), both editable in the control panel or
by asking her (`[[rename:NAME]]`):
- `claude` (**Nova**, voice `af_heart`): Claude through the Claude Code CLI, with tools (coding, self-modification, memory).
- `qwen` (**Lilith**, voice `af_bella`): `huihui_ai/qwen3.5-abliterated:9b` (the GGUF taken from Ollama, in
  `~/dev/ai/hearth-inference/models/qwen3.5-9b-abliterated-huihui.gguf`), `qwen3.5-9b` in llama-swap: an uncensored (abliterated) Qwen 3.5, fully local and private, run
  with thinking off. No tools: she can't edit files, run commands or restart herself, but she
  reads her memory index and still uses the window markers. She has her own memory, apart from
  Claude's, in `memory-qwen/MEMORY.md` (one line per fact, gitignored; edit it by hand freely).
  When you ask her to remember or forget something ("remember", "forget", "souviens-toi",
  "oublie"…), the backend makes one small extra call to the model with a JSON schema (facts to
  save, numbers to delete) and applies it: a 9B model is not reliable at writing markers while
  talking. `LlamaBrain.update_memory()`. The list is in her
  prompt at the start of every conversation, so uncensored notes never reach Claude. Her
  conversation itself is not kept across a quit (only Claude can self-restart). Her model runs in
  [llama-swap](https://github.com/mostlygeek/llama-swap) (port 8094, set up in
  `~/dev/ai/hearth-inference`), which keeps one model in the VRAM at a time for every app (Fireside,
  opencode, imagegen): asking for hers unloads the one before, and an answer being written is
  never cut by another app. It starts loading as soon as this brain is picked, and is unloaded
  when she switches brain or quits (if it's still the one loaded), so the VRAM is free again;
  llama-swap also unloads it after 10 idle minutes. Its logs: llama-swap's (`journalctl --user -u
  llama-swap`, or the Models monitor). The API key of llama-swap's Funnel
  (`~/dev/ai/llama-funnel/api-key`, config key `llama_key_file`) is sent when it exists. (Gemma 4 12B abliterated was
  tried and dropped: it kept "thinking" even with thinking off, so she went silent.)

Switch with the tray menu (one radio item per brain), B in full screen (cycles), `POST /api/brain`
(cycles) or `POST /api/brain-<name>`, or by asking her (`[[brain:<name>]]`). Conversations don't
carry across models, so a switch starts a new conversation (the old transcript is archived, her
`memory/` is kept) and she says which brain she is on. All in `Nova.set_brain()`.
To add a model, add a preset: `{"provider": "llama" | "claude", "model": …, "label": …}`, where
`model` is the model's id in llama-swap for `llama` (optional: `num_predict`, the reply cap,
default 1024). Its context and llama.cpp flags are set in llama-swap's config; `llama_swap` in
`config.json` changes llama-swap's address (default `http://127.0.0.1:8094`).

## History
Each conversation is saved as a readable Markdown transcript in `history/` (gitignored, it is
personal), one file per conversation named by its first line's time: `history/2026-11-09_2003.md`.
`transcript.py` appends every line as it happens (your words, her full reply, her tools as one short
note, system turns as a marked first line), so a crash loses nothing. A new conversation or a fresh
launch starts a new file; the old one stays as the archive, ending with its Claude session id. A
self-restart keeps writing to the same file (its name is saved in `state.json`). The raw Claude
session files stay in `~/.claude/projects/`.

## Self-modification
Nova knows where her source is and can edit it (with `"access": "home"`). After changing
Python files or `config.json`, she commits and writes `[[restart]]`: the backend checks the
Python files compile and the config parses (if not, she stays up and is told the error),
saves her Claude session and window mode to `~/.cache/nova/state.json`, starts a new Nova,
and quits. The new one resumes the same conversation and says she is back. If the new
one fails to start, a desktop notification points to `nova.log`. QML changes in `face/`
reload live without a restart.

## Theme
Nova follows the desktop colour scheme (Caelestia's `~/.local/state/caelestia/scheme.json`).
`theme.py` maps it to her mood colours, using the M3 "fixed" tones so she stays bright on a
dark backdrop in both light and dark mode: idle `primaryFixedDim`, speaking `primaryFixed`,
thinking `tertiaryFixedDim`, listening `yellow`, working `green`, backdrop `onPrimaryFixed`.
The backend checks the file every second and sends `{"t": "theme"}` to both faces, so a scheme or
wallpaper change shows up live. Without the file she keeps her built-in cyan.

Switch between the desktop theme and her default cyan with the tray menu's "Follow desktop theme"
checkbox, `T` in full screen, `POST /api/theme` (toggle; also `/api/theme-desktop`,
`/api/theme-default`), or by asking her (`[[theme:default]]`, `[[theme:desktop]]`). The choice is
saved as `follow_theme` in `config.json`.

## Architecture
`app.py` is the backend (ears, brain, voice). Faces are separate clients:
- `face/` (Quickshell) talks JSON lines over `$XDG_RUNTIME_DIR/nova.sock`
- `web/` (browser) talks the same messages over `ws://127.0.0.1:8765/ws`
- HTTP: `POST /api/{talk,talk-down,talk-up,stop,toggle,mini,full,new,quit,theme,theme-desktop,theme-default,brain,brain-<name>}` (the first ones are used by the Hyprland binds)

Shaders: edit `face/shaders/orb.frag`, then `nix-shell --run face/build-shaders.sh`
(Quickshell reloads it live).

## Coding
With `"coding": true` (Claude brain only), Nova has the normal Claude Code tools. `"access": "home"` (current): she
works in your home folder, in Claude Code auto mode (risky actions are reviewed). `"access": "project"`: only in `project_dir`
(default `~/dev/sandbox/nova-lab`). Edits are auto-accepted only inside it, and Bash runs in
Claude Code's sandbox, which can only write inside it. Interrupting her (Space/Esc) stops
the work, not just the voice.

## Config (`config.json`)
- `brain`: the current brain preset; `brains`: the presets (see Brains). For Claude, `model` is
  `sonnet`, `haiku` or `opus`
- `name`, `user`: persona names
- `voices`: Kokoro voice per language
- `whisper_model`: `small` (default), `base` (faster), `medium` (more accurate)
- `whisper_draft_model`: model for the live draft while you talk (`base`; `null` turns it off)
- `coding`, `project_dir`: see Coding
- `follow_theme`: follow the desktop colour scheme (default `true`, see Theme)
- `greet`: say hello at startup (default `true`; the "I am back" after a self-restart stays)
- `window`: `quickshell` (default), `app` / `kiosk` (Firefox + web face), or `none`

## TODO
- [ ] use open whisper
- [ ] VR space where I can use Nova like Jarvis from Iron Man (a separate app in this repo, e.g. `vr/`,
      as another face of the same backend)
