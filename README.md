# TTS Reader

A Linux desktop and command-line reader for local HTTP text-to-speech servers. Includes a Tkinter GUI, CopyQ selection and clipboard integration, editable engine and voice presets, persistent settings, and chunked audio playback with mpv or pygame.

## Installation

Requires Python 3.10+, Tkinter (for the GUI), requests, and a separately running TTS server. On Artix/Arch Linux:

```sh
sudo pacman -S python python-requests tk mpv copyq
```

Alternatively install Python dependencies in a virtual environment with `pip install -r requirements.txt`. pygame is an optional audio fallback.

## Legacy server setups

The application was designed to work with these server installations:

| Engine | Default endpoint | Example voice | Setup |
|---|---|---|---|
| Supertonic serv | http://127.0.0.1:7788/v1/tts | F1 | Install and run Supertonic serv separately |
| Qwen3 | http://127.0.0.1:7861/v1/tts | Ryan | [Qwen3 installation instructions](https://paste.tuxpeng.me/view.php?id=5y4T47UivH) |
| Kokoro | http://127.0.0.1:7860/v1/tts | af_heart | [Kokoro installation instructions](https://paste.tuxpeng.me/view.php?id=ooTz4Ws2TB) |

These are editable presets, not required ports or hosts. The GUI allows changing the endpoint URL, port, and voice; the CLI accepts `--url` and `--voice`. Each server must accept a POST with JSON such as `{"text":"Hello","voice":"F1"}` and return uncompressed PCM WAV audio. The voice field is omitted when empty. Other compatible HTTP TTS implementations may work.

Legacy presets use `/v1/tts`; configure the host and port separately in the GUI. Voice availability depends on the server.

## Experimental audio.cpp server presets

These presets are based on the [audio.cpp branch of TTS-ebook-studio](https://github.com/tux-peng/TTS-ebook-studio/tree/audio.cpp). Run its compatible audio.cpp server separately, using the model IDs below. All default to `http://127.0.0.1:8080/v1/audio/speech`.

| Model | CLI engine ID | Default voice |
|---|---|---|
| VoxCPM2 | `voxcpm2` | Server default |
| NeuTTS 2E | `neutts` | emily |
| Kokoro 82M | `kokoro` | af_heart |
| MagpieTTS Multilingual 357M | `magpie` | Sofia |
| Supertonic 3 | `supertonic` | F1 |
| Qwen3-TTS 1.7B CustomVoice | `qwen3-1.7b` | Ryan |
| Audio8 TTS Realistic 0.6B | `audio8` | Server default |
| Chatterbox Turbo | `chatterbox-turbo` | Server default |
| Qwen3-TTS 0.6B CustomVoice | `qwen3-0.6b` | Ryan |

Experimental requests use JSON `{"model":"qwen3-0.6b","input":"Hello","voice":"Ryan"}`; an empty voice is omitted. Model IDs must match the server configuration. See the linked branch for its server configuration generator. Existing capitalized CLI engine names (`Kokoro`, `Supertonic`, `Qwen3`) still select legacy servers; lowercase model IDs select experimental presets.

```sh
python3 tts_reader.py --engine qwen3-0.6b --voice Ryan --text "Hello"
python3 tts_reader.py --engine kokoro --port 8080
```

The selected experimental preset, voice, host and port are saved by the GUI and reused by no-argument CLI launches. Experimental requests allow up to 300 seconds for synthesis, including model loading.

## Usage

```sh
python3 tts_reader.py --gui
python3 tts_reader.py
python3 tts_reader.py --text "Hello world"
python3 tts_reader.py --engine Kokoro --voice af_heart --text "Hello"
python3 tts_reader.py --url http://127.0.0.1:7861 --voice Ryan
python3 tts_reader.py --copyq-clipboard
python3 tts_reader.py --pause
python3 tts_reader.py --stop
```

Bind the no-argument command to a desktop hotkey to read the primary selection (falling back to the clipboard). Bind `--pause` and `--stop` to additional hotkeys. mpv is recommended for external playback controls. CopyQ stages selected text in its `tts` tab.

Save GUI settings to reuse the engine, host, port and voice in subsequent CLI runs. Settings are stored in `$XDG_CONFIG_HOME/tts-reader/settings.json` (default `~/.config/tts-reader/settings.json`). CLI overrides do not normally modify saved settings. `--server` is an alias for `--url`.

## AI attribution

AI attribution: ChatGPT (OpenAI) and Grok (xAI) were used to develop this project. ChatGPT also assisted with the initial repository documentation and code audit.

## License

[Blue Oak Model License 1.0.0](LICENSE.md) (`BlueOak-1.0.0`). Separate TTS servers and dependencies retain their own licenses.