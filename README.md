# 🎙️ Podcast Generator

Automatic technical podcast generator in French and English. The script picks a topic, writes a full script via a local LLM, then synthesizes it to audio with ElevenLabs (if configured) or EdgeTTS.

---

## How it works

1. **Topic generation** — a topic is picked randomly from a pool of topics, then AI generates titles, each with a different narrative angle (a surprising story, a problem and how it was solved, a belief the facts contradict, a controversy…), and picks one that web pages confirm (the theme name is used if none is). Titles you type are not checked.
2. **Thread** (short format) — from the web pages found for the title, the model chooses the *thread* of the episode like an editor-in-chief: a central question that makes people curious, a hook (the most concrete and surprising fact of the sources, kept only if its figures are in them) and about five steps, each raising the question the next one answers. A step that strays from the title is discarded.
3. **Fact cards** — each step is searched separately (Wikipedia takes over when the search engines return nothing; if the title itself gets no source at all, generation stops rather than writing blind). The model extracts self-contained fact cards from the pages; a card containing a number the pages do not contain is dropped, as is a card that repeats one already given to an earlier step. A step with fewer than three cards is searched again, then skipped (the first one is always kept).
4. **Writing** — each step is written from its fact cards alone, as a story told by one radio narrator (varied rhythm, concrete, no imagined scene), knowing the end of the previous step and the question of the next one, so that the episode flows instead of reading as a list of sections. The introduction is written last and opens on the hook, without a greeting or a list of the parts, then asks the central question; the conclusion answers it. Sentences that repeat an earlier one almost word for word are removed, then the facts are checked against the sources (see `podcast_a_verifier.txt`).
5. **Text-to-speech** — the script is converted to `.wav` by ElevenLabs or `edge-tts` (fallback) using one of the available voices for the selected language
6. **Output** — the raw text is always saved to `podcast_text.txt`, audio to `podcast.wav`

The long format keeps its own planning (see below) and shares the narrator style.

---

## Requirements

