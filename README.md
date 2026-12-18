# 🎙️ Podcast Generator

Automatic technical podcast generator in French and English. The script picks a topic, writes a full script via a local LLM, then synthesizes it to audio with EdgeTTS.

---

## How it works

1. **Topic generation** — a topic is picked randomly from a pool of topics, then AI generates titles and picks one that web pages confirm (the theme name is used if none is). Titles you type are not checked.
2. **Outline** — the LLM generates a plan with 4 to 6 distinct sections
3. **Writing** — the model is given the most relevant passages of a few web articles, searched separately for each thing a section compares, each dated when the page says when it was published (Wikipedia takes over when the search engines return nothing; if the title itself gets no source at all, generation stops rather than outlining blind); when the title contains a proper noun, pages that mention none of them are discarded; when the documentation of a section does not answer its question, it is searched again, then another question is asked, and the section is skipped only if that fails too (the first one is always kept); sections are written one after the other, then the intro (from their text; its sentences quoting a number the sections do not contain are removed) and the conclusion; the outline assigns each section the points only it explains, each section is aware of what was already covered, and sentences that repeat an earlier one almost word for word are removed (unless the next sentence refers back to them)
4. **Text-to-speech** — the script is converted to `.wav` by `edge-tts` using one of the available voices for the selected language
5. **Output** — the raw text is always saved to `podcast_text.txt`, audio to `podcast.wav`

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
| `--subparts` | Sub-parts per part for the long format, 1 to 10 | `3` |
| `--plan` | File with your own parts for the long format, see below | Built by the model |
| `--no-cache` | Ignore the cache of searches and pages and download everything again | Off (cache on) |
| `--debug` | Also show the `[DEBUG]` log lines | Off |
| `-h`, `--help` | Show the help and exit | |

### Cache

Search results, downloaded pages and Wikipedia answers are kept for 7 days in the `cache/` folder (ignored by git, expired files are removed at start). Regenerating a podcast on the same subject reuses them instead of searching again; only successes are kept, never a failed search. `--no-cache` ignores it for one run, and deleting the folder empties it.

### Long format

```bash
./run.sh --lang fr --format long
```

The plan is built for the topic, like that of an essay (the short format always follows the same five angles), and each of its parts is checked against what Wikipedia says the topic contains, so that a part of a work does not drift into the rest of it. Its five parts are each split into 3 sub-parts (`--subparts N` changes this number) of 250 to 500 words, joined by transitions, between an introduction that states the central question and the plan, and a conclusion that answers it. Research is wider: the subjects related to the topic that the first pages mention are searched too, and each sub-part has its own search.

To choose the parts yourself, give a title and a file with one question per line, optionally followed by search keywords and what the part must explain, separated by `|`. Empty lines and lines starting with `#` are ignored. A relative path is read from the project folder. `plan.exemple.txt` is a complete example. The parts are used as written, without any check; the sub-parts are still planned by the model.

```bash
./run.sh --lang fr --format long --plan plan.txt "La Prima Pars de la Somme théologique"
```

```text
Qu'est-ce que la doctrine sacrée et comment Thomas d'Aquin prouve-t-il l'existence de Dieu ?
Comment la Trinité est-elle exposée ? | Thomas d'Aquin Trinité processions relations | Les processions, les relations et les trois Personnes.
```

A sub-part that loses a quarter of its words to the removal of repeated sentences is rewritten as a whole.

A sub-part stays shorter when the documentation has nothing more to say (it is logged). The time taken by each step is logged. Generation takes several times longer than the short format.

### Output files

| File | Content |
|------|---------|
| `podcast_text.txt` | Full podcast script |
| `podcast.wav` | Synthesized audio |
| `podcast.vtt` | Subtitles |
| `podcast_sources.txt` | Web passages given to the model, to check the script against |
| `podcast_a_verifier.txt` | Sentences with a fact (figure, name, date, claim) the sources do not confirm, and what was done before the audio was made: rewritten, removed (also when the rewrite would change its subject) or left for you to check. The check misses errors and can change a correct sentence |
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
   | `voice_rate` | optional speaking rate relative to the voice's natural speed (e.g. `"+12%"`; default `"+0%"`) |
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

## Custom voice (optional)

By default the voice comes from `edge-tts`. If the environment variable `VOIX_URL` points to a compatible
text-to-speech server (`POST {VOIX_URL}/tts` with `{"text": "..."}`, answering `{"wav_b64", "phrases": [{"texte", "debut", "fin"}]}`),
the French podcast (other languages keep `edge-tts`) is spoken by that server instead and the output is a real WAV file. No voice or model is shipped with this
repository. If the server is unreachable, the generation fails: there is no silent fallback to another voice.

```bash
VOIX_URL=http://127.0.0.1:8123 ./run.sh --lang fr
```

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