"""Synthèse vocale par ElevenLabs (API HTTP), optionnelle.

Active seulement si ELEVENLABS_API_KEY est définie et qu'une voix est choisie (clé « elevenlabs_voice » du
fichier de langue, ou variable ELEVENLABS_VOICE_ID). Sinon, ou en cas d'échec, les générateurs utilisent edge-tts.
Variables facultatives : ELEVENLABS_MODEL (défaut eleven_multilingual_v2), ELEVENLABS_PARALLEL (défaut 3).
"""
import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

API = "https://api.elevenlabs.io/v1/text-to-speech"
TIMEOUT = 300  # secondes, pour un bloc de texte
ATTEMPTS = 3
MAX_CHARS = 2500  # taille maximale d'un bloc envoyé
SAMPLE_RATE = 24000  # PCM 16 bits mono, écrit tel quel dans le WAV
SENTENCE_END = ".!?…"
CUE_MAX_CHARS = 90  # longueur maximale d'un sous-titre


def api_key() -> str:
    return os.getenv("ELEVENLABS_API_KEY", "").strip()


def voice_id(lang_data: dict) -> str:
    return os.getenv("ELEVENLABS_VOICE_ID", "").strip() or str(lang_data.get("elevenlabs_voice", "")).strip()


def enabled(lang_data: dict) -> bool:
    return bool(api_key() and voice_id(lang_data))


def parallel() -> int:
    try:
        return max(1, int(os.getenv("ELEVENLABS_PARALLEL", "3")))
    except ValueError:
        return 3


def _phrases(alignment: dict) -> list[dict]:
    """Les phrases horodatées  à partir des instants de chaque caractère."""
    chars = alignment["characters"]
    starts = alignment["character_start_times_seconds"]
    ends = alignment["character_end_times_seconds"]
    phrases, begin = [], 0
    for i, char in enumerate(chars):
        last = i == len(chars) - 1
        if last or (char in SENTENCE_END and chars[i + 1].isspace()):
            text = "".join(chars[begin:i + 1]).strip()
            if text:
                phrases.append({"texte": text, "debut": starts[begin], "fin": ends[i]})
            begin = i + 1
    return phrases


def synthesize(text: str, voice: str, speed: float | None = None) -> tuple[bytes, list[dict], float]:
    """Du PCM brut, les phrases horodatées et la durée de l'audio. Réessaie, puis échoue franchement."""
    body = {"text": text, "model_id": os.getenv("ELEVENLABS_MODEL", "eleven_multilingual_v2")}
    if speed:
        body["voice_settings"] = {"speed": speed}
    request = urllib.request.Request(
        f"{API}/{voice}/with-timestamps?output_format=pcm_{SAMPLE_RATE}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "xi-api-key": api_key()},
    )
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                data = json.load(response)
            break
        except (urllib.error.URLError, OSError, ValueError) as error:
            # Clé, voix ou quota refusés : inutile de réessayer
            fatal = isinstance(error, urllib.error.HTTPError) and error.code in (400, 401, 402, 403, 404, 422)
            if fatal or attempt == ATTEMPTS:
                detail = error.read().decode(errors="replace")[:300] if isinstance(error, urllib.error.HTTPError) else ""
                raise RuntimeError(f"ElevenLabs : {error} {detail}".strip()) from error
            time.sleep(2 * attempt)
    pcm = base64.b64decode(data["audio_base64"])
    alignment = data.get("normalized_alignment") or data["alignment"]
    return pcm, _phrases(alignment), len(pcm) / 2 / SAMPLE_RATE


def synthesize_all(texts: list[str], voice: str, speed: float | None = None) -> list[tuple[bytes, list[dict], float]]:
    """Un résultat par texte, dans l'ordre, avec plusieurs requêtes à la fois."""
    with ThreadPoolExecutor(parallel()) as pool:
        return list(pool.map(lambda text: synthesize(text, voice, speed), texts))


def _wrap(text: str) -> list[str]:
    """Coupe un morceau trop long entre deux mots, en parts égales."""
    if len(text) <= CUE_MAX_CHARS:
        return [text]
    count = -(-len(text) // CUE_MAX_CHARS)
    words, lines, current = text.split(), [], ""
    for word in words:
        if current and len(current) + len(word) + 1 > len(text) / count + 8:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    return lines + [current]


def cues(phrases: list[dict], offset: float) -> list[tuple[float, float, str]]:
    """Sous-titres : chaque phrase est coupée aux virgules en morceaux courts, répartis au prorata des lettres."""
    result = []
    for phrase in phrases:
        pieces, current = [], ""
        for part in re.split(r"(?<=[,;:])\s+", phrase["texte"].strip()):
            if current and len(current) + len(part) + 1 > CUE_MAX_CHARS:
                pieces.append(current)
                current = part
            else:
                current = f"{current} {part}".strip()
        pieces.append(current)
        pieces = [chunk for piece in pieces for chunk in _wrap(piece)]
        total = sum(len(p) for p in pieces) or 1
        start = offset + phrase["debut"]
        span = phrase["fin"] - phrase["debut"]
        for piece in pieces:
            end = start + span * len(piece) / total
            result.append((start, end, piece))
            start = end
    return result


def _time(seconds: float) -> str:
    ms = round(seconds * 1000)
    return f"{ms // 3_600_000:02}:{ms // 60_000 % 60:02}:{ms // 1000 % 60:02}.{ms % 1000:03}"


def write_vtt(path: str, all_cues: list[tuple[float, float, str]]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write("WEBVTT\n\n")
        for index, (start, end, text) in enumerate(all_cues, 1):
            f.write(f"{index}\n{_time(start)} --> {_time(end)}\n{text}\n\n")