| Tool | Role | Install |
|------|------|---------|
| Python 3.9+ | Run the script | [python.org](https://www.python.org/downloads/) |
| [Ollama](https://ollama.com) | Local LLM | See platform instructions below |
| `gemma4:26b-a4b-it-qat` model (16 GB download) | Text generation | `ollama pull gemma4:26b-a4b-it-qat` |

---

## Installation

### Linux

```bash
git clone https://github.com/AdrienPiechocki/podcast-generator.git
cd podcast-generator
chmod +x run.sh
```

Install Ollama:

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull gemma4:26b-a4b-it-qat
```

Python dependencies are installed automatically in a `.venv/` virtualenv on first run.

### Windows

> Requires Windows 10 or later. Run commands in **PowerShell** or **Command Prompt**.

```bat
git clone https://github.com/AdrienPiechocki/podcast-generator.git
cd podcast-generator
```

Install Ollama: download the installer from [ollama.com](https://ollama.com), then in a terminal:

```bat
ollama pull gemma4:26b-a4b-it-qat
```

Python dependencies are installed automatically in a `.venv\` virtualenv on first run.

---

## Usage

### Linux

```bash
# Random topic, interactive language selection
./run.sh

# Pass language directly
./run.sh --lang fr
./run.sh --lang en

# Custom topic
./run.sh --lang fr "La conteneurisation dans les environnements critiques"
./run.sh --lang en "Containerization in critical environments"
```

### Windows

```bat
:: Random topic, interactive language selection
run.bat

:: Pass language directly
run.bat --lang fr
run.bat --lang en

:: Custom topic
run.bat --lang fr "La conteneurisation dans les environnements critiques"
run.bat --lang en "Containerization in critical environments"
```

### CLI arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `--lang` | Language code (e.g. `fr`, `en`) | Interactive menu |
| `--theme` | Any theme (it need not be in the language file's list); the model finds a title within it. Ignored if a title is given | Random theme from the list |
| `--format` | `short` (or `court`): about 10 minutes of audio. `long`: at least three times longer, see below | `short` |
| `--subparts` | Sub-parts per part for the long format, 1 to 10 | `4` |
| `--plan` | File with your own parts for the long format, see below | Built by the model |
| `--no-cache` | Ignore the cache of searches and pages and download everything again | Off (cache on) |
| `--debug` | Also show the `[DEBUG]` log lines | Off |
| `-h`, `--help` | Show the help and exit | |

### Cache

Search results, downloaded pages and Wikipedia answers are kept for 7 days in the `cache/` folder (ignored by git, expired files are removed at start). Regenerating a podcast on the same subject reuses them instead of searching again; pages and answers are only kept on success, while a failed search is remembered for 2 hours so the search engines are not asked the same thing again right after refusing it. Searches are spaced by at least 3 seconds and retried at most 3 times (once when the engines seem to block the address). `--no-cache` ignores it for one run, and deleting the folder empties it.

### Long format

```bash
./run.sh --lang fr --format long
```

The plan is built for the topic, like that of an essay (the short format always follows the same five angles), and each of its parts is checked against what Wikipedia says the topic contains, so that a part of a work does not drift into the rest of it. Its five parts are each split into 4 sub-parts (`--subparts N` changes this number), each told from its own fact cards in 250 to 550 words as in the short format, then a repeat check per part (the narrator knows the end of the previous sub-part and the question of the next, so no separate transition is written), between an introduction that states the central question and the plan, and a conclusion that answers it. Research is wider: the subjects related to the topic that the first pages mention are searched too, and each sub-part has its own search.

To choose the parts yourself, give a title and a file with one question per line, optionally followed by search keywords and what the part must explain, separated by `|`. Empty lines and lines starting with `#` are ignored. A relative path is read from the project folder. `plan.exemple.txt` is a complete example. The parts are used as written, without any check; the sub-parts are still planned by the model.

```bash
./run.sh --lang fr --format long --plan plan.txt "La Prima Pars de la Somme théologique"
```

```text
Qu'est-ce que la doctrine sacrée et comment Thomas d'Aquin prouve-t-il l'existence de Dieu ?
Comment la Trinité est-elle exposée ? | Thomas d'Aquin Trinité processions relations | Les processions, les relations et les trois Personnes.
```

A sub-part stays shorter when the documentation has nothing more to say (it is logged). The time taken by each step is logged. Generation takes several times longer than the short format.

### Output files

| File | Content |
|------|---------|
| `podcast_text.txt` | Full podcast script |
| `podcast.wav` | Synthesized audio |
| `podcast.vtt` | Subtitles |
| `podcast_sources.txt` | Web passages given to the model, to check the script against |
| `podcast_a_verifier.txt` | Sentences with a fact (figure, name, date, claim) the sources do not confirm, and what was done before the audio was made: rewritten, removed (also when the rewrite would change its subject) or left for you to check. The check misses errors and can change a correct sentence |
| `podcast_prononciations.txt` | Words the voice may misread and the `pronunciations` lexicon of the language file does not cover yet (mixed case, acronyms, English letter patterns), with their context. Add the ones that sound wrong after listening |
| `podcast_archives/<date-time>/` | Text, sources and report of each episode. Never cleaned up automatically |

---

## Project structure

```
.
├── main.py               # Main pipeline
├── run.sh                # Launch script (Linux)
├── run.bat               # Launch script (Windows)
├── requirements.txt      # Python dependencies
├── lang/                 # Language files (JSON)
│   ├── en.json           # English
│   ├── fr.json           # French
│   └── *.json            # Any custom language you add
├── .venv/                # Virtualenv (auto-created)
├── podcast_text.txt      # Text output (created at runtime)
└── podcast.wav           # Audio output (created at runtime)
```

---

## Configuration

| Environment variable | Default | Role |
|----------|---------|------|
| `PODCAST_MODEL` | `gemma4:26b-a4b-it-qat` | Ollama model |
| `PODCAST_KEEP_ALIVE` | `0` | How long the model stays loaded once the script is written (`0` = unloaded immediately) |
| `PODCAST_LLM_TIMEOUT` | `600` | Seconds to wait for one answer from Ollama before giving up and retrying (3 attempts) |

`MAX_RETRIES` (retries on LLM failure, default `3`) can be adjusted in `main.py`.

If generation fails, the script exits with a non-zero code and writes no output file.

Everything else — topics, prompts, style, voice model — lives in the language files under `lang/`.

---

## Adding or customizing a language

Languages are defined as JSON files in the `lang/` folder. Any `.json` file placed there is automatically detected at startup and added to the language selection menu — no changes to `main.py` needed.

### Adding a new language

1. Copy an existing file as a starting point:

   ```bash
   cp lang/en.json lang/de.json
   ```

2. Open the new file and update every field for your language. The required top-level keys are:

   | Key | Description |
   |-----|-------------|
   | `name` | Display name shown in the language menu (e.g. `"Deutsch"`) |
   | `topics` | List of technical domains the LLM can pick from |
   | `target_style` | Tone and style instructions passed to the LLM for every section |
   | `voice_model` | voice model for this language |
   | `elevenlabs_voice` / `elevenlabs_speed` | optional, see [ElevenLabs voice](#elevenlabs-voice-optional) |
   | `voice_rate` | optional speaking rate relative to the voice's natural speed (e.g. `"+12%"`; default `"+0%"`) |
   | `pronunciations` | optional lexicon `{"GitHub": "guiteub"}`: before speech, each word is replaced by a spelling the voice reads correctly (foreign words are read with the sounds of the language). The subtitles keep the original word |
   | `fallback` | Default title and outline used when the model's answer cannot be parsed |
   | `prompts` | All LLM prompt templates (see below) |
   | `log_messages` | Console messages displayed during generation |

3. Run the script — your language will appear in the menu automatically:

   ```
   🌐 Langue / Language:
     [1] Deutsch (de)
     [2] English (en)
     [3] Français (fr)
   ```

   Or pass it directly:

   ```bash
   ./run.sh --lang de
   ```

> **Validation:** if a JSON file is missing required keys or contains a syntax error, it is skipped with a warning and does not appear in the menu. The script will always run as long as at least one valid language file exists.

---

## ElevenLabs voice (optional)

By default the voice comes from `edge-tts`. If `ELEVENLABS_API_KEY` is set and a voice is chosen, the podcast is spoken by
[ElevenLabs](https://elevenlabs.io) instead and the output is a real WAV file. If ElevenLabs fails (quota, network, invalid key),
the generation logs a warning and falls back to `edge-tts`.

| Setting | Where | Meaning |
|---|---|---|
| `ELEVENLABS_API_KEY` | environment | API key (required to enable ElevenLabs) |
| `elevenlabs_voice` | language JSON file | voice ID for this language (or `ELEVENLABS_VOICE_ID` in the environment, which wins) |
| `elevenlabs_speed` | language JSON file, optional | speaking speed, between 0.7 and 1.2 |
| `ELEVENLABS_MODEL` | environment, optional | default `eleven_multilingual_v2` |
| `ELEVENLABS_PARALLEL` | environment, optional | simultaneous requests, default 3 (lower it if your plan limits concurrency) |

ElevenLabs bills per character: a long-format episode uses a lot of quota.

Put the key in a `.env` file next to `main.py` (already git-ignored), or export it in your shell:

```
# .env
ELEVENLABS_API_KEY=sk_...
```

A variable already set in the environment takes precedence over `.env`.

## Troubleshooting

### Ollama not responding

Make sure the service is running:

- **Linux:** `ollama serve`
- **Windows:** Ollama runs as a background service after installation. If it is not responding, relaunch it from the Start menu or run `ollama serve` in a terminal.

If the model is not yet downloaded: `ollama pull gemma4:26b-a4b-it-qat`.

### LLM response truncated

When Ollama reports that a response hit its token limit, the script retries with a doubled budget, then keeps the text up to its last complete sentence. If this happens often, increase `max_tokens` in the `call_llm()` calls in `main.py`.

### Python not found on Windows

Make sure Python is installed from [python.org](https://www.python.org/downloads/) and that **"Add Python to PATH"** was checked during installation. You can verify with:

```bat
python --version
```

### My language file is not showing up in the menu

Check that your JSON file:
- is saved in the `lang/` folder with a `.json` extension
- contains valid JSON (no trailing commas, no missing brackets)
- includes all required keys: `topics`, `target_style`, `prompts`, `fallback`

Run the script to see any warning messages about skipped files.