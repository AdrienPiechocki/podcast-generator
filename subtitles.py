"""Sous-titres VTT à partir de phrases horodatées : [{"texte", "debut", "fin"}], en secondes."""
import re

CUE_MAX_CHARS = 90  # longueur maximale d'un sous-titre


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
