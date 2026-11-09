# Nova

A voice-only sci-fi AI companion. Tap or hold **Space**, talk, and Nova answers
out loud while a reactive orb shows her listening, thinking and speaking.

- Ears: faster-whisper (`small`, CPU)
- Brain: Claude via the Claude Code CLI login (`claude -p`, no tools), or local Ollama
- Voice: Kokoro-82M (`af_heart` English, `ff_siwis` French)
- Face: Quickshell overlay (`face/`): a GPU shader orb on a Wayland layer surface, full screen or a
  floating mini orb; the old web page (`web/`) still works in a browser at http://127.0.0.1:8765

## Run
    ./run.sh

Controls:
- `SUPER + A`: open Nova, then switch between full screen and the mini orb (top right)
- Talking works the same on every talk key (Space, the mini orb, `SUPER + Space`): **hold** it and
  she sends when you let go, or **tap** it and she keeps listening until your next press. A release
  within 0.35 s is a tap; recordings under 0.4 s are dropped (`Nova.ptt()`). The tray's "Talk" and
  `POST /api/talk` are one-shot toggles.
- `SUPER + Space`: talk from anywhere
- Full screen: Space to talk, Esc to stop her, M to go mini, T to switch theme, N for a new
  conversation, Ctrl+Q to quit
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
  over" (she writes `[[new-conversation]]`). It stops her, drops the Claude session (no resume; Ollama
  forgets its messages), clears the subtitles and she says she starts fresh. Her `memory/` is kept.
  Everything goes through `Nova.new_conversation()`.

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
- HTTP: `POST /api/{talk,talk-down,talk-up,stop,toggle,mini,full,new,quit,theme,theme-desktop,theme-default}` (the first ones are used by the Hyprland binds)

Shaders: edit `face/shaders/orb.frag`, then `nix-shell --run face/build-shaders.sh`
(Quickshell reloads it live).

## Coding
With `"coding": true`, Nova has the normal Claude Code tools. `"access": "home"` (current): she
works in your home folder, in Claude Code auto mode (risky actions are reviewed). `"access": "project"`: only in `project_dir`
(default `~/dev/sandbox/nova-lab`). Edits are auto-accepted only inside it, and Bash runs in
Claude Code's sandbox, which can only write inside it. Interrupting her (Space/Esc) stops
the work, not just the voice.

## Config (`config.json`)
- `brain`: `claude` or `ollama`; `claude_model` (`sonnet`, `haiku`, `opus`); `ollama_model`
- `name`, `user`: persona names
- `voices`: Kokoro voice per language
- `whisper_model`: `small` (default), `base` (faster), `medium` (more accurate)
- `whisper_draft_model`: model for the live draft while you talk (`base`; `null` turns it off)
- `coding`, `project_dir`: see Coding
- `follow_theme`: follow the desktop colour scheme (default `true`, see Theme)
- `greet`: say hello at startup (default `true`; the "I am back" after a self-restart stays)
- `window`: `quickshell` (default), `app` / `kiosk` (Firefox + web face), or `none`

## TODO
- [ ] VR space where I can use Nova like Jarvis from Iron Man (a separate app in this repo, e.g. `vr/`,
      as another face of the same backend)
