# Nova

A voice-only sci-fi AI companion. Hold **Space**, talk, release, and Nova answers
out loud while a reactive orb shows her listening, thinking and speaking.

- Ears: faster-whisper (`small`, CPU)
- Brain: Claude via the Claude Code CLI login (`claude -p`, no tools), or local Ollama
- Voice: Kokoro-82M (`af_heart` English, `ff_siwis` French)
- Face: full-screen canvas in a dedicated Firefox kiosk window

## Run
    ./run.sh

Controls: hold Space (or the mouse) to talk, Esc to silence her, close the window
(Super+Q / Alt+F4) to quit.

## Config (`config.json`)
- `brain`: `claude` or `ollama`; `claude_model` (`sonnet`, `haiku`, `opus`); `ollama_model`
- `name`, `user`: persona names
- `voices`: Kokoro voice per language
- `whisper_model`: `small` (default), `base` (faster), `medium` (more accurate)
- `window`: `kiosk` (fullscreen), `window`, or `none` (just print the URL)
