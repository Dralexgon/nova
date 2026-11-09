# Nova

A voice-only sci-fi AI companion. Hold **Space**, talk, release, and Nova answers
out loud while a reactive orb shows her listening, thinking and speaking.

- Ears: faster-whisper (`small`, CPU)
- Brain: Claude via the Claude Code CLI login (`claude -p`, no tools), or local Ollama
- Voice: Kokoro-82M (`af_heart` English, `ff_siwis` French)
- Face: full-screen canvas in a dedicated Firefox kiosk window

## Run
    ./run.sh

Controls:
- `SUPER + A`: open Nova, then switch her between full screen and a mini orb (top right, pinned)
- `SUPER + Space`: talk from anywhere (press to listen, press again to send)
- In her window: hold Space (or the mouse) to talk, Esc to stop her
- Close the window (SUPER + Q) to quit
- She can shrink herself, come back, or open files/URLs to show you (`[[mini]]`, `[[full]]`, `[[open:…]]` markers)

The window modes live in `~/dotfiles/config/caelestia/hypr-user.lua` (`nova_mode`), and
the global talk key calls `POST http://127.0.0.1:8765/api/talk`.

## Coding
With `"coding": true`, Nova has the normal Claude Code tools in `project_dir`
(default `~/dev/sandbox/nova-lab`). Edits are auto-accepted only inside it, and Bash runs in
Claude Code's sandbox, which can only write inside it. Interrupting her (Space/Esc) stops
the work, not just the voice.

## Config (`config.json`)
- `brain`: `claude` or `ollama`; `claude_model` (`sonnet`, `haiku`, `opus`); `ollama_model`
- `name`, `user`: persona names
- `voices`: Kokoro voice per language
- `whisper_model`: `small` (default), `base` (faster), `medium` (more accurate)
- `coding`, `project_dir`: see Coding
- `window`: `app` (borderless, managed by Hyprland), `kiosk`, or `none` (just print the URL)

## TODO
- [ ] VR space where I can use Nova like Jarvis from Iron Man
