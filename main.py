import asyncio
import hashlib
import edge_tts
import re
import ollama
import os
import json
import random
import logging
import sys
import time
import threading
import math
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import quote, unquote, urlencode, urlparse
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import trafilatura
from ddgs import DDGS
from datetime import datetime
from babel.dates import format_date
from contextlib import contextmanager
from functools import lru_cache
from collections import Counter
from xml.sax.saxutils import escape

# ---------------------------
# 🪵 Logging
# ---------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
for name, lgr in logging.Logger.manager.loggerDict.items():
    if isinstance(lgr, logging.Logger) and name != "__main__":
        lgr.setLevel(logging.WARNING)
        lgr.propagate = False
log = logging.getLogger(__name__)
for name in list(logging.Logger.manager.loggerDict):
    if name.split(".")[0] in ("trafilatura", "htmldate", "justext"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
# Téléchargements parallèles d'un même site : la connexion en trop est fermée, sans conséquence
logging.getLogger("urllib3.connectionpool").setLevel(logging.ERROR)

@contextmanager  
def suppress_all_output():
    with open(os.devnull, 'w') as devnull:
        old_out_fd = os.dup(1)
        old_err_fd = os.dup(2)
        os.dup2(devnull.fileno(), 1)
        os.dup2(devnull.fileno(), 2)
        try:
            yield
        finally:
            os.dup2(old_out_fd, 1)
            os.dup2(old_err_fd, 2)
            os.close(old_out_fd)
            os.close(old_err_fd)

# ---------------------------
# ⚙️ Config
# ---------------------------
MODEL = os.getenv("PODCAST_MODEL", "gemma4:26b-a4b-it-qat")
# Le modèle reste chargé pendant toute la génération, puis on applique cette valeur.
# "0" = déchargement immédiat.
KEEP_ALIVE = os.getenv("PODCAST_KEEP_ALIVE", "0")
SESSION_KEEP_ALIVE = "10m"
# Documentation et parties déjà écrites : au-delà de la fenêtre, Ollama coupe sans prévenir
NUM_CTX = 16384
MAX_RETRIES = 3
# Attente maximale d'une réponse d'Ollama (secondes) : au-delà, la requête est abandonnée puis refaite.
# Sans cela, un modèle qui s'enlise (carte graphique partagée, mémoire saturée) bloque la génération sans un mot.
LLM_TIMEOUT = float(os.getenv("PODCAST_LLM_TIMEOUT", "600"))
ARCHIVE_DIR = "podcast_archives"
LANG_DIR = os.path.join(os.path.dirname(__file__), "lang")
HISTORY_SIZE = 10
HISTORY_FILE = os.path.join(os.path.dirname(__file__), ".podcast_history.json")
TITLES_PER_GENERATION = 5
MAX_TITLE_CHECKS = 3
TITLE_ROUNDS = 3
# Au-delà de ce nombre de noms propres repris des parties précédentes, on réécrit.
# Des reprises sont normales : toutes les parties parlent du même sujet.
# Une phrase est redite quand cette part de ses mots (pondérés par leur rareté) figure
# déjà dans une seule phrase précédente. En dessous de MIN_SENTENCE_STEMS mots, on la garde.
REPEATED_SENTENCE_SHARE = 0.5
MIN_SENTENCE_STEMS = 4
# Passe finale sur l'intro et la conclusion, qui annoncent et résument le corps par nature :
# plus stricte, car elles redisent plus souvent des reformulations que des phrases identiques.
FINAL_REPEATED_SENTENCE_SHARE = 0.4
# Entre sous-parties, qui puisent dans les mêmes pages : une reformulation partage moins de mots
# avec sa jumelle qu'une phrase recopiée, d'où un seuil plus bas que dans une même sous-partie
MAX_QUESTION_CHARS = 300
OUTLINE_TRIES = 3
# ---- Format long : chaque partie du plan est divisée en sous-parties ----
FORMATS = {"short": "short", "court": "short", "long": "long"}

# Format court : un fil narratif (une question, une accroche, des étapes), chaque étape écrite
# à partir de fiches de faits tirées des sources, sans rien d'autre
EPISODE_BEATS = 5
MIN_BEAT_FACTS = 3
MAX_BEAT_FACTS = 9
EPISODE_SOURCES = 5
# Pages gardées pour documenter chaque étape
BEAT_SOURCES = 5
# Deux fiches qui partagent cette part de leurs mots disent la même chose
SAME_FACT_SHARE = 0.6
# Mots que l'accroche et une étape doivent partager pour que l'étape raconte l'événement de l'accroche
HOOK_COVERAGE_STEMS = 4
# Longueur d'une étape, en mots (format court, format long)
BEAT_CAP = 450
LONG_BEAT_CAP = 550
LONG_BEAT_FLOOR = 200
# Format long : fiches déjà données, rappelées à l'extraction de la suivante (au-delà, le prompt grossit sans gain)
LONG_USED_FACTS = 40
# Idées déjà dites rappelées à chaque étape, pour qu'elle n'explique pas deux fois la même notion
MAX_COVERED = 3000
# Parties du plan, puis sous-parties de chacune (3 par défaut, réglable avec --subparts)
PARTS = 5
SUBPARTS = 4
MAX_SUBPARTS = 10
SUBPART_ROUNDS = 3
# Deux questions qui partagent cette part de leurs mots demandent la même chose
SAME_QUESTION_SHARE = 0.6
# Recherche d'une partie : une par chose que son objectif liste (au plus), pages en dessous desquelles celles du
# sujet s'ajoutent en secours ; pages données à une sous-partie, et nombre en dessous duquel elle cherche seule
PART_SEARCHES = 6
MIN_PART_PAGES = 4
SUBPART_PAGES = 6
# Caractères que garde une sous-partie de la page commune à toute la partie (l'article du sujet)
SHARED_PAGE_CHARS = 1500
MIN_SUBPART_PAGES = 2
# Termes que la passe de définitions ajoute au plus, et mots d'une définition
# Recherche élargie : pages sur le sujet, puis sur les sujets voisins qu'elles citent
LONG_TOPIC_SOURCES = 6
MAX_RELATED_SUBJECTS = 8
# Une sous-partie à qui le retrait des redites enlève cette part de ses mots ne se tient plus :
# elle est réécrite d'un bloc, un complément collé à la suite ne réparerait pas les trous
# Résumé des parties précédentes : le texte entier ne tiendrait plus dans le contexte
# Composition du sujet, donnée au plan et à son contrôle
MAX_SCOPE_CHARS = 5000
SCOPE_WORDS = "composition plan structure sommaire contenu partie chapitres questions"
now = datetime.now()

# ---------------------------
# 🌐 Language loading
# ---------------------------
def scan_languages() -> dict[str, str]:
    """Scan the lang/ folder and return {code: name} for every valid JSON found."""
    langs = {}
    if not os.path.isdir(LANG_DIR):
        log.error(f"Lang directory not found: {LANG_DIR}")
        sys.exit(1)

    for filename in sorted(os.listdir(LANG_DIR)):
        if not filename.endswith(".json"):
            continue
        code = filename[:-5]  # strip .json
        path = os.path.join(LANG_DIR, filename)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            # Require the minimum keys needed to run
            required = {"topics", "target_style", "prompts", "fallback"}
            if not required.issubset(data.keys()):
                missing = required - data.keys()
                log.warning(f"Skipping {filename}: missing keys {missing}")
                continue
            langs[code] = data.get("name", code.upper())
        except json.JSONDecodeError as e:
            log.warning(f"Skipping {filename}: invalid JSON ({e})")

    if not langs:
        log.error("No valid language files found in lang/")
        sys.exit(1)

    return langs

def load_lang(lang: str) -> dict:
    """Load the JSON language file for the given language code."""
    path = os.path.join(LANG_DIR, f"{lang}.json")
    if not os.path.exists(path):
        log.error(f"Language file not found: {path}")
        sys.exit(1)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def pick_language(available: dict[str, str]) -> str:
    """Display a dynamic menu built from the lang/ folder and return the chosen code."""
    print("\n🌐 Language:")
    codes = list(available.keys())
    for i, code in enumerate(codes, 1):
        print(f"  [{i}] {available[code]} ({code})")

    while True:
        raw = input(f"Your choice [1-{len(codes)}] : ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(codes):
            return codes[int(raw) - 1]
        # Also accept direct code input (e.g. "fr", "en", "de")
        if raw.lower() in available:
            return raw.lower()
        print(f"  ⚠️  Please enter a number between 1 and {len(codes)}, or a language code.")

# ---------------------------
# 📋 History persistence
# ---------------------------
def load_history() -> dict:
    """Load the sliding window of recently generated topics from disk."""
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        # Migration : ancien format liste → nouveau format dict
        if isinstance(data, list):
            return {"recent_topics": data, "recent_titles": {}}
        if isinstance(data, dict):
            data.setdefault("recent_topics", [])
            data.setdefault("recent_titles", {})
            return data
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return {"recent_topics": [], "recent_titles": {}}

def save_history(history: dict) -> None:
    """Persist the last HISTORY_SIZE topics to disk."""
    recent = history["recent_topics"][-HISTORY_SIZE:]
    titles = {k: v for k, v in history["recent_titles"].items() if k in recent}
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump({"recent_topics": recent, "recent_titles": titles}, f, ensure_ascii=False, indent=2)

# ---------------------------
# 🔍 Web context
# ---------------------------
MAX_SOURCES = 3
# Quand une partie compare plusieurs choses, chacune a sa recherche
MAX_SUBJECTS = 3
MAX_SOURCES_PER_SUBJECT = 2
MAX_SOURCE_CHARS = 3500
# Wikimedia demande aux programmes de s'identifier
USER_AGENT = "podcast-generator/1.0"
# Un long paragraphe ne doit pas évincer les autres parties de la page
MAX_PARAGRAPH_CHARS = 600
# Mots des questions qui ne disent rien du sujet
FILLER_WORDS = "comment pourquoi quels quelles quelle etaient etait sont avec dans pour cette leurs entre rapport concretement exemple chaque deux plus"
NOISE_DOMAINS = ("pinterest", "reddit", "quora", "forum", "amazon", "ebay", "youtube")
NO_WEB_DATA = "Pas de données web récentes disponibles."
# Les moteurs bloquent par moments les requêtes automatiques : on insiste, en alternant les moteurs. Sur le Pi
# (3 requêtes, 2 essais), seuls le groupe yahoo/brave/mojeek/startpage, « yahoo » et « bing » rendent parfois
# des pages du sujet ; les autres échouent, ou rendent 10 pages à côté (Los Angeles, forums, sites pour adultes)
# que search_web écarte. « auto » est exclu : il passe par duckduckgo, dont les délais dépassés ralentissent chaque essai.
# Une fois sur trois, et moins quand l'adresse est limitée
SEARCH_ATTEMPTS = 3
SEARCH_BACKENDS = ["yahoo,brave,mojeek,startpage", "bing", "yahoo"]
SEARCH_RETRY_DELAY = 2  # secondes entre deux essais (le moteur ne répond qu'une fois sur deux ou trois)
# Après autant de recherches échouées d'affilée, le moteur bloque : moins d'essais jusqu'à ce qu'il réponde
SEARCH_BLOCKED_AFTER = 2
SEARCH_BLOCKED_ATTEMPTS = 1
# Une recherche échouée n'est pas rejouée avant ce délai (secondes) : redemander la même chose à un moteur
# qui vient de refuser la prolonge
FAILED_SEARCH_SECONDS = 2 * 3600
# Délai minimal entre deux requêtes aux moteurs (secondes)
SEARCH_SPACING = 3
last_search = 0.0

# Cache des recherches, des pages et de Wikipédia : un même sujet relancé réutilise ses sources (--no-cache l'ignore)
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
CACHE_DAYS = 7
use_cache = True
cache_hits = Counter()

def cache_file(kind: str, key: str) -> str:
    return os.path.join(CACHE_DIR, f"{kind}-{hashlib.sha1(key.encode()).hexdigest()}.json")

def cache_get(kind: str, key: str, max_age: float = CACHE_DAYS * 86400):
    """La valeur gardée, ou None si elle manque, a plus de `max_age` secondes ou est illisible."""
    if not use_cache:
        return None
    path = cache_file(kind, key)
    try:
        with open(path, encoding="utf-8") as f:
            entry = json.load(f)
        if time.time() - entry["time"] > max_age:
            if max_age >= CACHE_DAYS * 86400:
                os.remove(path)
            return None
        cache_hits[kind] += 1
        return entry["value"]
    except (OSError, ValueError, KeyError):
        return None

def cache_put(kind: str, key: str, value) -> None:
    """Garde une réussite. Un échec n'est jamais gardé : il serait rejoué à chaque épisode. Écriture sûre
    même si deux téléchargements écrivent ensemble (fichier temporaire puis remplacement)."""
    if not use_cache or not value:
        return
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = cache_file(kind, key) + f".{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"time": time.time(), "value": value}, f, ensure_ascii=False)
        os.replace(tmp, cache_file(kind, key))
    except OSError as e:
        log.debug(f"Cache illisible ou inscriptible ({e})")

def prune_cache() -> None:
    """Retire ce qui a dépassé sa durée de vie : le dossier ne grossit pas indéfiniment."""
    try:
        for name in os.listdir(CACHE_DIR):
            path = os.path.join(CACHE_DIR, name)
            if time.time() - os.path.getmtime(path) > CACHE_DAYS * 86400:
                os.remove(path)
    except OSError:
        pass


def fetch_article(url: str) -> tuple[str, str]:
    """Texte principal d'une page et sa date de publication, ou chaînes vides si elles manquent."""
    kept = cache_get("page", url)
    if kept:
        return kept[0], kept[1]
    try:
        html = trafilatura.fetch_url(url)
        # Le Markdown garde les niveaux d'intertitres
        text = (trafilatura.extract(html, output_format="markdown") or "") if html else ""
        date = trafilatura.extract_metadata(html).date if text else None
        text = re.sub(r'(?m)^\\?\[modifier.*\n?|\*\*|</?su[bp]>', '', text)
        cache_put("page", url, [text, date or ""] if text else None)
        return text, date or ""
    except Exception as e:
        log.debug(f"Lecture impossible de {url} : {e}")
        return "", ""

# Phrases d'accroche, en français et en anglais : les pages viennent de partout, quelle que soit la langue du podcast
TEASER = re.compile(
    r"\b(?:l['’]article complet|le texte complet|la suite de l['’]article|dans cet article|dans ce guide|dans ce dossier|"
    r"d[ée]couvrez|vous allez d[ée]couvrir|nous (?:verrons|allons voir|allons explorer)|cliquez|lire la suite|lisez la suite|"
    r"en savoir plus|abonnez-vous|inscrivez-vous|"
    r"the full (?:article|story|text)|in this (?:article|guide|post)|discover (?:how|why|what)|read more|learn more|"
    r"click (?:here|to)|we(?:'ll| will) (?:see|explore|look)|subscribe|sign up)\b", re.IGNORECASE)

def drop_teasers(text: str) -> str:
    """Sans les phrases d'accroche (« l'article complet donne… », « découvrez… »). Elles annoncent un contenu que la page
    n'a pas donné : le modèle en tirerait des faits inventés à partir du sommaire."""
    lines = []
    for line in text.split("\n"):
        sentences = re.split(r"(?<=[.!?…])\s+", line)
        lines.append(" ".join(s for s in sentences if not TEASER.search(s)))
    return "\n".join(lines)

def plain_text(text: str) -> str:
    """Sans accents ni majuscules."""
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()

def names_subject(page: str, names: set[str], topic: str = "") -> bool:
    """La page cite-t-elle au moins un des noms propres du sujet ? Sans nom propre, rien à exiger.
    Un simple sigle (« FDM ») ne suffit pas à écarter une page : elle parle souvent de la chose sans l'écrire,
    elle est alors gardée si elle reprend plusieurs mots du sujet."""
    page = plain_text(page)
    if not names or any(re.search(rf"\b{re.escape(plain_text(name))}\b", page) for name in names):
        return True
    if topic and all(name.isupper() and len(name) <= 5 for name in names):
        # Cinq lettres : « extrusion » et « extruder » partagent un début, en français comme en anglais
        stems = {w[:5] for w in re.findall(r"[a-z]{5,}", plain_text(topic))} - {w[:5] for w in re.findall(r"[a-z]{5,}", FILLER_WORDS)}
        return len({s for s in stems if s in page}) >= min(2, len(stems))
    return False

def word_stems(text: str) -> set[str]:
    """Début des mots significatifs, sans accents ni majuscules."""
    return {word[:6] for word in re.findall(r"[a-z]{4,}", plain_text(text))}

# Fin de page sans contenu utile
APPENDIX = re.compile(r"références|voir aussi|bibliographie|liens externes|references|see also|external links", re.IGNORECASE)

def search_keywords(text: str) -> str:
    """Les mots utiles d'un titre, noms propres en tête : « Qu'est-ce que X, le logiciel ? » → « X logiciel »."""
    names = proper_nouns(text)
    filler = word_stems(FILLER_WORDS)
    words = [w for w in re.findall(r"[^\W\d_]{3,}", text) if w in names or (len(w) > 3 and word_stems(w) - filler)]
    return " ".join(dict.fromkeys(sorted(words, key=lambda w: w not in names)))


def relevant_excerpt(text: str, focus: str, limit: int = MAX_SOURCE_CHARS) -> str:
    """Passages d'une page qui répondent le mieux à la recherche, dans l'ordre de la page.
    Le début seul s'arrête souvent avant le sujet."""
    if len(text) <= limit:
        return text

    # Chaque paragraphe avec ses intertitres, du plus général au plus précis
    blocks, path = [], {}
    for line in text.splitlines():
        line = line.strip()
        title = re.match(r"(#+)\s*(.*)", line)
        if title:
            level = len(title.group(1))
            path = {k: v for k, v in path.items() if k < level} | {level: title.group(2)}
        elif line and not APPENDIX.search(" ".join(path.values())):
            blocks.append((" - ".join(v for k, v in sorted(path.items()) if k > 1), line))
    if not blocks:
        return text[:limit]

    wanted = word_stems(focus) - word_stems(FILLER_WORDS)
    titles = [word_stems(heading) for heading, _ in blocks]
    stems = [title | word_stems(line) for title, (_, line) in zip(titles, blocks)]
    # Un mot présent partout (le nom du sujet) compte moins qu'un mot rare
    weights = {w: math.log(1 + len(blocks) / (1 + sum(w in s for s in stems))) for w in wanted}

    def score(i: int) -> float:
        # Un mot dans l'intertitre dit de quoi parle tout le paragraphe
        found = sum(weights[w] for w in wanted & stems[i]) + 2 * sum(weights[w] for w in wanted & titles[i])
        return found / math.sqrt(max(len(blocks[i][1]), 300))

    # Le premier paragraphe situe la page ; puis le meilleur de chaque partie, puis le reste
    ranked = sorted(range(1, len(blocks)), key=score, reverse=True)
    best = {}
    for i in ranked:
        best.setdefault(blocks[i][0], i)
    chosen, used = {}, 0
    for i in dict.fromkeys([0, *best.values(), *ranked]):
        heading, line = blocks[i]
        if len(line) > MAX_PARAGRAPH_CHARS:
            line = trim_to_sentence(line[:MAX_PARAGRAPH_CHARS])
        part = f"{heading}\n{line}" if heading else line
        if used + len(part) <= limit:
            chosen[i] = part
            used += len(part) + 1
    return "\n".join(chosen[i] for i in sorted(chosen))

# Une même page sert à plusieurs parties : on ne la redemande pas
@lru_cache(maxsize=128)
def wiki_get(url: str) -> str:
    kept = cache_get("wiki", url)
    if kept:
        return kept
    for attempt in range(1, SEARCH_ATTEMPTS + 1):
        try:
            with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=10) as response:
                body = response.read().decode()
                cache_put("wiki", url, body)
                return body
        except HTTPError as e:
            if e.code != 429 or attempt == SEARCH_ATTEMPTS:
                raise
            # Trop de requêtes : le serveur dit parfois combien attendre
            wait = e.headers.get("Retry-After", "")
            time.sleep(min(int(wait), 30) if wait.isdigit() else min(SEARCH_RETRY_DELAY * 2 ** (attempt - 1), 10))

def wiki_api(lang: str, **params) -> dict:
    url = f"https://{lang}.wikipedia.org/w/api.php?" + urlencode({**params, "format": "json", "formatversion": 2})
    # Une réponse d'erreur ou sans résultat n'a pas de clé « query » : c'est une réponse vide, pas une panne
    return json.loads(wiki_get(url)).get("query", {})

def search_wikipedia(query: str, lang: str, seen: set) -> Optional[tuple[str, str, str]]:
    """(titre, adresse, texte) du meilleur article pas encore retenu, ou None."""
    # Les premiers mots-clés désignent le sujet
    words = query.split(",")[0].split()
    try:
        # La recherche exige tous les mots : on en retire jusqu'à trouver
        for count in dict.fromkeys(min(n, len(words)) for n in (len(words), 4, 3, 2)):
            hits = wiki_api(lang, action="query", list="search", srsearch=" ".join(words[:count]), srlimit=3).get("search", [])
            for hit in hits:
                href = f"https://{lang}.wikipedia.org/wiki/{quote(hit['title'].replace(' ', '_'))}"
                if unquote(href) in seen:
                    continue
                page = wiki_api(lang, action="query", prop="extracts", explaintext=1,
                                exsectionformat="wiki", titles=hit["title"]).get("pages", [{}])[0]
                # « == Titre == » devient un intertitre Markdown
                text = re.sub(r'(?m)^(=+) *(.*?) *=+$', lambda m: "#" * len(m[1]) + " " + m[2], page.get("extract", ""))
                return hit["title"], href, text
    except Exception as e:
        log.warning(f"Wikipédia injoignable pour « {query} » : {e}")
    return None

failed_searches = 0  # d'affilée
# Coupe-circuit : après autant d'échecs d'affilée, les moteurs refusent l'adresse (429, 403, délais dépassés). Insister
# fait perdre des minutes et aggrave le blocage : on s'en passe un moment (cache et Wikipédia), puis on retente une fois
SEARCH_BREAKER_AFTER = 3
SEARCH_BREAKER_SECONDS = 600
engines_paused_until = 0.0
# Format long : une fois la documentation du sujet trouvée, des moteurs suspendus n'annulent plus l'épisode.
# Le cache, Wikipédia et les pages déjà réunies suffisent souvent ; l'épisode n'est annulé que si rien ne tient
degraded_search_allowed = False
search_degraded = False
# Code de sortie d'un podcast annulé parce que les moteurs sont suspendus (EX_TEMPFAIL : à retenter plus tard).
# La radio le reconnaît et prévient l'utilisateur
SEARCH_SUSPENDED_EXIT = 75

class OffTopicResults(ValueError):
    """Le moteur a répondu, mais à côté du sujet : ce n'est pas un refus, il ne compte pas pour le coupe-circuit."""

class SearchSuspended(BaseException):
    """Les moteurs de recherche refusent l'adresse : le podcast serait écrit sans sources. Elle hérite de BaseException
    pour traverser les « except Exception » de la génération, qui l'avaleraient."""

def search_web(query: str) -> list[dict]:
    global failed_searches, engines_paused_until, last_search
    # Un article en tête de requête (« La guerre froide », « Le mur de Berlin ») fait chercher le mot lui-même :
    # « La » rend Los Angeles, « Le » une page de grammaire
    query = re.sub(r"^(?:(?:l|d|de l)['’]|(?:le|la|les|un|une|des|du|de la)\s+)", "", query.strip(), flags=re.IGNORECASE) or query
    kept = cache_get("search", query)
    if kept:
        return kept
    if cache_get("failed_search", query, FAILED_SEARCH_SECONDS):
        log.debug(f"Recherche échouée il y a peu, non rejouée : {query}")
        return []
    if time.time() < engines_paused_until:
        log.debug(f"Moteurs en pause, recherche sautée : {query}")
        return []
    # Une pause finie : un seul essai pour savoir si les moteurs répondent de nouveau
    attempts = (1 if failed_searches >= SEARCH_BREAKER_AFTER
                else SEARCH_BLOCKED_ATTEMPTS if failed_searches >= SEARCH_BLOCKED_AFTER else SEARCH_ATTEMPTS)
    refused = False   # un moteur a-t-il refusé (erreur, délai dépassé, rien du tout) au lieu de répondre à côté ?
    for attempt in range(1, attempts + 1):
        try:
            # Les moteurs limitent le rythme des requêtes d'une même adresse
            time.sleep(max(0.0, last_search + SEARCH_SPACING - time.monotonic()))
            last_search = time.monotonic()
            with suppress_all_output():
                with DDGS() as ddgs:
                    results = list(ddgs.text(query, max_results=10, backend=SEARCH_BACKENDS[(attempt - 1) % len(SEARCH_BACKENDS)]))
            # Un moteur qui répond à côté (« Los Angeles » pour la crise de Cuba) vaut un échec : on réessaie
            wanted = word_stems(query) - word_stems(FILLER_WORDS)
            results = [r for r in results
                       if not wanted or wanted & word_stems(f"{r.get('title', '')} {r.get('body', '')} {r.get('href', '')}")]
            if not results:
                raise OffTopicResults("Aucun résultat sur le sujet")
            failed_searches = 0
            cache_put("search", query, results)
            return results
        except Exception as e:
            refused = refused or not isinstance(e, OffTopicResults)
            if attempt == attempts:
                log.warning(f"Recherche web échouée pour « {query} » après {attempt} essais : {e}")
            else:
                time.sleep(SEARCH_RETRY_DELAY)
    cache_put("failed_search", query, ["échec"])
    if not refused:
        return []   # que des réponses à côté du sujet : ni refus, ni preuve que les moteurs répondent
    failed_searches += 1
    if failed_searches >= SEARCH_BREAKER_AFTER:
        engines_paused_until = time.time() + SEARCH_BREAKER_SECONDS
        log.warning(f"Moteurs de recherche suspendus {SEARCH_BREAKER_SECONDS // 60} min après {failed_searches} échecs d'affilée")
        if degraded_search_allowed:
            global search_degraded
            search_degraded = True
            log.warning("La génération continue avec le cache, Wikipédia et les pages déjà trouvées")
            return []
        raise SearchSuspended(f"Les moteurs de recherche refusent cette adresse ({failed_searches} échecs d'affilée)")
    return []

def get_web_context(query: str, current_date: str = "", fallback: str = "", default: str = NO_WEB_DATA, max_sources: int = MAX_SOURCES, focus: str = "", wiki_lang: str = "", topic: str = "") -> str:
    """`topic` : les pages qui ne citent aucun de ses noms propres sont écartées."""
    names = proper_nouns(topic)
    context_parts = []
    seen = set()
    year = current_date.split()[-1] if current_date else ""

    # Le titre complet est souvent trop précis : on se rabat sur ce qui précède les deux-points,
    # puis sur le thème de départ
    # et en dernier recours les mêmes sans l'année
    candidates = [q.strip() for q in (query, query.split(":")[0], fallback) if q.strip()]
    queries = dict.fromkeys([*(f"{q} {year}".strip() for q in candidates), *candidates])

    def usable(href: str) -> bool:
        parsed = urlparse(href)
        return (href not in seen and parsed.scheme in ("http", "https")
                and not any(noise in parsed.netloc for noise in NOISE_DOMAINS))

    for search_query in queries:
        if len(context_parts) >= max_sources:
            break
        results = search_web(search_query)
        # Les pages d'un même résultat de recherche sont téléchargées ensemble
        urls = [u for u in dict.fromkeys(r.get('href', '') for r in results) if usable(u)]
        with ThreadPoolExecutor(max_workers=max(1, len(urls))) as pool:
            articles = dict(zip(urls, pool.map(fetch_article, urls)))

        for r in results:
            if len(context_parts) >= max_sources:
                break
            href = r.get('href', '')
            if not usable(href):
                continue
            seen.add(href)

            # L'article complet, à défaut l'extrait du moteur de recherche
            article, published = articles.get(href, ("", ""))
            page = drop_teasers((article or r.get('body', '')).strip())
            # Une page qui ne cite pas le sujet parle d'autre chose : le modèle lui attribuerait son contenu
            if not names_subject(f"{r.get('title', '')}\n{page}", names, topic):
                log.debug(f"Page hors sujet, écartée : {href}")
                continue
            text = relevant_excerpt(page, f"{query} {focus}")
            if len(text) < 80 or text[:60].lower() in seen:
                continue
            seen.add(text[:60].lower())
            dated = f"Date: {published}\n" if article and published else ""
            context_parts.append(f"Titre: {r.get('title', '')}\nSource: {href}\n{dated}{text}\n")

        if len(context_parts) >= max_sources:
            break

    # Wikipédia répond quand les moteurs ne rendent rien ou à côté : son article complète les pages trouvées
    if len(context_parts) < max_sources and wiki_lang:
        # Wikipédia cherche les premiers mots : ceux d'un titre en forme de question ne disent rien
        for wiki_query in dict.fromkeys(q for q in (query, search_keywords(query)) if q):
            article = search_wikipedia(wiki_query, wiki_lang, seen)
            if article and names_subject(f"{article[0]}\n{article[2]}", names, topic):
                title, href, text = article
                text = relevant_excerpt(text.strip(), f"{query} {focus}")
                if len(text) >= 80:
                    context_parts.append(f"Titre: {title}\nSource: {href}\n{text}\n")
                    break

    if context_parts:
        log.debug(f"Sources web retenues : {len(context_parts)}")
    else:
        log.warning(f"Aucune source web pour « {query} »")
    return "\n".join(context_parts) if context_parts else default

def get_section_context(query: str, fallback: str, default: str, question: str = "", wiki_lang: str = "", topic: str = "", max_sources: int = MAX_SOURCES) -> str:
    """Documentation d'une partie. Les mots-clés séparés par « ; » donnent une recherche chacun,
    pour que la chose la mieux référencée ne prenne pas toute la place."""
    subjects = [q.strip() for q in query.split(";") if q.strip()][:MAX_SUBJECTS]
    if len(subjects) > 1:
        contexts = [get_web_context(q, default="", max_sources=MAX_SOURCES_PER_SUBJECT, focus=question, wiki_lang=wiki_lang, topic=topic)
                    for q in subjects]
        found = "\n".join(c for c in contexts if c)
        if found:
            return found
    return get_web_context(" ".join(subjects), fallback=fallback, default=default, focus=question, wiki_lang=wiki_lang, topic=topic,
                           max_sources=max_sources)

# ---------------------------
# 🔧 LLM utilities
# ---------------------------
# Assez de variété entre les titres, sans partir dans l'abstrait
TOPIC_OPTIONS = {"temperature": 0.9, "top_k": 50}

class GenerationError(Exception):
    """La génération a échoué : aucun fichier ne doit être produit."""

llm_client = ollama.Client(timeout=LLM_TIMEOUT)

def trim_to_sentence(text: str) -> str:
    """Coupe un texte tronqué après sa dernière phrase complète."""
    end = max(text.rfind(c) for c in ".!?…")
    return text[:end + 1] if end > 0 else text

def call_llm(prompt: str, system_prompt: Optional[str] = None, temperature: float = 1.0, max_tokens: int = 1024, extra_options=None) -> str:
    """Appelle Ollama. Lève GenerationError si aucune réponse n'est obtenue."""
    messages = [{"role": "system", "content": system_prompt}] if system_prompt else []
    messages.append({"role": "user", "content": prompt})
    budget = max_tokens
    truncated = ""

    for attempt in range(1, MAX_RETRIES + 1):
        options = {
            "temperature": temperature,
            "top_p": 0.95,
            "repeat_penalty": 1.1,
            "num_predict": budget,
            "num_ctx": NUM_CTX,
            **(extra_options or {}),
        }
        try:
            response = llm_client.chat(model=MODEL, messages=messages, options=options,
                                   keep_alive=SESSION_KEEP_ALIVE, think=False)
            content = response["message"]["content"].strip()
            if not content:
                raise ValueError("Empty response from model")
        except Exception as e:
            log.warning(f"Attempt {attempt}/{MAX_RETRIES} failed: {type(e).__name__} {e}")
            continue

        if response.get("done_reason") != "length":
            return content

        log.warning(f"Réponse tronquée à {budget} tokens (essai {attempt}/{MAX_RETRIES})")
        truncated = content
        budget *= 2

    if truncated:
        return trim_to_sentence(truncated)
    raise GenerationError("Aucune réponse du modèle après plusieurs tentatives")

def unload_model() -> None:
    try:
        llm_client.generate(model=MODEL, keep_alive=KEEP_ALIVE)
    except Exception as e:
        log.warning(f"Déchargement du modèle impossible : {e}")

def extract_tag(text: str, tag: str) -> Optional[str]:
    """Extract content between [TAG]...[/TAG], tolerant of typos in the closing tag."""
    pattern = rf'\[{tag}\](.*?)\[/{tag[:4]}\w*\]'
    match = re.search(pattern, text, re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else None

def extract_tag_list(text: str, tag: str) -> list[str]:
    """Extract all occurrences of a repeated tag."""
    pattern = rf'\[{tag}\](.*?)\[/{tag}\]'
    results = re.findall(pattern, text, re.DOTALL | re.IGNORECASE)
    return [r.strip() for r in results if r.strip()]

# ---------------------------
# 🧠 Topic generation
# ---------------------------

def _pick_fresh_topic(L: dict, history: dict) -> str:
    fresh = [t for t in L["topics"] if t not in history["recent_topics"]]
    return random.choice(fresh or L["topics"])


def generate_topic(L: dict, history: dict, theme: Optional[str] = None, broad: bool = False) -> tuple[str, Optional[str]]:
    """Retourne (titre, thème de départ). Le thème vaut None pour le titre de secours."""
    seed_topic = theme or _pick_fresh_topic(L, history)
    log.info(f"🎲 Topic seed: {seed_topic}")

    locale = L.get("locale", "en_US")
    date = format_date(now, format='yyyy', locale=locale)
    system_prompt = L["prompts"]["system_date"].format(date=date)

    angles = L.get("angles") or ["général"]
    # Le thème seul est trop vaste pour un titre : si aucun titre n'est confirmé, on en redemande
    for round_ in range(1, TITLE_ROUNDS + 1):
        selected_angles = random.sample(angles, min(TITLES_PER_GENERATION, len(angles)))
        prompt = L["prompts"]["topic_generation"].format(
            seed=random.randint(0, 100000),
            topic=seed_topic,
            angles="\n".join(f"- {a}" for a in selected_angles),
            count=len(selected_angles),
        )
        if broad:
            prompt += L.get("topic_broad", "")
        raw = call_llm(prompt, system_prompt, extra_options=TOPIC_OPTIONS)
        titles = [t for t in (clean_title(t) for t in extract_tag_list(raw, "T")) if t]
        if not titles:
            continue

        # Le modèle invente parfois un lien entre deux choses réelles : on vérifie sur le web
        chosen = choose_title(titles, seed_topic, L, history)
        candidates = [chosen, *(t for t in titles if t != chosen)]
        for title in candidates[:MAX_TITLE_CHECKS]:
            if theme and not title_on_theme(title, theme, L):
                log.warning(f"Titre hors thème, écarté : {title}")
                continue
            if title_is_grounded(title, L):
                return title, seed_topic
            log.warning(f"Titre non confirmé par le web, écarté : {title}")
        log.warning(f"Aucun titre confirmé (essai {round_}/{TITLE_ROUNDS})")

    # Dernier recours : le thème lui-même, ou le titre de secours s'il n'y a rien eu du tout
    return seed_topic, seed_topic


def choose_title(titles: list[str], seed_topic: str, L: dict, history: dict) -> str:
    if len(titles) == 1:
        return titles[0]

    # Let the LLM pick the most original one
    avoid = ""
    if seed_topic in history["recent_titles"]:
        avoid = L["prompts"]["avoid_topic"].format(avoid=history["recent_titles"][seed_topic])
    topics_str = "\n".join(f"[T]{t}[/T]" for t in titles)
    chosen = call_llm(L["prompts"]["topic_choice"].format(topics=topics_str, avoid=avoid, theme=seed_topic), temperature=0.2)

    title = "" if "[REGENERATE]" in chosen else clean_title(chosen)
    return title or random.choice(titles)


def title_on_theme(title: str, theme: str, L: dict) -> bool:
    """Le titre parle-t-il du thème demandé, et pas d'un homonyme ?"""
    if "title_theme_check" not in L["prompts"]:
        return True
    answer = call_llm(L["prompts"]["title_theme_check"].format(title=title, theme=theme), temperature=0)
    log.debug(f"Titre dans le thème ? {answer}")
    return not re.search(r"\[(NON|NO)\]", answer, re.IGNORECASE)


def title_is_grounded(title: str, L: dict) -> bool:
    """Le web confirme-t-il ce que le titre affirme ? Sans page trouvée, rien ne le confirme : il est écarté."""
    if "title_check" not in L["prompts"]:
        return True
    # Les moteurs refusent parfois tout : Wikipédia confirme alors le titre, comme pour le sujet de l'épisode
    context = get_web_context(title, default="", wiki_lang=L.get("locale", "en_US").split("_")[0])
    if not context:
        return False
    answer = call_llm(L["prompts"]["title_check"].format(title=title, context=context), temperature=0)
    log.info(f"Vérification du titre : {answer}")
    return not re.search(r"\[(NON|NO)\]", answer, re.IGNORECASE)


def remember_topic(history: dict, seed_topic: str, title: str) -> None:
    save_history({
        "recent_topics": history["recent_topics"] + [seed_topic],
        "recent_titles": {**history["recent_titles"], seed_topic: title},
    })


# ---------------------------
# 📋 Outline generation
# ---------------------------
def parse_outline(raw: str, topic: str) -> list[tuple[str, str, str]]:
    lines = extract_tag_list(raw, "P")
    if len(lines) < 3:
        # Balises mal fermées ou numérotées ([1] au lieu de [P]) : on garde toute ligne
        # qui en porte une, ou qui a la forme « question | mots-clés »
        lines = [l for l in raw.splitlines() if re.search(r'\[/?(?:P|\d)\]?|\?.*\|', l, re.IGNORECASE)]

    outline = []
    for line in lines:
        line = re.sub(r'</?\w+>|\[/?\w+\]?|\*', '', line).strip()
        question, query, points = (part.strip() for part in [*line.split("|", 2), "", ""][:3])
        # Une question trop longue est coupée entre deux mots
        if len(question) > MAX_QUESTION_CHARS:
            question = question[:MAX_QUESTION_CHARS].rsplit(" ", 1)[0]
        if question:
            outline.append((question, query[:200] or f"{topic} {question}", points[:200]))
    return outline


def generate_outline(topic: str, L: dict, system_prompt: str, theme: str = "") -> list[tuple[str, str, str]]:
    """Retourne les parties : (question à laquelle répondre, mots-clés pour la recherche web,
    notions que cette partie est seule à expliquer)."""
    prompt = L["prompts"]["outline_generation"].format(topic=topic, theme=theme or topic)
    fallback = L["fallback"]["outline"]

    outline: list[Optional[tuple[str, str, str]]] = []
    for attempt in range(1, OUTLINE_TRIES + 1):
        raw = call_llm(prompt, system_prompt, temperature=0.5)
        proposed = parse_outline(raw, topic)[:5]
        if len(proposed) < 3:
            log.warning(f"Outline too short (essai {attempt}/{OUTLINE_TRIES}). Réponse du modèle : {raw[:300]!r}")
            continue
        # Une partie peut dériver vers un homonyme ou un cas où le sujet n'apparaît qu'en passant :
        # chaque question gardée a été contrôlée, et une partie rejetée est redemandée au nouveau plan
        outline += [None] * (len(proposed) - len(outline))
        for i, part in enumerate(proposed):
            if outline[i] is None:
                if question_on_topic(part[0], topic, L):
                    outline[i] = part
                else:
                    log.warning(f"Question hors sujet, écartée : {part[0]}")
        if all(outline):
            break

    if not any(outline):
        log.warning("Outline invalide, using default.")
        outline = [(q, f"{topic} {q}", "") for q in fallback]

    # Dernier recours : la question générique de la même position (elle ne nomme pas de cas)
    return [p or (fallback[min(i, len(fallback) - 1)], f"{topic} {fallback[min(i, len(fallback) - 1)]}", "") for i, p in enumerate(outline)]


def question_on_topic(question: str, topic: str, L: dict) -> bool:
    """La question d'une partie porte-t-elle sur le sujet, et pas sur ce qui le mentionne en passant ?"""
    if "outline_check" not in L["prompts"]:
        return True
    answer = call_llm(L["prompts"]["outline_check"].format(question=question, topic=topic), temperature=0, max_tokens=200)
    log.debug(f"Question dans le sujet ? {answer}")
    return not re.search(r"\[(NON|NO)\]", answer, re.IGNORECASE)

# ---------------------------
# ✍️ Section generation
# ---------------------------
# ---------------------------
# 🔍 Repetition check
# ---------------------------
WORD_PATTERN = re.compile(r"[^\W\d_][\w-]*")

def proper_nouns(text: str) -> set[str]:
    """Noms propres et sigles : une majuscule ailleurs qu'en début de phrase, ou tout en capitales.
    Les mots qui se suivent forment un seul nom (« Red Hat »)."""
    names = set()
    for sentence in re.split(r'[.!?…:«"“]+|\n', text):
        current, end = [], 0
        for position, match in enumerate(WORD_PATTERN.finditer(sentence)):
            word = match.group()
            is_name = len(word) >= 2 and word[0].isupper() and (position > 0 or word.isupper())
            if current and not (is_name and sentence[end:match.start()] == " "):
                names.add(" ".join(current))
                current = []
            if is_name:
                current.append(word)
                end = match.end()
        if current:
            names.add(" ".join(current))
    return names

ABBREVIATIONS = ("av", "apr", "env", "Mme", "Mlle", "Dr", "Pr", "St", "Ste", "vol", "fig", "ch", "cf", "p")
SENTENCE_END = re.compile(r"(?<=[.!?…])(?<!\b[A-ZÀ-ÖØ-Þ]\.)" + "".join(rf"(?<!\b{a}\.)" for a in ABBREVIATIONS) + r"\s+")

def sentence_stems(sentence: str) -> set[str]:
    """Débuts des mots de 4 lettres et plus, sans accents."""
    plain = unicodedata.normalize("NFKD", sentence.lower()).encode("ascii", "ignore").decode()
    return {word[:5] for word in re.findall(r"[a-z]{4,}", plain)}

def dedup_reference(L: dict) -> str:
    """Renvois qui protègent une redite : en tête de phrase, ou un démonstratif après quelques mots.
    La vérification des faits s'en tient aux premiers : une phrase fausse pèse plus qu'un renvoi flou."""
    return "|".join(p for p in (L.get("back_reference"), L.get("back_reference_inner")) if p)


def keep_antecedents(sentences: list[str], dropped: set[int], back_reference: str, forced: frozenset = frozenset()) -> list[str]:
    """Les phrases qui restent. Une redite est gardée quand la suivante renvoie à elle (« Il », « Cette
    victoire ») : mieux vaut répéter que laisser un renvoi sans personne."""
    dropped = set(dropped)
    # De la fin vers le début : une phrase reprise peut elle-même renvoyer à la précédente
    for i in range(len(sentences) - 2, -1, -1):
        if back_reference and i + 1 not in dropped and i not in forced and re.match(back_reference, sentences[i + 1]):
            dropped.discard(i)
    return [s for i, s in enumerate(sentences) if i not in dropped]


def drop_repeated_sentences(text: str, previous_texts: list[str], share: float = REPEATED_SENTENCE_SHARE, back_reference: str = "") -> str:
    """Retire les phrases qui redisent presque mot pour mot une phrase précédente.
    Les reformulations passent au travers."""
    said = [sentence_stems(s) for t in previous_texts for s in SENTENCE_END.split(t)]
    paragraphs = [SENTENCE_END.split(p.strip()) for p in text.split("\n\n") if p.strip()]
    every = said + [sentence_stems(s) for p in paragraphs for s in p]
    frequency = Counter(stem for stems in every for stem in stems)

    def weight(stems: set[str]) -> float:
        return sum(math.log(len(every) / frequency[stem]) for stem in stems)

    kept_paragraphs = []
    for paragraph in paragraphs:
        dropped, forced = set(), set()
        first = len(said)  # les phrases d'avant sont celles des textes précédents
        for i, sentence in enumerate(paragraph):
            stems = sentence_stems(sentence)
            total = weight(stems)
            if len(stems) >= MIN_SENTENCE_STEMS and total:
                twins = [k for k, other in enumerate(said) if weight(stems & other) / total >= share]
                if twins:
                    dropped.add(i)
                    # La jumelle est quelques phrases plus haut dans le même paragraphe : « Cela » la reprend
                    # aussi bien. Garder la redite pour ce renvoi la ferait entendre deux fois de suite
                    if any(k >= first for k in twins):
                        forced.add(i)
                    continue
            said.append(stems)
        kept = keep_antecedents(paragraph, dropped, back_reference, frozenset(forced))
        for sentence in (s for s in paragraph if s not in kept):
            log.debug(f"Redite retirée : {sentence}")
        if kept:
            kept_paragraphs.append(" ".join(kept))
    return "\n\n".join(kept_paragraphs)


def drop_repeats_keeping_some(text: str, previous_texts: list[str], back_reference: str = "") -> str:
    """Passe finale : sans repli, un texte entièrement redit disparaîtrait de l'épisode."""
    return drop_repeated_sentences(text, previous_texts, FINAL_REPEATED_SENTENCE_SHARE, back_reference) or text


# Au-delà de cette part de phrases, la réponse du modèle est jugée suspecte et ignorée
MAX_REPEAT_SHARE = 0.25

def remove_repeated_passages(sections: list[str], L: dict) -> list[str]:
    """Relecture par le modèle : il désigne par leur numéro les phrases qui en redisent une plus haut.
    Il ne réécrit rien. Au moins une phrase reste dans chaque partie ; en cas d'échec, texte inchangé."""
    parts = [SENTENCE_END.split(section.strip()) for section in sections]
    numbered, number = [], 0
    for sentences in parts:
        lines = []
        for sentence in sentences:
            number += 1
            lines.append(f"[{number}] {sentence}")
        numbered.append(" ".join(lines))
    prompt = L["prompts"]["repeat_check"].format(text="\n\n".join(numbered))
    try:
        raw = call_llm(prompt, temperature=0.1, max_tokens=300)
    except GenerationError as e:
        log.warning(f"Relecture des redites impossible : {e}")
        return sections

    chosen = {int(n) for n in re.findall(r"\d+", extract_tag(raw, "D") or "")}
    if not chosen or len(chosen) > number * MAX_REPEAT_SHARE:
        if chosen:
            log.debug(f"Relecture ignorée : {len(chosen)} phrases sur {number} désignées")
        return sections

    result, number = [], 0
    for sentences in parts:
        dropped = {i for i in range(len(sentences)) if number + i + 1 in chosen}
        number += len(sentences)
        kept = keep_antecedents(sentences, dropped, dedup_reference(L))
        for sentence in (s for s in sentences if s not in kept):
            log.debug(f"Redite retirée par relecture : {sentence}")
        # Une partie jamais vidée : on la garde telle quelle plutôt que de perdre un passage entier
        result.append(" ".join(kept) if kept else " ".join(sentences))
    return result


NUMBER = re.compile(r"\d+(?:(?:[.,]|\s(?=\d{3}(?!\d)))\d+)*")

def numbers(text: str) -> set[str]:
    """Nombres sous une même forme, que la source soit en français ou en anglais : « 151 000 » et
    « 151,000 » sont égaux, « 67,83 » et « 67.83 » aussi."""
    # Trois chiffres après un séparateur : des milliers ; sinon, des décimales
    return {re.sub(r"[\s.,](?=\d{3}(?!\d))", "", n).replace(",", ".") for n in NUMBER.findall(text)}

def drop_unsupported_figures(intro: str, body: list[str], L: Optional[dict] = None) -> str:
    """Les phrases de l'intro qui citent un nombre absent des parties sont récrites sans ce nombre
    (une phrase qui présente le sujet ne doit pas disparaître pour une date), ou retirées si elles
    n'ont plus de sens sans lui."""
    known = numbers("\n".join(body))
    kept = []
    for sentence in SENTENCE_END.split(intro):
        unknown = numbers(sentence) - known
        if not unknown:
            kept.append(sentence)
            continue
        rewritten = strip_figures(sentence, unknown, known, L) if L else ""
        if rewritten:
            log.info(f"Chiffre absent des parties, phrase récrite : {sentence} → {rewritten}")
            kept.append(rewritten)
        else:
            log.info(f"Chiffre absent des parties, phrase retirée : {sentence}")
    return " ".join(kept)


def strip_figures(sentence: str, unknown: set[str], known: set[str], L: dict) -> str:
    """La phrase sans ses nombres inconnus, ou une chaîne vide si le modèle n'y arrive pas."""
    if "figure_strip" not in L["prompts"]:
        return ""
    try:
        answer = call_llm(L["prompts"]["figure_strip"].format(sentence=sentence, figures=", ".join(sorted(unknown))),
                          temperature=0, max_tokens=300)
    except GenerationError:
        return ""
    new = clean_text(extract_tag(answer, "T") or "").strip()
    # Pas de nombre nouveau, rien d'ajouté : la phrase doit seulement être plus courte
    if (not new or numbers(new) - known or len(new) >= len(sentence)
            or re.search(r"\[(SUPPRIMER|DELETE)\]", answer, re.IGNORECASE)):
        return ""
    return new


# ---------------------------
# 🔎 Fact check
# ---------------------------
FIGURE_PASSAGES = 4
# La correction en lit davantage : le fait que le contrôle n'a pas vu est parfois plus loin
FIX_PASSAGES = 12
# Au-delà de cette part de mots nouveaux, la « correction » parle d'autre chose que la phrase
MAX_NEW_WORDS = 0.5
# Une correction ajoute quelques mots (un nom, un verbe) ; au-delà elle recopie autre chose que la source dit
MAX_NEW_STEMS = 5
# Une correction dont cette part des mots est déjà dans la phrase voisine la redit
NEIGHBOUR_SHARE = 0.6
# Documentation cumulée donnée au modèle : au-delà, elle ne tient plus dans son contexte
MAX_CONTEXT_CHARS = 16000
FACT_MIN_WORDS = 5
# Un chiffre, une quantité en lettres, ou un mot capitalisé qui ne débute pas la phrase (nom propre)
CHECKABLE = re.compile(
    r"\d|(?<=[\w,;:’'()«] )[A-ZÀ-ÖØ-Þ][\wÀ-ÿ'’-]+"
    r"|\b(?:deux|trois|quatre|cinq|dix|douze|vingt|cent|mille) fois\b|\b(?:tiers|quart|moitié|double|triple)\b"
    r"|\b(?:two|three|four|five|ten|twelve|twenty|hundred|thousand)(?:fold| times)\b|\b(?:third|quarter|half|twice)\b")

def merge_pages(*contexts: str) -> str:
    """Réunit des documentations sans répéter un passage, dans la limite du contexte du modèle."""
    pages = dict.fromkeys(p.strip() for c in contexts for p in re.split(r"(?m)^(?=Titre: )", c) if p.strip().startswith("Titre: "))
    kept, used = [], 0
    for page in pages:
        if used + len(page) <= MAX_CONTEXT_CHARS:
            kept.append(page + "\n")
            used += len(page)
    return "\n".join(kept)


def source_windows(sources: str) -> list[str]:
    """Découpe les sources en passages de trois phrases qui se recouvrent."""
    sentences = [s for s in re.split(SENTENCE_END.pattern + r"|\n+", sources) if s.strip()]
    return [" ".join(sentences[i:i + 3]) for i in range(0, len(sentences), 2)]

def figure_in(disputed: str, sentence: str) -> bool:
    """Le fait contesté figure-t-il dans la phrase ? En chiffres on compare les nombres, sinon le texte."""
    values = numbers(disputed)
    if values:
        return bool(values & numbers(sentence))
    return disputed.lower() in sentence.lower() or bool(sentence_stems(disputed) & sentence_stems(sentence))

def check_figures(content: str, sources: list[str], L: dict, label: str = "figure_check") -> list[dict]:
    """Phrases dont un fait (chiffre, nom, date, affirmation) n'est pas confirmé par les sources,
    avec ce qu'il faut pour les corriger."""
    windows = source_windows("\n\n".join(sources))
    if label not in L["prompts"] or not windows:
        return []
    stems = [sentence_stems(w) for w in windows]
    figures = [numbers(w) for w in windows]
    frequency = Counter(stem for s in stems for stem in s)

    doubts = []
    announcement = L.get("announcement", "")
    for position, paragraph in enumerate(content.split("\n\n")):
        sentences = SENTENCE_END.split(paragraph.strip())
        for i, sentence in enumerate(sentences):
            # Seules les phrases à fait vérifiable (chiffre, date, nom propre) sont jugées : le reste
            # (explications générales) coûte un appel au modèle par phrase et ne donne que des fausses alertes
            if len(sentence.split()) < FACT_MIN_WORDS or not CHECKABLE.search(sentence):
                continue
            # L'annonce de l'introduction parle de l'épisode : les pages web ne peuvent pas la confirmer
            if position == 0 and announcement and re.search(announcement, sentence, re.IGNORECASE):
                continue
            words, values = sentence_stems(sentence), numbers(sentence)

            # Les passages les plus proches : mots rares en commun, et surtout mêmes nombres
            def score(k: int) -> float:
                return sum(math.log(len(windows) / frequency[w]) for w in words & stems[k]) + 8 * len(values & figures[k])

            ranked = sorted(range(len(windows)), key=score, reverse=True)
            best = ranked[:FIGURE_PASSAGES]
            asked = dict(
                passages="\n---\n".join(windows[k] for k in best),
                context=" ".join(sentences[max(0, i - 2):i]) or "-",
                sentence=sentence,
            )
            prompt = L["prompts"][label].format(**asked)
            try:
                answer = call_llm(prompt, temperature=0, max_tokens=300)
            except GenerationError as e:
                log.warning(f"Fait non vérifié ({e}) : {sentence}")
                continue
            if re.search(r"\[(NON|NO)\]", answer, re.IGNORECASE):
                # Le modèle juge parfois un chiffre du contexte : l'alerte ne concerne pas cette phrase
                disputed = extract_tag(answer, "FAIT") or extract_tag(answer, "FACT")
                if disputed and not figure_in(disputed, sentence):
                    continue
                # Les balises, et ce que le modèle met entre elles, ne sont pas une explication
                reason = re.sub(r"\[([^\]/]{1,20})\][^\[]*\[/[^\]]{0,20}\]|\[[^\]]{0,20}\]", "", answer).strip()
                # Une seule phrase d'explication : ce que le modèle ajoute après (« 12/12 », un chiffre seul…) est parasite
                reason = next((p.strip() for p in re.split(r"\n\s*\n", reason) if p.strip()), "")
                log.debug(f"Fait à vérifier : {sentence}")
                following = sentences[i + 1] if i + 1 < len(sentences) else ""
                wider = "\n---\n".join(windows[k] for k in ranked[:FIX_PASSAGES])
                doubts.append({**asked, "passages": wider, "reason": reason, "following": following, "alone": len(sentences) == 1})
    return doubts

def changes_subject(sentence: str, rewritten: str) -> bool:
    """La réécriture remplace la phrase au lieu de la corriger : elle tomberait au milieu d'un autre propos."""
    stems = sentence_stems(rewritten)
    new = stems - sentence_stems(sentence)
    return bool(stems) and (len(new) / len(stems) > MAX_NEW_WORDS or len(new) > MAX_NEW_STEMS)


def talks_about_sources(sentence: str, rewritten: str, L: dict) -> bool:
    """La « correction » parle des sources elles-mêmes (« mentionné dans les sources », « la page Wikipédia… »)
    alors que la phrase d'origine n'en parlait pas : elle serait lue telle quelle à l'antenne."""
    pattern = L.get("source_talk")
    return bool(pattern and re.search(pattern, rewritten, re.IGNORECASE) and not re.search(pattern, sentence, re.IGNORECASE))


def loses_attested_name(sentence: str, rewritten: str, sources: list[str]) -> bool:
    """Un mot d'un nom propre est changé par la réécriture (« Ted Peterson » devenu « Career Peterson »)
    alors que les sources contiennent le nom d'origine : le contrôle s'est trompé de passage."""
    def names(text: str) -> list[list[str]]:
        return [run.split() for run in re.findall(r"[A-ZÀ-ÖØ-Þ][\wÀ-ÿ'’-]+(?: [A-ZÀ-ÖØ-Þ][\wÀ-ÿ'’-]+)+", text)]
    text = plain_text("\n".join(sources))
    after = names(rewritten)
    for run in names(sentence):
        full = " ".join(run)
        if re.search(rf"\b{re.escape(plain_text(full))}\b", text) and not any(full in " ".join(r) for r in after):
            # Un autre nom de la réécriture garde au moins un mot de celui-ci : il l'a altéré
            if any(set(r) & set(run) and set(r) != set(run) for r in after):
                return True
    return False


def swaps_attested_name(sentence: str, rewritten: str, sources: list[str]) -> bool:
    """La réécriture remplace un nom propre attesté dans les sources par un autre (« Cyrodiil » devenu
    « Hammerfell ») : le contrôle a lu les passages d'une autre œuvre."""
    def names(text: str) -> set[str]:
        # Le premier mot d'une phrase prend une majuscule sans être un nom
        return set(re.findall(r"(?<![.!?]\s)(?<!^)\b[A-ZÀ-ÖØ-Þ][\wÀ-ÿ'’-]{3,}", text))
    text = plain_text("\n".join(sources))
    removed = {n for n in names(sentence) - names(rewritten) if re.search(rf"\b{re.escape(plain_text(n))}\b", text)}
    return bool(removed) and bool(names(rewritten) - names(sentence))


def loses_number_bound(sentence: str, rewritten: str, L: dict) -> bool:
    """La réécriture garde un chiffre mais perd sa borne (« inférieur à 15 » devenu « 15 ») : le sens change."""
    bound = L.get("number_bound")
    if not bound:
        return False
    for found in re.finditer(rf"({bound})(\d[\d  .,]*\d|\d)", sentence, re.IGNORECASE):
        number = found.group(2)
        if number in rewritten and found.group(0).lower() not in rewritten.lower():
            return True
    return False


def repeats_neighbour(rewritten: str, doubt: dict) -> bool:
    """La « correction » redit la phrase d'avant ou d'après : le contrôle a remplacé le fait faux par celui
    d'à côté, et l'auditeur l'entendrait deux fois de suite."""
    stems = sentence_stems(rewritten)
    previous = SENTENCE_END.split(doubt["context"].strip())[-1] if doubt["context"] != "-" else ""
    for neighbour in (previous, doubt["following"]):
        other = sentence_stems(neighbour)
        if len(stems) >= MIN_SENTENCE_STEMS and other and len(stems & other) / len(stems) >= NEIGHBOUR_SHARE:
            return True
    return False


def cites_only_attested_names(sentence: str, sources: list[str]) -> bool:
    """La phrase nomme-t-elle quelqu'un, et chacun de ses noms propres est-il écrit dans les sources ?"""
    names = proper_nouns(sentence)
    text = "\n".join(sources).lower()
    return bool(names) and all(name.lower() in text for name in names)


def fix_figures(content: str, doubts: list[dict], sources: list[str], L: dict) -> tuple[str, list[tuple[str, str, Optional[str]]]]:
    """Corrige ou retire les phrases signalées. Retourne le texte et, pour chacune,
    (phrase d'origine, reproche, nouvelle phrase : vide si retirée, None si laissée telle quelle)."""
    known = numbers("\n".join(sources))
    # Un renvoi au milieu de la phrase suivante (« Bethesda met cet outil… ») compte aussi : sans antécédent il est incompréhensible
    back_reference = dedup_reference(L)
    changes = []
    for doubt in doubts:
        sentence, reason, new = doubt["sentence"], doubt["reason"], None
        try:
            prompt = L["prompts"]["figure_fix"].format(**{k: doubt[k] for k in ("passages", "context", "sentence", "following", "reason")})
            answer = call_llm(prompt, temperature=0, max_tokens=400)
        except GenerationError as e:
            log.warning(f"Phrase non corrigée ({e}) : {sentence}")
            answer = ""
        rewritten = clean_text(extract_tag(answer, "C") or "").strip()
        off_subject = bool(rewritten) and (changes_subject(sentence, rewritten) or talks_about_sources(sentence, rewritten, L)
                                           or repeats_neighbour(rewritten, doubt))
        if rewritten and not off_subject and (loses_attested_name(sentence, rewritten, sources)
                                              or swaps_attested_name(sentence, rewritten, sources)):
            # Le contrôle a comparé la phrase à des passages sans rapport : son nom est pourtant dans les sources
            log.debug(f"Fausse alerte (nom attesté retiré) : {sentence}")
            continue
        if off_subject or re.search(r"\[(SUPPRIMER|DELETE)\]", answer, re.IGNORECASE):
            # La retirer ne doit ni vider un paragraphe ni laisser un renvoi sans personne
            if not doubt["alone"] and not (back_reference and re.match(back_reference, doubt["following"])):
                new = ""
        # Tous les chiffres de la phrase sont dans les sources : le contrôle a lu la mauvaise ligne ou colonne d'un
        # tableau (l'agilité de l'Acrobate, 65, remplacée par son endurance, 47). La phrase reste telle quelle
        elif rewritten and numbers(sentence) and not numbers(sentence) - known and numbers(rewritten) != numbers(sentence):
            log.debug(f"Fausse alerte (chiffres attestés changés) : {sentence}")
            continue
        # Une réécriture qui apporte un chiffre inconnu ou qui s'étale invente à son tour
        elif (rewritten and rewritten != sentence and not numbers(rewritten) - numbers(sentence) - known
                and len(rewritten) <= 1.5 * len(sentence) + 50 and not loses_number_bound(sentence, rewritten, L)):
            new = rewritten
        elif re.search(r"\[OK\]", answer):
            log.debug(f"Fausse alerte : {sentence}")
            continue
        # Une comparaison que ni la correction ni les sources ne tiennent (« l'équivalent de la France ») est
        # souvent fausse : mieux vaut la retirer que la laisser à vérifier. Seule une phrase seule dans son paragraphe reste
        # Une attribution, une accusation ou une propriété que les sources ne confirment pas ne reste jamais dans l'audio :
        # la laisser « à vérifier à la main » reviendrait à l'affirmer
        claim = L.get("sensitive_claim")
        # sauf si les noms qu'elle cite figurent tous dans les sources : le contrôle n'a alors lu que le mauvais passage
        if new is None and claim and re.search(claim, sentence, re.IGNORECASE) and not doubt["alone"] \
                and not (back_reference and re.match(back_reference, doubt["following"])) \
                and not cites_only_attested_names(sentence, sources):
            new = ""
        comparison = L.get("comparison")
        if new is None and comparison and re.search(comparison, sentence, re.IGNORECASE) and not doubt["alone"]:
            new = ""
        if new is not None:
            pattern = re.escape(sentence) + ("" if new else r"[ \t]*")
            content = re.sub(pattern, lambda _: new, content, count=1)
        log.debug(f"Vérification : « {sentence} » → {new!r}")
        changes.append((sentence, reason, new))
    return content.strip(), changes

def is_foreign(sentence: str, L: dict) -> bool:
    """La phrase est-elle dans l'autre langue ? Jugé sur les mots courants : un titre anglais cité
    au milieu d'une phrase française ne suffit pas."""
    foreign, native = (len(re.findall(L[key], sentence, re.IGNORECASE)) for key in ("foreign_words", "native_words"))
    return foreign >= 3 and foreign > native


def translate_foreign(content: str, L: dict) -> str:
    """Traduit les phrases que le modèle a recopiées d'une source dans une autre langue."""
    if not {"foreign_words", "native_words"} <= L.keys() or "translation" not in L["prompts"]:
        return content
    for sentence in [s for p in content.split("\n\n") for s in SENTENCE_END.split(p.strip()) if is_foreign(s, L)]:
        try:
            answer = call_llm(L["prompts"]["translation"].format(sentence=sentence), temperature=0, max_tokens=400)
        except GenerationError as e:
            log.warning(f"Phrase non traduite ({e}) : {sentence}")
            continue
        translated = clean_text(extract_tag(answer, "T") or "").strip()
        if translated and not is_foreign(translated, L):
            log.info(f"Phrase traduite : {sentence} → {translated}")
            content = content.replace(sentence, translated, 1)
        else:
            log.warning(f"Phrase non traduite : {sentence}")
    return content


def figures_report(changes: list[tuple[str, str, Optional[str]]], L: dict) -> str:
    msgs = L["log_messages"]
    lines = [msgs.get("figures_report_title", "Fact check changes")]
    for sentence, reason, new in changes:
        outcome = (msgs["report_kept"] if new is None else
                   msgs["report_fixed"].format(new=new) if new else msgs["report_removed"])
        lines.append(f"- {sentence}\n  → {reason}\n  → {outcome}")
    if not changes:
        lines.append(msgs.get("figures_report_none", "-"))
    return "\n\n".join(lines) + "\n"

# Mots que la voix risque de mal lire : majuscule au milieu (GitHub, iOS), sigle, chiffre collé à des lettres (GPT-4),
# lettres ou groupes rares en français (w, k, ck, sh, ee, oo, ght)
SUSPECT_WORD = re.compile(
    r"\b(?=[\w'’-]*(?:[a-zà-ÿ][A-Z]|[A-Z]{2,}|\d[A-Za-z]|[A-Za-z]\d|(?i:[wk]|ck|sh|(?<!é)ee|oo[lmkdt]|ght)))[A-Za-zÀ-ÿ0-9][\w'’-]*"
)
# Un nombre seul, un mot d'une lettre ou un sigle de deux lettres (IA, IP) se lisent sans difficulté
PLAIN_WORD = re.compile(r"^\d+$|^\w$|^[A-Z]{2}$")
# L'élision colle « l' », « d' », « qu' »… au mot : « d'ARTEX » est le mot ARTEX
ELISION = re.compile(r"^(?:[A-Za-zÀ-ÿ]|qu|jusqu|lorsqu|puisqu)['’]")

def pronunciation_report(content: str, L: dict) -> str:
    """Les mots du texte que la voix lit peut-être mal et que le lexique « pronunciations » ne couvre pas encore,
    avec leur contexte, pour les ajouter au lexique après écoute."""
    msgs = L["log_messages"]
    known = {word.lower() for word in L.get("pronunciations", {})}
    prefixes = tuple(word[:-1].lower() for word in L.get("pronunciations", {}) if word.endswith("*"))
    found: dict[str, list[str]] = {}
    for match in SUSPECT_WORD.finditer(content):
        word = ELISION.sub("", match.group().strip("'’-"))
        if word.lower() in known or word.lower().startswith(prefixes) or PLAIN_WORD.match(word):
            continue
        context = " ".join(content[max(0, match.start() - 40):match.end() + 40].split())
        found.setdefault(word.lower(), (word, []))[1].append(context)
    lines = [msgs.get("pronunciation_report_title", "Words to check by ear (add them to \"pronunciations\" in the language file if the voice reads them wrong)")]
    for word, contexts in sorted(found.values(), key=lambda item: (-len(item[1]), item[0].lower())):
        count = f" ({len(contexts)}×)" if len(contexts) > 1 else ""
        lines.append(f"- {word}{count} : …{contexts[0]}…")
    if not found:
        lines.append(msgs.get("pronunciation_report_none", "-"))
    return "\n\n".join(lines) + "\n"

# ---------------------------
# 🧠 Main pipeline
# ---------------------------
# ---------------------------
# 🎬 Format court : fil narratif et fiches de faits
# ---------------------------
def parse_beats(raw: str, topic: str) -> list[tuple[str, str]]:
    """Les étapes de l'épisode : (question, mots-clés de recherche)."""
    beats: list[tuple[str, str]] = []
    for line in extract_tag_list(raw, "B"):
        line = re.sub(r"</?\w+>|\[/?\w*[>\]]?|\*", "", line).strip()
        question, query = (part.strip() for part in [*line.split("|", 1), ""][:2])
        question = re.sub(r"^\s*(?:\d+[\).]|[-–•])\s*", "", question)
        if len(question) > MAX_QUESTION_CHARS:
            question = question[:MAX_QUESTION_CHARS].rsplit(" ", 1)[0]
        if len(question) >= 15 and not same_question(question, [q for q, _ in beats]):
            beats.append((question, query[:200] or f"{topic} {question}"))
    return beats


def supported(fact: str, documentation: str) -> bool:
    """Un nombre que la documentation ne contient pas est inventé : la fiche est écartée."""
    return numbers(fact) <= numbers(documentation)


def generate_angle(topic: str, web_data: str, L: dict, system_prompt: str) -> tuple[str, str, list[tuple[str, str]]]:
    """(question centrale, fait d'accroche, étapes). Le fil de l'épisode, choisi d'après ce que disent les sources."""
    prompt = L["prompts"]["angle_generation"].format(topic=topic, context=web_data, beats=EPISODE_BEATS)
    fallback = L["fallback"]["outline"]
    best: tuple[str, str, list] = ("", "", [])
    for attempt in range(1, OUTLINE_TRIES + 1):
        raw = call_llm(prompt, system_prompt, temperature=0.6, max_tokens=1200)
        question = clean_text(extract_tag(raw, "Q") or "")
        hook = clean_text(extract_tag(raw, "H") or "")
        beats = parse_beats(raw, topic)
        # Une accroche dont un chiffre ne vient pas des sources ne sert à rien : elle ouvrirait l'épisode sur une erreur
        if hook and not supported(hook, web_data):
            log.warning(f"Accroche écartée, un nombre n'est pas dans les sources : {hook}")
            hook = ""
        kept = []
        for q, query in beats[:EPISODE_BEATS]:
            if question_on_topic(q, topic, L):
                kept.append((q, query))
            else:
                log.warning(f"Question hors sujet, écartée : {q}")
        if len(kept) > len(best[2]) or (len(kept) == len(best[2]) and hook and not best[1]):
            best = (question, hook, kept)
        if len(kept) >= 4 and question:
            break
        log.warning(f"Fil de l'épisode incomplet (essai {attempt}/{OUTLINE_TRIES}) : {len(kept)} étapes")
    question, hook, beats = best
    if len(beats) < 3:
        log.warning("Fil de l'épisode invalide, plan par défaut.")
        beats = [(q, f"{topic} {q}") for q in fallback]
    return question or topic, hook, beats


def extract_facts(topic: str, beat: str, documentation: str, used: list[str], L: dict, system_prompt: str, known: str = "", rules: str = "") -> list[str]:
    """Fiches de faits d'une étape : des phrases autonomes tirées de la documentation, sans nombre inventé
    (`known` : la documentation générale du sujet, que le modèle voit aussi dans son prompt système)
    et sans redite des étapes précédentes. La première fiche est la plus marquante."""
    already = "\n".join(f"- {f}" for f in used) or "-"
    raw = call_llm(L["prompts"]["fact_cards"].format(topic=topic, beat=beat, context=documentation, used=already, count=MAX_BEAT_FACTS,
                                                   rules=L["prompts"]["fact_rules"].format(rules=rules) if rules and "fact_rules" in L["prompts"] else ""),
                   system_prompt, temperature=0.2, max_tokens=1600)
    facts: list[str] = []
    proposed = extract_tag_list(raw, "F")
    dropped = {"courtes": 0, "chiffre": 0, "doublon": 0}
    for card in proposed:
        card = clean_text(card).lstrip("*-• ").strip()
        if len(card.split()) < 5:
            dropped["courtes"] += 1
            continue
        if not supported(card, f"{documentation}\n{known}"):
            log.debug(f"Fiche écartée, un nombre n'est pas dans la documentation : {card}")
            dropped["chiffre"] += 1
            continue
        stems = word_stems(card)
        if any(len(stems & other) / max(1, len(stems | other)) >= SAME_FACT_SHARE for other in map(word_stems, [*used, *facts])):
            log.debug(f"Fiche écartée, déjà dite : {card}")
            dropped["doublon"] += 1
            continue
        facts.append(card)
    log.debug(f"Fiches pour « {beat} » : {len(proposed)} proposées, {len(facts)} gardées "
              f"(écartées : {dropped['courtes']} trop courtes, {dropped['chiffre']} chiffre inventé, {dropped['doublon']} doublon)"
              + ("" if proposed else f" ; réponse sans fiche : {raw[:200]!r}"))
    return facts[:MAX_BEAT_FACTS]


def facts_on_topic(topic: str, central: str, beat: str, facts: list[str], L: dict) -> bool:
    """Les fiches parlent-elles du sujet de l'épisode, et pas d'un domaine voisin ou d'un homonyme ?"""
    if "facts_check" not in L["prompts"]:
        return True
    answer = call_llm(L["prompts"]["facts_check"].format(topic=topic, central=central, beat=beat,
                                                         facts="\n".join(f"- {f}" for f in facts)), temperature=0, max_tokens=250)
    log.debug(f"Fiches dans le sujet ? {answer}")
    return not re.search(r"\[(NON|NO)\]", answer, re.IGNORECASE)


def document_beat(topic: str, central: str, beat: tuple[str, str], used: list[str], web_data: str, wiki_lang: str, L: dict, system_prompt: str,
                  required: bool = False) -> Optional[tuple[list[str], str]]:
    """(fiches, documentation) d'une étape, ou None si les sources n'y répondent pas.
    Une seconde recherche, plus large, avant d'abandonner."""
    question, query = beat
    subject = " ".join(sorted(proper_nouns(topic))) or topic.split(":")[0].strip()
    search = dict(wiki_lang=wiki_lang, topic=topic, max_sources=BEAT_SOURCES)
    data = get_section_context(query, fallback=subject, default=web_data, question=question, **search)
    facts = extract_facts(topic, question, data, used, L, system_prompt, web_data)
    if len(facts) < MIN_BEAT_FACTS:
        more = get_web_context(f"{subject} {search_keywords(question)}", default="", focus=question, **search)
        if more:
            data = merge_pages(more, data, web_data)
            facts = extract_facts(topic, question, data, used, L, system_prompt, web_data)
    if len(facts) >= MIN_BEAT_FACTS or (required and facts):
        if required or facts_on_topic(topic, central, question, facts, L):
            return facts, data
        log.warning(f"Fiches hors sujet, partie écartée : {question}")
    return None


def localize_numbers(text: str, L: dict) -> str:
    """En français la virgule marque les décimales : « 74.7 » devient « 74,7 » (« 1.000 » reste un millier)."""
    if not L.get("locale", "").startswith("fr"):
        return text
    return re.sub(r"(?<![\d.,])(\d{1,3})\.(\d{1,2}|\d{4,})(?![\d.])", r"\1,\2", text)


def beat_words(facts: list[str], cap: int, floor: int = 120) -> str:
    """Longueur demandée : proportionnelle aux faits, pour qu'une étape peu documentée ne soit pas gonflée de généralités.
    `floor` : la longueur minimale, plus haute au format long, où des étapes maigres s'additionnent."""
    high = min(cap, max(floor + 80, 60 * len(facts)))
    return f"{min(max(floor, 40 * len(facts)), high - 80)} à {high}"


def generate_beat(topic: str, central: str, beat: str, facts: list[str], position: tuple[int, int], previous: str,
                  upcoming: str, opening: str, L: dict, system_prompt: str, rules: str = "", cap: int = BEAT_CAP, covered: str = "", floor: int = 120,
                  part_end: bool = False, part_start: str = "") -> str:
    """Une étape du récit, écrite à partir de ses seules fiches. `previous` : ce qui vient d'être dit,
    `upcoming` : l'étape suivante, `opening` : l'accroche que l'introduction racontera.
    `part_end` : l'étape clôt une grande partie ; `part_start` : l'étape ouvre la grande partie qui répond à cette question.
    Ces frontières reçoivent une transition marquée, là où les sous-parties d'une même partie s'enchaînent sans rupture."""
    number, total = position
    prompt = L["prompts"]["beat_generation"].format(
        topic=topic, central=central, beat=beat, number=number, total=total, words=beat_words(facts, cap, floor),
        covered=L["prompts"]["beat_covered"].format(text=covered) if covered else "",
        facts="\n".join(f"- {f}" for f in facts),
        previous=(L["prompts"]["beat_previous_part"].format(text=previous, question=part_start) if previous and part_start
                  else L["prompts"]["beat_previous"].format(text=previous) if previous
                  else L["prompts"]["beat_first"] if opening else L["prompts"]["beat_start"]),
        upcoming="\n".join(filter(None, [
            (L["prompts"]["beat_upcoming_part"] if part_end else L["prompts"]["beat_upcoming"]).format(question=upcoming) if upcoming else L["prompts"]["beat_last"],
            L["prompts"]["writing_rules_label"].format(rules=rules) if rules else ""])),
        style=L["target_style"])
    raw = call_llm(prompt, system_prompt, temperature=0.7, max_tokens=1600)
    return clean_text(extract_tag(raw, "P") or raw)


def choose_hook(topic: str, central: str, candidates: list[str], L: dict) -> str:
    """La fiche la plus marquante et la plus proche du sujet parmi les premières de chaque étape, ou « » si le modèle n'en choisit pas."""
    # Répartis sur tout l'épisode : les vingt premiers ne viendraient que de ses premières parties
    if len(candidates) > 20:
        candidates = [candidates[i * len(candidates) // 20] for i in range(20)]
    if not candidates:
        return ""
    listing = "\n".join(f"{i}. {c}" for i, c in enumerate(candidates, 1))
    raw = call_llm(L["prompts"]["hook_choice"].format(topic=topic, central=central, cards=listing), temperature=0.2, max_tokens=200)
    found = re.search(r"\[H\]\s*(\d+)", raw)
    return candidates[int(found[1]) - 1] if found and 1 <= int(found[1]) <= len(candidates) else ""


def generate_cold_open(topic: str, central: str, hook: str, body: list[str], L: dict, system_prompt: str) -> str:
    prompt = L["prompts"]["cold_open"].format(topic=topic, central=central, hook=hook or "-",
                                              script="\n\n".join(body), style=L["target_style"])
    raw = call_llm(prompt, system_prompt, temperature=0.8, max_tokens=700)
    return localize_numbers(clean_text(extract_tag(raw, "I") or raw), L)


def generate_closing(topic: str, central: str, ideas: list[dict], L: dict, system_prompt: str, by_part: Optional[list[str]] = None) -> str:
    """`by_part` : les idées regroupées sous la question de leur partie (format long), pour ne pas prêter à un jeu ce qu'un autre a fait."""
    points = "\n\n".join(by_part) if by_part else "\n".join(f"- {s['ideas']}" for s in ideas if s.get("ideas"))
    prompt = L["prompts"]["closing"].format(topic=topic, central=central, key_points=points, style=L["target_style"])
    raw = call_llm(prompt, system_prompt, temperature=0.5, max_tokens=700)
    return localize_numbers(clean_text(extract_tag(raw, "C") or raw), L)


def keep_opening(intro: str, body: list[str], L: dict) -> str:
    """Le corps fait foi, mais la première phrase de l'introduction est l'accroche : elle ne saute jamais."""
    first, *rest = SENTENCE_END.split(intro.strip(), maxsplit=1)
    return " ".join(filter(None, [first, drop_repeats_keeping_some(rest[0], body, dedup_reference(L)) if rest else ""]))


def generate_full_content(topic: str, L: dict, seed_topic: str = "", sources: Optional[list[str]] = None) -> str:
    """`sources` reçoit la documentation donnée au modèle, pour pouvoir vérifier le texte ensuite."""
    sources = [] if sources is None else sources
    msgs = L["log_messages"]

    locale = L.get("locale", "en_US")
    date = format_date(now, format='MMMM yyyy', locale=locale).capitalize()
    wiki_lang = locale.split("_")[0]
    web_data = get_web_context(topic, current_date=date, fallback=seed_topic or search_keywords(topic), wiki_lang=wiki_lang,
                               topic=topic, max_sources=EPISODE_SOURCES)
    # Sans source, le fil serait écrit à l'aveugle et tout l'épisode le suivrait
    if web_data == NO_WEB_DATA:
        raise GenerationError(f"Aucune source web pour « {topic} » : génération arrêtée, relancez plus tard")
    sources.append(f"=== {topic} ===\n{web_data}")
    system_date = L["prompts"]["system_date"].format(date=date)
    system_prompt = system_date + L["prompts"]["system_data"].format(context=web_data)

    log.info(msgs["generating_outline"])
    central, hook, beats = generate_angle(topic, web_data, L, system_prompt)
    log.debug(f"Question centrale : {central}")
    log.debug(f"Accroche : {hook}")
    log.debug(f"Étapes : {beats}")

    # Toute la documentation d'abord : une étape sautée ne doit être annoncée nulle part.
    # L'accroche appartient à l'introduction, les étapes ne la reprennent pas
    used: list[str] = [hook] if hook else []
    documented: list[tuple[str, list[str]]] = []
    for i, beat in enumerate(beats):
        found = document_beat(topic, central, beat, used, web_data, wiki_lang, L, system_date + L["prompts"]["system_data"].format(context=web_data), required=not i)
        if not found:
            log.warning(msgs["skipping_section"].format(section=beat[0]))
            continue
        facts, data = found
        sources.append(f"=== {beat[0]} ===\n{data}")
        used += facts
        documented.append((beat[0], facts))

    # L'accroche promet un événement : une étape doit le raconter, sinon l'épisode ne tient pas sa promesse
    if hook and "hook_beat" in L["prompts"]:
        hook_stems = word_stems(hook) - word_stems(topic)
        covered = any(len(hook_stems & word_stems(" ".join([q, *facts]))) >= HOOK_COVERAGE_STEMS for q, facts in documented)
        if not covered:
            subject = " ".join(sorted(proper_nouns(topic))) or topic.split(":")[0].strip()
            extra = (L["prompts"]["hook_beat"].format(hook=hook.rstrip(".")),
                     " ".join([subject, *sorted(proper_nouns(hook))])[:200])
            found = document_beat(topic, central, extra, used, web_data, wiki_lang, L, system_date + L["prompts"]["system_data"].format(context=web_data))
            if found:
                log.info(f"Étape ajoutée pour l'accroche : {extra[0]}")
                sources.append(f"=== {extra[0]} ===\n{found[1]}")
                used += found[0]
                documented.insert(min(2, len(documented)), (extra[0], found[0]))
            else:
                log.warning("Aucune documentation pour l'événement de l'accroche")

    # Sans accroche valable dans les sources, l'ouverture reprendrait un fait que le corps raconte aussi : on la prend dans les fiches
    if not hook:
        hook = choose_hook(topic, central, [facts[0] for _, facts in documented], L)
        if hook:
            documented = [(q, [f for f in facts if f != hook] or facts) for q, facts in documented]
            log.debug(f"Accroche tirée des fiches : {hook}")

    sections: list[str] = []
    ideas: list[dict] = []
    for i, (question, facts) in enumerate(documented):
        log.info(msgs["generating_section"].format(i=i + 1, total=len(documented), section=question))
        upcoming = documented[i + 1][0] if i + 1 < len(documented) else ""
        text = generate_beat(topic, central, question, facts, (i + 1, len(documented)), sections[-1].split("\n\n")[-1] if sections else "",
                             upcoming, hook, L, system_date, covered="\n".join(x["ideas"] for x in ideas)[-MAX_COVERED:])
        # L'introduction raconte l'accroche : le corps ne la redit pas
        text = drop_repeated_sentences(text, [*sections, hook] if hook else sections, back_reference=dedup_reference(L)) or text
        sections.append(text)
        ideas.append(resume_section(text, L))

    # L'introduction vient après les étapes : elle n'annonce et ne cite que ce qu'elles disent
    log.info(msgs["generating_intro"])
    intro = generate_cold_open(topic, central, hook, sections, L, system_prompt)
    intro = drop_unsupported_figures(intro, [*sections, hook], L)

    log.info(msgs["generating_conclusion"])
    conclusion = generate_closing(topic, central, ideas, L, system_prompt)

    # Le corps fait foi : l'introduction et la conclusion perdent ce qu'il a déjà dit
    conclusion = drop_repeats_keeping_some(conclusion, [intro, *sections], dedup_reference(L))
    intro = keep_opening(intro, sections, L)
    sections.insert(0, intro)
    sections.append(conclusion)

    log.info(msgs.get("removing_repeats", "Removing repeated passages..."))
    sections = remove_repeated_passages(sections, L)

    return "\n\n".join(sections)

# ---------------------------
# 📚 Long format
# ---------------------------
def word_count(text: str) -> int:
    return len(text.split())


def split_pages(context: str) -> list[str]:
    return [p.strip() for p in re.split(r"(?m)^(?=Titre: )", context) if p.strip().startswith("Titre: ")]


def rank_pages(pages: list[str], focus: str) -> list[str]:
    """Les pages qui partagent le plus de mots rares avec la question, les autres écartées."""
    stems = [word_stems(page) for page in pages]
    wanted = word_stems(focus) - word_stems(FILLER_WORDS)
    weights = {w: math.log(1 + len(pages) / (1 + sum(w in s for s in stems))) for w in wanted}
    scores = [sum(weights[w] for w in wanted & s) for s in stems]
    return [pages[i] for i in sorted(range(len(pages)), key=scores.__getitem__, reverse=True) if scores[i]]


def find_related_subjects(topic: str, documentation: str, L: dict) -> list[tuple[str, str]]:
    """(nom, mots-clés) des sujets liés que les pages citent et qui méritent leur propre recherche."""
    prompt = L["prompts"]["related_subjects"].format(topic=topic, context=documentation, count=MAX_RELATED_SUBJECTS)
    documented, main = plain_text(documentation), plain_text(topic)
    related = {}
    for line in extract_tag_list(call_llm(prompt, temperature=0.2, max_tokens=600), "S"):
        name, query = (part.strip() for part in [*line.split("|", 1), ""][:2])
        key = plain_text(name)
        # Un nom absent des pages est une invention ; un nom déjà dans le titre a sa recherche
        if key and key in documented and key not in main:
            related.setdefault(key, (name, query or f"{name} {topic}"))
    return list(related.values())[:MAX_RELATED_SUBJECTS]


def mention(name: str, documentation: str, limit: int = 300) -> str:
    """La première phrase de la documentation qui cite le nom : « l'homme » ne veut rien dire seul, il
    désigne l'âme et l'intellect dans un traité, les actes humains dans un autre."""
    key = plain_text(name)
    for sentence in SENTENCE_END.split(documentation):
        if key in plain_text(sentence):
            return " ".join(sentence.split())[:limit]
    return ""


def research_related(topic: str, web_data: str, wiki_lang: str, L: dict,
                     divisions: list[str] = (), own: int = 0) -> list[str]:
    """Pages sur le sujet et sur les sujets voisins qu'elles citent. Quand le sujet n'est qu'une partie
    d'un ensemble, un sujet voisin traité dans une autre partie (ses lois, pour une œuvre dont le sujet
    est le premier tome) est écarté : il emmènerait l'épisode hors des limites du sujet."""
    library = split_pages(web_data)
    for name, query in find_related_subjects(topic, web_data, L):
        if not related_belongs(name, f"{query} : {mention(name, web_data)}", topic, divisions, own, L):
            log.info(L["log_messages"]["related_dropped"].format(subject=name))
            continue
        log.info(L["log_messages"]["related_subject"].format(subject=name))
        # La page doit citer le sujet voisin (« sur » devant : sa majuscule le marque comme nom propre)
        found = get_web_context(query, default="", max_sources=MAX_SOURCES_PER_SUBJECT,
                                wiki_lang=wiki_lang, topic=f"sur {name}")
        library += split_pages(found)
    return list(dict.fromkeys(library))


def same_question(question: str, others: list[str]) -> bool:
    stems = word_stems(question)
    return any(len(stems & other) / max(1, len(stems | other)) >= SAME_QUESTION_SHARE
               for other in map(word_stems, others))


def topic_scope(topic: str, wiki_lang: str) -> str:
    """Passages de Wikipédia sur la composition du sujet : ce qu'il contient, et ce qui appartient
    au reste de l'ensemble dont il fait partie. Le modèle seul ne le sait pas assez."""
    seen: set[str] = set()
    passages = []
    for query in dict.fromkeys(q for q in (search_keywords(topic), topic) if q):
        article = search_wikipedia(query, wiki_lang, seen)
        if article:
            title, href, text = article
            seen.add(unquote(href))
            passages.append(f"Titre: {title}\n" + relevant_excerpt(text.strip(), f"{topic} {SCOPE_WORDS}", MAX_SCOPE_CHARS))
    return "\n\n".join(passages) or "-"


def topic_divisions(topic: str, scope: str, L: dict) -> tuple[list[str], int]:
    """(divisions de l'ensemble dont le sujet fait partie, numéro de celle qu'est le sujet).
    Liste vide quand le sujet n'est pas une partie d'un ensemble, ou qu'on ne sait pas laquelle."""
    raw = call_llm(L["prompts"]["topic_divisions"].format(topic=topic, scope=scope), temperature=0, max_tokens=500)
    divisions = extract_tag_list(raw, "E")
    own = re.search(r"\d+", extract_tag(raw, "S") or "")
    log.debug(f"Divisions de l'ensemble : {divisions}, sujet : {own and own.group()}")
    if len(divisions) < 2 or not own or not 1 <= int(own.group()) <= len(divisions):
        return [], 0
    return divisions, int(own.group())


def subpart_serves_part(sub: str, part: str, goal: str, topic: str, L: dict) -> bool:
    """La sous-partie répond-elle à sa partie, ou s'attarde-t-elle sur un détail que le sujet ne fait que
    contenir (une guerre de l'univers d'un jeu, dans l'histoire de ce jeu) ? Seul un « non » l'écarte."""
    if "subpart_check" not in L["prompts"]:
        return True
    answer = call_llm(L["prompts"]["subpart_check"].format(topic=topic, part=part, goal=goal, question=sub),
                      temperature=0, max_tokens=200)
    log.debug(f"Sous-partie dans sa partie ? {sub} → {answer}")
    return not re.search(r"\[(NON|NO)\]", answer, re.IGNORECASE)


def split_goal(goal: str, L: dict) -> tuple[str, str]:
    """(contenu, consignes de rédaction) de l'objectif d'une partie. Le contenu dit quoi expliquer ; les consignes
    disent ce qu'on omet ou comment on le traite (« sans mode d'emploi ») : le modèle en ferait des faits à affirmer.
    Dans le doute, tout reste du contenu."""
    if "goal_split" not in L["prompts"]:
        return goal, ""
    try:
        raw = call_llm(L["prompts"]["goal_split"].format(goal=goal), temperature=0, max_tokens=300)
    except GenerationError:
        return goal, ""
    content = (extract_tag(raw, "C") or "").strip()
    rules = (extract_tag(raw, "R") or "").strip()
    # Un contenu vide, ou une réponse sans balises : l'objectif est gardé tel quel
    return (content, "" if rules.lower() in ("-", "aucune", "none") else rules) if content else (goal, "")


def same_asked(question: str, accepted: list[str], goal: str, L: dict) -> bool:
    """La question redemande-t-elle ce qu'une sous-partie déjà retenue demande ? Des synonymes (« étrangeté »,
    « altérité ») échappent à la comparaison des mots. Seul un « oui » l'écarte ; deux questions qui
    couvrent des éléments différents de l'objectif de la partie sont différentes, même sur un même thème."""
    if not accepted or "same_asked" not in L["prompts"]:
        return False
    listed = "\n".join(f"- {q}" for q in accepted)
    answer = call_llm(L["prompts"]["same_asked"].format(question=question, accepted=listed, goal=goal), temperature=0, max_tokens=200)
    log.debug(f"Même question ? {question} → {answer}")
    return bool(re.search(r"\[(OUI|YES)\]", answer, re.IGNORECASE))


def part_belongs(question: str, goal: str, topic: str, divisions: list[str], own: int, L: dict) -> bool:
    """Le thème est-il traité dans la division qu'est le sujet ? Le modèle ne donne qu'un numéro :
    interrogé par oui ou non, il accepte « Prima secundae » dans la « Prima pars »."""
    if not divisions:
        return True
    listed = "\n".join(f"{i}. {name}" for i, name in enumerate(divisions, 1))
    answer = call_llm(L["prompts"]["plan_check"].format(topic=topic, question=question, goal=goal, divisions=listed),
                      temperature=0, max_tokens=300)
    log.debug(f"Partie dans le sujet ? {question} → {answer}")
    found = re.search(r"\d+", extract_tag(answer, "D") or "")
    return not found or int(found.group()) == own


def related_belongs(name: str, context: str, topic: str, divisions: list[str], own: int, L: dict) -> bool:
    """Un sujet voisin reste si la division du sujet en traite, même en partie : le modèle donne tous
    les numéros concernés. Un seul numéro écartait « le Fils » (le Christ de la dernière partie)
    alors que les personnes divines sont dans la première."""
    if not divisions:
        return True
    listed = "\n".join(f"{i}. {division}" for i, division in enumerate(divisions, 1))
    answer = call_llm(L["prompts"]["related_check"].format(topic=topic, name=name, context=context, divisions=listed),
                      temperature=0, max_tokens=300)
    log.debug(f"Sujet lié dans le sujet ? {name} → {answer}")
    numbers_found = re.findall(r"\d+", extract_tag(answer, "D") or "")
    return not numbers_found or own in {int(n) for n in numbers_found}


def generate_long_outline(topic: str, L: dict, system_prompt: str, theme: str = "", scope: str = "-",
                          divisions: Optional[list[str]] = None, own: int = 0) -> tuple[str, list[tuple[tuple[str, str, str], dict]]]:
    """(question centrale, [(partie, rôle)]) : un plan de dissertation propre au sujet, et non
    les cinq rôles fixes du format court."""
    prompt = L["prompts"]["long_outline"].format(topic=topic, theme=theme or topic)
    prompt += L["prompts"]["plan_scope"].format(scope=scope)
    if divisions is None:
        divisions, own = topic_divisions(topic, scope, L) if scope != "-" else ([], 0)
    verdicts: dict[str, bool] = {}
    rejected: list[str] = []
    best: tuple[str, list] = ("", [])
    for attempt in range(1, OUTLINE_TRIES + 1):
        # Le plan entier est redemandé : remplacer une partie seule casserait la progression
        avoid = L["prompts"]["plan_rejected"].format(rejected="\n".join(f"- {q}" for q in rejected)) if rejected else ""
        raw = call_llm(prompt + avoid, system_prompt, temperature=0.6, max_tokens=1200)
        proposed = parse_outline(raw, topic)[:PARTS]
        plan, seen = [], []
        for question, query, goal in proposed:
            if question not in verdicts:
                verdicts[question] = (question_on_topic(question, topic, L)
                                      and part_belongs(question, goal or question, topic, divisions, own, L))
            if not verdicts[question] or same_question(question, seen):
                log.warning(f"Question hors sujet ou redite, écartée : {question}")
                rejected.append(question)
                continue
            seen.append(question)
            plan.append(((question, query, ""), {"goal": goal or question, "search": query}))
        central = (extract_tag(raw, "Q") or "").strip()
        if len(plan) > len(best[1]):
            best = (central, plan)
        if len(plan) == PARTS:
            break
        log.warning(f"Plan incomplet : {len(plan)} parties sur {PARTS} (essai {attempt}/{OUTLINE_TRIES})")

    if len(best[1]) >= 3:
        return best
    log.warning("Outline invalide, using default.")
    return "", list(zip(generate_outline(topic, L, system_prompt, theme), L["roles"]))


def read_plan(path: str) -> list[tuple[str, str, str]]:
    """Parties fournies par l'utilisateur, une par ligne : « question | mots-clés | ce qu'elle
    explique », les deux derniers facultatifs. Lignes vides et commentaires « # » ignorés."""
    parts = []
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = re.sub(r"^\s*(?:[-*]|\d+[.)])\s+", "", line.strip())
            if not line or line.startswith("#"):
                continue
            question, query, goal = (field.strip() for field in [*line.split("|", 2), "", ""][:3])
            if question:
                parts.append((question, query, goal))
    return parts


def source_of(page: str) -> str:
    found = re.search(r"(?m)^Source: (.+)$", page)
    # Une même adresse s'écrit avec « %3A » ou « : » selon la source : on compare sans ces codes
    # La version mobile d'un article de Wikipédia est le même article
    return re.sub(r"(://\w+)\.m\.", r"\1.", unquote(found.group(1))) if found else page


def focus_page(page: str, focus: str, limit: int = SHARED_PAGE_CHARS) -> str:
    """La page réduite à ce qui répond au sujet, avec son titre et son adresse. Donnée entière à chaque
    sous-partie, l'article d'un jeu leur fait redire à toutes les mêmes faits."""
    head = re.match(r"(?:(?:Titre|Source|Date): .*\n)+", page)
    start = head.end() if head else 0
    return page[:start] + relevant_excerpt(page[start:].strip(), focus, limit) + "\n"


def research_part(topic: str, part: tuple[str, str, str], role: dict, library: list[str], wiki_lang: str, L: dict) -> list[str]:
    """Les pages d'une partie, cherchées avant d'en choisir les sous-parties : une recherche pour la partie,
    puis une pour chaque chose que son objectif liste. Les sous-parties se choisissent dans ce qui est trouvé,
    et non l'inverse : une question posée d'abord se heurte à une recherche qui échoue ou rend d'autres pages."""
    question, query, _ = part
    search = dict(default="", wiki_lang=wiki_lang, topic=topic)
    # Le modèle traduit chaque chose de l'objectif en recherche : les pages sont surtout en anglais, et une
    # recherche en français accolée à un nom anglais ne rend presque rien
    queries = []
    if "part_searches" in L["prompts"]:
        raw = call_llm(L["prompts"]["part_searches"].format(topic=topic, part=question, goal=role["goal"], keywords=query,
                                                            count=PART_SEARCHES), temperature=0.2, max_tokens=300)
        queries = [q.strip() for q in extract_tag_list(raw, "R") if len(q.split()) >= 2][:PART_SEARCHES]
    # Les articles Wikipédia du sujet de la partie d'abord : l'API répond quand les moteurs de recherche ne
    # rendent rien, et l'article d'un jeu décrit son déroulement et sa réception
    pages, seen_articles = [], set()
    for lang in dict.fromkeys(lang for lang in (wiki_lang, "en") if lang):
        article = search_wikipedia(query, lang, seen_articles)
        if article and names_subject(f"{article[0]}\n{article[2]}", proper_nouns(topic), topic):
            title, href, text = article
            seen_articles.add(unquote(href))
            excerpt = relevant_excerpt(text.strip(), f"{question} {role['goal']}")
            if len(excerpt) >= 80:
                pages.append(f"Titre: {title}\nSource: {href}\n{excerpt}\n")
    # Repli sur le sujet de la partie, pas sur le titre de l'épisode : « Rétrospective de la saga » ne rend rien
    anchor = " ".join(query.split()[:3])
    pages += split_pages(get_section_context(query, fallback=anchor, question=question, **search))
    for item in queries:
        words = item.split()
        found = get_web_context(item, default="", max_sources=MAX_SOURCES, focus=f"{question} {item}", wiki_lang="en", topic=topic)
        # Une recherche trop longue ne rend rien : on garde le nom du jeu et les premiers mots
        if found == "" and len(words) > 3:
            found = get_web_context(" ".join(words[:3]), default="", max_sources=MAX_SOURCES,
                                    focus=f"{question} {item}", wiki_lang="en", topic=topic)
        pages += split_pages(found)
    # Une page ne compte qu'une fois, même trouvée par plusieurs recherches
    unique: dict[str, str] = {}
    for page in pages:
        unique.setdefault(source_of(page), page)
    pages = list(unique.values())
    if len(pages) < MIN_PART_PAGES:
        pages += [p for p in rank_pages(library, f"{question} {query}") if source_of(p) not in unique]
    return pages


def plan_subparts(topic: str, part: tuple[str, str, str], role: dict, other_parts: list[str], taken: list[str],
                  library: list[str], wiki_lang: str, system_date: str, L: dict,
                  count: int = SUBPARTS, divisions: list[str] = (), own: int = 0,
                  check_strays: bool = True) -> list[tuple[str, str, str]]:
    """(question, notions, documentation) des `count` sous-parties d'une partie, dans un ordre logique.
    La partie est d'abord recherchée à fond (research_part) : le modèle propose ses sous-parties d'après ces
    pages, et chacune reçoit celles qui lui répondent le mieux. Quand le sujet n'est qu'une division d'un
    ensemble, une sous-partie qui relève d'une autre est écartée."""
    question, query, _ = part
    search = dict(default="", wiki_lang=wiki_lang, topic=topic)
    pages = research_part(topic, part, role, library, wiki_lang, L)
    log.info(L["log_messages"]["part_researched"].format(pages=len(pages)))
    part_data = merge_pages(*pages)
    system_prompt = system_date + L["prompts"]["system_data"].format(context=part_data)

    # Contrôles par sous-partie : la division, la dérive et le doublon, de petits appels sans documentation
    documented, seen, used = [], list(taken), set()
    for _ in range(SUBPART_ROUNDS):
        prompt = L["prompts"]["subpart_outline"].format(
            topic=topic, part=question, count=count,
            goal=role["goal"] + (L["prompts"]["outline_rules"].format(rules=role["rules"]) if role.get("rules") else ""),
            others="\n".join(f"- {q}" for q in other_parts),
            taken="\n".join(f"- {q}" for q in seen) or "-")
        raw = call_llm(prompt, system_prompt, temperature=0.5, max_tokens=1200)
        for sub, sub_query, points in parse_outline(raw, topic):
            if len(documented) == count:
                break
            if same_question(sub, seen):
                continue
            seen.append(sub)
            if not part_belongs(sub, points or sub, topic, divisions, own, L):
                log.info(L["log_messages"]["subpart_dropped"].format(section=sub))
                continue
            # Avec un plan fourni : le contrôle écartait à tort des sous-parties que l'objectif de la partie citait
            if check_strays and not subpart_serves_part(sub, question, role["goal"], topic, L):
                log.info(L["log_messages"]["subpart_strays"].format(section=sub))
                continue
            # Avec un plan fourni : le juge rapprochait des sous-parties qui traitent deux éléments différents de l'objectif
            if check_strays and same_asked(sub, [d[0] for d in documented], role["goal"], L):
                log.info(L["log_messages"]["subpart_same_asked"].format(section=sub))
                continue
            # Les pages de la partie qui répondent le mieux ; une recherche propre seulement si presque aucune ne
            # convient. La sous-partie n'est jamais écartée faute de documentation : elle vient de ces pages
            # Chaque page va d'abord à la sous-partie qu'elle sert le mieux : données à toutes, elles diraient
            # les mêmes choses dans chacune. Seule la première page (l'article du sujet) reste commune
            ranked = rank_pages(pages, f"{sub} {sub_query}")
            ranked = [p for p in ranked if source_of(p) != source_of(pages[0])]
            best = [p for p in ranked if source_of(p) not in used][:SUBPART_PAGES]
            if len(best) < MIN_SUBPART_PAGES:
                best += [p for p in ranked if p not in best][:MIN_SUBPART_PAGES - len(best)]
            if len(best) < MIN_SUBPART_PAGES:
                best = split_pages(get_section_context(sub_query, fallback=f"{topic} {role['search']}", question=sub, **search)) + best
            used.update(source_of(p) for p in best)
            documented.append((sub, points, merge_pages(*best, *(focus_page(p, f"{sub} {sub_query}") for p in pages[:1]))))
        if len(documented) == count:
            break
    return documented


def log_duration(step: str, since: float, L: dict) -> float:
    """Écrit la durée d'une étape et rend l'heure où la suivante commence."""
    now_ = time.monotonic()
    msgs = L["log_messages"]
    log.info(msgs["step_time"].format(step=msgs[step], minutes=f"{(now_ - since) / 60:.1f}"))
    return now_


MIN_PARAGRAPH_WORDS = 30

def merge_short_paragraphs(text: str, minimum: int = MIN_PARAGRAPH_WORDS) -> str:
    """Rattache à son voisin un paragraphe trop court (une phrase d'enchaînement restée seule) : lue à voix haute, elle ferait une coupure."""
    merged: list[str] = []
    carry = ""
    for paragraph in (p.strip() for p in text.split("\n\n") if p.strip()):
        if carry:
            paragraph, carry = f"{carry} {paragraph}", ""
        if len(paragraph.split()) < minimum:
            if merged:
                merged[-1] += " " + paragraph
            else:
                carry = paragraph
        else:
            merged.append(paragraph)
    if carry:
        merged.append(carry)
    return "\n\n".join(merged)


def generate_long_content(topic: str, L: dict, seed_topic: str = "", sources: Optional[list[str]] = None,
                          parts: Optional[list[tuple[str, str, str]]] = None, subparts: int = SUBPARTS) -> str:
    """Introduction, parties de `subparts` sous-parties reliées par des transitions, conclusion."""
    count = subparts   # `subparts` désigne plus bas les sous-parties d'une partie
    sources = [] if sources is None else sources
    msgs = L["log_messages"]
    started = time.monotonic()

    locale = L.get("locale", "en_US")
    date = format_date(now, format='MMMM yyyy', locale=locale).capitalize()
    wiki_lang = locale.split("_")[0]
    web_data = get_web_context(topic, current_date=date, fallback=seed_topic or search_keywords(topic),
                               max_sources=LONG_TOPIC_SOURCES, wiki_lang=wiki_lang, topic=topic)
    if web_data == NO_WEB_DATA:
        raise GenerationError(f"Aucune source web pour « {topic} » : génération arrêtée, relancez plus tard")
    web_data = merge_pages(web_data)
    global degraded_search_allowed
    degraded_search_allowed = True
    system_date = L["prompts"]["system_date"].format(date=date)
    system_prompt = system_date + L["prompts"]["system_data"].format(context=web_data)

    log.info(msgs["researching_related"])
    scope = topic_scope(topic, wiki_lang)
    divisions, own = topic_divisions(topic, scope, L) if scope != "-" else ([], 0)
    # Le plan de l'utilisateur dit ce que chaque partie traite : les sujets voisins du titre (un moteur de jeu,
    # un éditeur) l'emmèneraient ailleurs. Chaque partie cherche ses pages ; celles du titre ne servent qu'en secours
    library = split_pages(web_data) if parts else research_related(topic, web_data, wiki_lang, L, divisions, own)
    recorded: set[str] = set()

    def record(title: str, pages: list[str]) -> None:
        """Chaque page n'est consignée qu'une fois, même si elle sert à plusieurs sous-parties."""
        fresh = [p for p in pages if p not in recorded]
        recorded.update(fresh)
        if fresh:
            sources.append(f"=== {title} ===\n" + "\n\n".join(fresh))

    record(topic, library)

    if parts:
        # Le plan de l'utilisateur est suivi tel quel : ni contrôle, ni remplacement
        central = ""
        outline = []
        for q, query, goal in parts:
            content, rules = split_goal(goal, L) if goal else (q, "")
            outline.append(((q, query or f"{topic} {q}", ""), {"goal": content, "rules": rules, "search": query or q}))
    else:
        log.info(msgs["generating_outline"])
        # Le plan voit aussi les sujets liés, pas seulement les pages sur le titre
        overview = merge_pages(web_data, *rank_pages(library, topic))
        central, outline = generate_long_outline(topic, L, system_date + L["prompts"]["system_data"].format(context=overview),
                                                 seed_topic, scope, divisions, own)
    questions = [part[0] for part, _ in outline]
    for i, question in enumerate(questions, 1):
        log.info(f"   {i}. {question}")

    # Tout le plan détaillé avant d'écrire, pour que chaque sous-partie sache ce que disent les autres
    plan, taken = [], []
    for i, (part, role) in enumerate(outline):
        log.info(msgs["planning_part"].format(i=i + 1, total=len(outline), section=part[0]))
        subparts = plan_subparts(topic, part, role, [q for q in questions if q != part[0]],
                                 taken, library, wiki_lang, system_date, L, count, divisions, own, check_strays=not parts)
        if not subparts:
            log.warning(msgs["skipping_section"].format(section=part[0]))
            continue
        for sub, _, data in subparts:
            taken.append(sub)
            record(sub, split_pages(data))
        plan.append((part[0], role, subparts))
    if not plan:
        if search_degraded:
            raise SearchSuspended("Les moteurs de recherche refusent cette adresse et le cache ne suffit pas")
        raise GenerationError("Aucune sous-partie documentée : génération arrêtée")
    if search_degraded:
        log.warning(f"Moteurs suspendus pendant la recherche : {len(plan)} parties documentées sur {len(outline)}")
    started = log_duration("time_plan", started, L)
    if cache_hits:
        log.info(msgs["cache_used"].format(count=sum(cache_hits.values())))

    # Les fiches de toutes les sous-parties d'abord : l'accroche de l'épisode est la plus marquante d'entre elles,
    # et chaque fiche n'est donnée qu'à une seule sous-partie
    log.info(msgs["generating_content"])
    system_cards = system_date
    cards: list[tuple[str, str, list[str], int, str]] = []   # (partie, question, fiches, numéro de partie, consignes de l'auteur)
    used: list[str] = []
    for part_number, (part_question, role, subparts) in enumerate(plan):
        for section, own_points, data in subparts:
            facts = extract_facts(topic, section, data, used[-LONG_USED_FACTS:], L, system_cards, rules=role.get("rules", ""))
            if len(facts) < MIN_BEAT_FACTS:
                # Les pages de la partie ne couvrent pas cette sous-partie : une recherche qui lui est propre, comme au format court
                # Les mots-clés de la partie (« Elder Scrolls Arena ») : le titre seul ramènerait des pages sur toute la saga
                subject = role.get("search") or " ".join(sorted(proper_nouns(topic))) or topic.split(":")[0].strip()
                more = get_web_context(f"{subject} {search_keywords(section)}", default="", focus=section, wiki_lang=wiki_lang,
                                       topic=topic, max_sources=BEAT_SOURCES)
                if more:
                    data = merge_pages(more, data)
                    facts = extract_facts(topic, section, data, used[-LONG_USED_FACTS:], L, system_cards, rules=role.get("rules", ""))
                    if len(facts) >= MIN_BEAT_FACTS:
                        record(section, split_pages(more))
            if len(facts) < MIN_BEAT_FACTS and not (not cards and facts):
                log.warning(msgs["skipping_section"].format(section=section))
                continue
            if cards and not facts_on_topic(topic, central or topic, section, facts, L):
                log.warning(f"Fiches hors sujet, sous-partie écartée : {section}")
                continue
            used += facts
            cards.append((part_question, section, facts, part_number, role.get("rules", "")))
    if not cards:
        raise GenerationError("Aucune fiche de faits : génération arrêtée")
    # Dans toutes les parties, hors la première sous-partie que l'étape 1 raconte déjà : l'ouverture doit embrasser l'ensemble de l'épisode, pas seulement son début
    hook = choose_hook(topic, central or topic, [facts[0] for i, (_, _, facts, number, _) in enumerate(cards) if i > 0] or [facts[0] for _, _, facts, _, _ in cards], L)
    for i, (part_question, section, facts, part_number, rules) in enumerate(cards):
        if hook and facts[0] == hook:
            cards[i] = (part_question, section, facts[1:] or facts, part_number, rules)
    started = log_duration("time_cards", started, L)

    body: list[str] = []
    body_part: list[int] = []   # la partie de chaque texte
    ideas: list[dict] = []
    part_ideas: dict[str, list[str]] = {}
    for done, (part_question, section, facts, part_number, rules) in enumerate(cards, 1):
        log.info(msgs["generating_section"].format(i=done, total=len(cards), section=section))
        upcoming = cards[done][1] if done < len(cards) else ""
        # Entre deux grandes parties, la transition est marquée : la fin de l'une clôt son chapitre, le début de l'autre ouvre le sien
        part_end = done < len(cards) and cards[done][3] != part_number
        part_start = part_question if done > 1 and cards[done - 2][3] != part_number else ""
        # Au début d'une grande partie, le récit annonce son enjeu plutôt qu'une simple suite
        if part_end:
            upcoming = f"{cards[done][0]} {upcoming}"
        previous = body[-1].split("\n\n")[-1] if body else ""
        text = generate_beat(topic, central or topic, section, facts, (done, len(cards)), previous, upcoming, hook, L, system_date, rules, LONG_BEAT_CAP, "\n".join(i["ideas"] for i in ideas)[-MAX_COVERED:], LONG_BEAT_FLOOR,
                             part_end=part_end, part_start=part_start)
        text = drop_repeated_sentences(text, [*body, hook] if hook else body, back_reference=dedup_reference(L))
        if not text:
            continue
        body.append(text)
        body_part.append(part_number)
        idea = resume_section(text, L)
        ideas.append(idea)
        part_ideas.setdefault(part_question, []).append(idea["ideas"])

    # Une relecture par partie : ses sous-parties se recoupent plus que celles de deux parties différentes
    log.info(msgs.get("removing_repeats", "Removing repeated passages..."))
    for number in dict.fromkeys(body_part):
        indexes = [i for i, part in enumerate(body_part) if part == number]
        if len(indexes) > 1:
            for i, new in zip(indexes, remove_repeated_passages([body[i] for i in indexes], L)):
                body[i] = new or body[i]

    log.info(msgs["generating_intro"])
    # Les idées sont données par partie : en vrac, le modèle prête à une partie ce qu'une autre a dit
    summary = [f"« {question} »\n" + "\n".join(texts) for question, texts in part_ideas.items()]
    intro = generate_cold_open(topic, central or topic, hook, summary, L, system_date)
    intro = drop_unsupported_figures(intro, [*body, hook], L)

    log.info(msgs["generating_conclusion"])
    conclusion = generate_closing(topic, central or topic, ideas, L, system_date, summary)
    conclusion = drop_repeats_keeping_some(conclusion, [intro, *body], dedup_reference(L))
    intro = keep_opening(intro, body, L)

    log_duration("time_writing", started, L)
    log.info(msgs["content_length"].format(words=word_count("\n\n".join([intro, *body, conclusion]))))
    # Les guillemets de code des pages techniques n'ont rien à faire dans un texte lu
    return merge_short_paragraphs("\n\n".join([intro, *body, conclusion])).replace("`", "")

# ---------------------------
# 🧹 Cleaning
# ---------------------------
# Cyrillique, arabe, indien, thaï, japonais, chinois, coréen ; le grec reste pour les étymologies
FOREIGN_SCRIPTS = re.compile(r'[\u0400-\u04ff\u0600-\u06ff\u0900-\u0e7f\u3000-\u30ff\u3400-\u9fff\uac00-\ud7af\uff00-\uffef]+')

def clean_text(text: str) -> str:
    # 1. Suppression des enrichissements Markdown (gras, italique, titres)
    text = re.sub(r'\*{1,2}(.*?)\*{1,2}', r'\1', text)
    text = re.sub(r'\_{1,2}(.*?)\_{1,2}', r'\1', text)
    text = re.sub(r'^#{1,6}\s*', '', text, flags=re.MULTILINE)
    
    # 2. Nettoyage des balises de structure et métadonnées LLM
    text = re.sub(r'\[/?[A-Z]+\]', '', text) # Supprime [P], [/P], [I], etc.
    text = re.sub(r'\033\[[0-9;]*m', '', text) # Codes couleur ANSI
    
    # 3. Suppression des indications sonores (musique, bruits)
    # Seulement si la parenthèse commence ou finit par une indication sonore
    cue = r"(?:musique|jingle|bruits?|ambiance|music|noise|ambient)"
    start = rf"\s*(?:{cue}\b|son d[e'’]|sounds? of\b)[^\]\)\n]*"
    end = rf"[^\]\)\n]{{0,30}}\b{cue}\s*"
    text = re.sub(rf"[\(\[](?:{start}|{end})[\)\]]", '', text, flags=re.IGNORECASE)
    # Balises HTML éventuellement recopiées depuis les sources web
    text = re.sub(r'</?[a-zA-Z][^>]*>', '', text)
    
    # Caractères d'autres écritures que certains modèles glissent dans le texte
    text = FOREIGN_SCRIPTS.sub('', text)

    # 4. GESTION DES ESPACES ET SAUTS DE LIGNE (Optimisée)
    # Remplace les tabulations et espaces multiples par un seul espace
    text = re.sub(r'[ \t]+', ' ', text)
    
    # Supprime les espaces en début et fin de chaque ligne
    text = "\n".join(line.strip() for line in text.splitlines())
    
    # Remplace 3 sauts de ligne ou plus par exactement deux (un seul saut vide)
    text = re.sub(r'\n{3,}', '\n\n', text)
    
    return text.strip()

def clean_title(title: str) -> str:
    title = re.sub(r'\[.*?\]', '', title)
    title = re.sub(r'^\d+[\).\s]+', '', title)
    title = re.sub(r'\*{1,2}(.*?)\*{1,2}', r'\1', title)
    title = re.sub(r'\(.*?\)', '', title)
    title = title.replace('"', '').replace("'", "'")
    title = re.sub(r'\s+', ' ', title)
    return title.strip()

def resume_section(text: str, L: dict) -> dict:
    """Extract ideas and concrete keywords/titles from a section, in a single call."""
    raw = call_llm(L["prompts"]["resume_section"].format(text=text), temperature=0.2)
    ideas = extract_tag(raw, "IDEAS")
    keywords = extract_tag(raw, "TERMS")

    return {"ideas": clean_text(ideas if ideas is not None else raw), "keywords": clean_text(keywords or "")}

# ---------------------------
# 🔊 Generate TTS
# ---------------------------
# Requêtes simultanées au service de voix, et essais par texte
TTS_PARALLEL = 6
TTS_ATTEMPTS = 3
# Des textes courts, pour que la synthèse se répartisse entre les requêtes
TTS_MAX_BYTES = 900
# L'audio d'edge-tts (repli) est un MP3 à débit constant : sa durée se déduit de sa taille
TTS_BYTES_PER_SECOND = 48_000 // 8

def split_for_tts(text: str, max_bytes: int = TTS_MAX_BYTES) -> list[str]:
    """Des blocs de phrases entières, jamais à cheval sur deux paragraphes :
    les raccords tombent là où la voix marque déjà une pause."""
    pieces = []
    for paragraph in re.split(r"\n\s*\n", text):
        current = ""
        for sentence in SENTENCE_END.split(paragraph.strip()):
            joined = f"{current} {sentence}".strip()
            if current and len(escape(joined).encode()) > max_bytes:
                pieces.append(current)
                current = sentence
            else:
                current = joined
        if current:
            pieces.append(current)
    return pieces

async def synthesize_all(texts: list[str], voice: str, rate: str) -> list[list[dict]]:
    """Les fragments edge-tts de chaque texte, dans l'ordre des textes.
    Le service fournit l'audio à peine plus vite que la lecture : on lui envoie plusieurs textes à la fois."""
    slots = asyncio.Semaphore(TTS_PARALLEL)

    async def one(text):
        async with slots:
            for attempt in range(1, TTS_ATTEMPTS + 1):
                try:
                    return [chunk async for chunk in edge_tts.Communicate(text, voice, rate=rate).stream()]
                except Exception as e:
                    if attempt == TTS_ATTEMPTS:
                        raise
                    log.warning(f"Synthèse vocale à refaire ({attempt}/{TTS_ATTEMPTS}) : {e}")
                    await asyncio.sleep(2 * attempt)

    return await asyncio.gather(*map(one, texts))


async def generate_audio_and_subs(text, voice, audio_path, srt_path, rate="+0%"):
    spoken = await synthesize_all(split_for_tts(text), voice, rate)
    submaker = edge_tts.SubMaker()
    written = 0

    with open(audio_path, "wb") as f:
        for chunks in spoken:
            # Les sous-titres de ce bloc commencent là où finit l'audio déjà écrit (unité : 100 ns)
            start = written * 10_000_000 // TTS_BYTES_PER_SECOND
            for chunk in chunks:
                if chunk["type"] == "audio":
                    written += f.write(chunk["data"])
                elif chunk["type"] in ["WordBoundary", "SentenceBoundary"]:
                    submaker.feed({**chunk, "offset": chunk["offset"] + start})

    subtitles = submaker.get_srt()

    with open(srt_path, "w", encoding="utf-8") as f:
        if srt_path.endswith(".vtt"):
            f.write("WEBVTT\n\n")
            vtt_content = re.sub(r'(\d),(\d)', r'\1.\2', subtitles)
            f.write(vtt_content)
        else:
            f.write(subtitles)

def pronunciation_rules(L: dict) -> list[tuple]:
    """Les règles du lexique « pronunciations » du fichier de langue (les voix lisent les mots étrangers avec les sons
    de leur langue). « GitHub »: « guiteub » remplace le mot entier ; « cyber* »: « saïbère- » remplace le début des mots
    (cybersécurité, cyberattaques), la majuscule du mot étant gardée. Chaque règle : (mot, remplacement, graphie dite, retour)."""
    rules = []
    for word, said in L.get("pronunciations", {}).items():
        if word.endswith("*"):
            prefix = word[:-1]
            rules.append((re.compile(rf"\b{re.escape(prefix)}(?=\w)", re.IGNORECASE),
                          lambda m, said=said: said[0].upper() + said[1:] if m.group()[0].isupper() else said,
                          re.compile(rf"\b{re.escape(said)}(?=\w)", re.IGNORECASE),
                          lambda m, prefix=prefix: prefix[0].upper() + prefix[1:] if m.group()[0].isupper() else prefix))
        else:
            rules.append((re.compile(rf"\b{re.escape(word)}\b", re.IGNORECASE), lambda _, said=said: said,
                          re.compile(rf"\b{re.escape(said)}\b", re.IGNORECASE), lambda _, word=word: word))
    return rules

def apply_pronunciations(text: str, L: dict) -> str:
    for word, said, _, _ in pronunciation_rules(L):
        text = word.sub(said, text)
    return text

def restore_pronunciations(path: str, L: dict) -> None:
    """Les sous-titres montrent le mot d'origine, pas la graphie faite pour la voix."""
    rules = pronunciation_rules(L)
    if not rules:
        return
    with open(path, encoding="utf-8") as f:
        subs = f.read()
    for _, _, said, word in rules:
        subs = said.sub(word, subs)
    with open(path, "w", encoding="utf-8") as f:
        f.write(subs)

def read_lexicon(path: str) -> dict[str, str]:
    """Un lexique de prononciation {mot: graphie à dire} dans un fichier JSON, qui remplace celui du fichier de langue."""
    with open(path, encoding="utf-8") as f:
        words = json.load(f)
    if not isinstance(words, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in words.items()):
        raise ValueError("un objet JSON {mot: graphie} est attendu")
    return {k: v for k, v in words.items() if k and v}

def speak_content(content: str, L: dict, audio_path: str, srt_path: str) -> None:
    """L'audio et les sous-titres d'un texte, avec le lexique de prononciation."""
    log.info(L["log_messages"]["generating_audio"])
    asyncio.run(generate_audio_and_subs(apply_pronunciations(content, L), L["voice_model"], audio_path, srt_path, L.get("voice_rate", "+0%")))
    restore_pronunciations(srt_path, L)

def respeak(text_path: str, lang: Optional[str], lexicon: Optional[str]) -> None:
    """Refait seulement l'audio et les sous-titres d'un podcast déjà écrit (fichier « LANG: … / TOPIC: … » puis le texte),
    par exemple après un changement du lexique de prononciation. Le texte n'est pas touché."""
    with open(text_path, encoding="utf-8") as f:
        header, _, content = f.read().partition("\n\n")
    content = content.strip()
    stated = re.search(r"^LANG:\s*(\w+)", header, re.MULTILINE)
    lang = (lang or (stated.group(1) if stated else "")).lower()
    if lang not in scan_languages():
        raise GenerationError(f"Langue inconnue : « {lang} »")
    if not content:
        raise GenerationError(f"Aucun texte dans {text_path}")
    L = load_lang(lang)
    if lexicon:
        L["pronunciations"] = read_lexicon(lexicon)
    output_dir = "/app/output" if os.path.isdir("/app/output") else "."
    tmp_audio, tmp_srt = (os.path.join(output_dir, f"podcast.tmp.{ext}") for ext in ("wav", "vtt"))
    try:
        speak_content(content, L, tmp_audio, tmp_srt)
        os.replace(tmp_srt, os.path.join(output_dir, "podcast.vtt"))
        # Le .wav en dernier : sa présence signale que tout est prêt
        os.replace(tmp_audio, os.path.join(output_dir, "podcast.wav"))
    finally:
        for path in (tmp_audio, tmp_srt):
            if os.path.exists(path):
                os.remove(path)
    log.info(L["log_messages"]["podcast_done"].format(path=os.path.join(output_dir, "podcast.wav")))

# ---------------------------
# 🎧 Full pipeline
# ---------------------------
def create_podcast(
    topic: Optional[str] = None,
    lang: Optional[str] = None,
    theme: Optional[str] = None,
    length: str = "short",
    parts: Optional[list[tuple[str, str, str]]] = None,
    subparts: int = SUBPARTS,
    lexicon: Optional[str] = None,
):
    available = scan_languages()

    if lang is None:
        if sys.stdin.isatty():
            lang = pick_language(available)
        else:
            lang = next(iter(available))
            log.warning(f"No interactive terminal, defaulting to '{lang}'.")

    if lang not in available:
        fallback = next(iter(available))
        log.warning(f"Unknown language '{lang}', falling back to '{fallback}'.")
        lang = fallback

    L = load_lang(lang)
    if lexicon:
        L["pronunciations"] = read_lexicon(lexicon)
    msgs = L["log_messages"]
    log.info(msgs["language_selected"])

    if length == "long" and "subpart_outline" not in L["prompts"]:
        raise GenerationError(f"Le fichier de langue « {lang} » ne permet pas le format long")

    history = load_history()
    seed_topic = None
    sources: list[str] = []

    try:
        if not topic:
            topic, seed_topic = generate_topic(L, history, theme, broad=length == "long")

        log.info(f"\n🎯 Topic: {topic}\n")
        log.info(msgs["generating_content"])
        generate = generate_long_content if length == "long" else generate_full_content
        extra = {"parts": parts} if parts else {}
        if length == "long":
            extra["subparts"] = subparts
        content = clean_text(generate(topic, L, seed_topic or "", sources, **extra))
    except BaseException:
        unload_model()
        raise

    output_dir = "/app/output" if os.path.isdir("/app/output") else "."
    text_file = os.path.join(output_dir, "podcast_text.txt")

    audio_path = os.path.join(output_dir, "podcast.wav")
    srt_path = os.path.join(output_dir, "podcast.vtt")
    tmp_text, tmp_audio, tmp_srt = (os.path.join(output_dir, f"podcast.tmp.{ext}") for ext in ("txt", "wav", "vtt"))

    def speak():
        speak_content(content, L, tmp_audio, tmp_srt)

    try:
        # La vérification corrige le texte : la voix vient après. Elle libère aussi le modèle.
        try:
            started = time.monotonic()
            log.info(msgs.get("checking_figures", "Checking facts..."))
            # Des centaines de phrases au format long : le contrôle n'y explique que ses refus
            label = "figure_check_brief" if length == "long" else "figure_check"
            content, changes = fix_figures(content, check_figures(content, sources, L, label), sources, L)
            # Après les corrections, qui lisent aussi des sources étrangères
            content = translate_foreign(content, L)
            if length == "long":
                started = log_duration("time_check", started, L)
        finally:
            unload_model()

        with open(tmp_text, "w", encoding="utf-8") as f:
            f.write(f"LANG: {lang.upper()}\nTOPIC: {topic}\n\n{content}")
        speak()
        if length == "long":
            log_duration("time_audio", started, L)

        # Le .wav en dernier : sa présence signale que tout est prêt
        os.replace(tmp_text, text_file)
        os.replace(tmp_srt, srt_path)
        records = {"podcast_sources.txt": "\n\n".join(sources),
                   "podcast_a_verifier.txt": figures_report(changes, L),
                   "podcast_prononciations.txt": pronunciation_report(content, L)}
        for name, record in records.items():
            with open(os.path.join(output_dir, name), "w", encoding="utf-8") as f:
                f.write(record)
        # Chaque épisode garde les siens : le suivant écrase ceux du dossier
        records["podcast_text.txt"] = f"LANG: {lang.upper()}\nTOPIC: {topic}\n\n{content}"
        archive = os.path.join(output_dir, ARCHIVE_DIR, datetime.now().strftime("%Y%m%d-%H%M%S"))
        os.makedirs(archive, exist_ok=True)
        for name, record in records.items():
            with open(os.path.join(archive, name), "w", encoding="utf-8") as f:
                f.write(record)
        os.replace(tmp_audio, audio_path)
    finally:
        for path in (tmp_text, tmp_audio, tmp_srt):
            if os.path.exists(path):
                os.remove(path)

    if seed_topic:
        remember_topic(history, seed_topic, topic)

    log.info(msgs["text_saved"].format(path=text_file))
    log.info(msgs["podcast_done"].format(path=audio_path))

# ---------------------------
# 🚀 Entry point
# ---------------------------
def _pop_arg(args: list, flag: str) -> tuple[Optional[str], list]:
    """Extract --flag value from an args list. Returns (value_or_None, remaining_args)."""
    if flag in args:
        idx = args.index(flag)
        if idx + 1 < len(args):
            value = args[idx + 1]
            return value, args[:idx] + args[idx + 2:]
        return None, args[:idx] + args[idx + 1:]
    return None, args


HELP_TEXT = """Usage: ./run.sh [--lang LANG] [--theme THEME] [--format FORMAT] [--subparts N] [--plan FILE] [--no-cache] [--debug] [--lexicon FILE] [TITLE]
       ./run.sh --speak FILE [--lang LANG] [--lexicon FILE]
       run.bat [--lang LANG] [--theme THEME] [--format FORMAT] [--subparts N] [--plan FILE] [--no-cache] [--debug] [TITLE]

Generate a podcast (script, audio and subtitles) on a given topic.

Arguments:
  TITLE          Exact title of the podcast. Without it, a title is picked
                 within the theme.

Options:
  --lang LANG    Language code (e.g. fr, en). Default: interactive menu.
  --theme THEME  Any theme, in or out of the language file's list; the model
                 finds a title within it. Ignored if a TITLE is given.
                 Default: random theme from the list.
  --format FORMAT
                 short (or court): about 10 minutes. long: at least three times
                 longer, wider research, each part split into 4 sub-parts; takes
                 much longer to generate. Default: short.
  --subparts N   Sub-parts per part for the long format, 1 to 10. Default: 4.
  --plan FILE    Your own parts for the long format, one question per line
                 (optionally: question | search keywords | what it explains).
                 Needs --format long and a TITLE. A relative path is read from
                 the project folder.
  --no-cache     Ignore the cache of searches and pages (kept 7 days in
                 the cache folder) and download everything again.
  --debug        Also show the [DEBUG] log lines.
  --lexicon FILE Pronunciation lexicon (JSON {"word": "spelling to say"}, a trailing
                 * makes a prefix: "cyber*") used instead of the language file's.
  --speak FILE   Only redo the audio and subtitles of an already written podcast
                 (a podcast_text.txt: LANG/TOPIC lines, a blank line, the text),
                 for example after changing the lexicon. The text is left as is.
  -h, --help     Show this help and exit.

Examples:
  ./run.sh
  ./run.sh --lang fr
  ./run.sh --lang fr --theme "L'histoire des phares"
  ./run.sh --lang fr --format long
  ./run.sh --lang fr "La conteneurisation dans les environnements critiques"
"""


if __name__ == "__main__":
    args = sys.argv[1:]

    if "-h" in args or "--help" in args:
        print(HELP_TEXT)
        sys.exit(0)

    if "--debug" in args:
        args.remove("--debug")
        log.setLevel(logging.DEBUG)

    if "--no-cache" in args:
        args.remove("--no-cache")
        use_cache = False
    prune_cache()

    lang_arg,  args = _pop_arg(args, "--lang")

    had_lexicon = "--lexicon" in args
    lexicon_arg, args = _pop_arg(args, "--lexicon")
    if had_lexicon:
        try:
            read_lexicon(lexicon_arg or "")
        except (OSError, ValueError) as e:
            sys.exit(f"--lexicon : fichier illisible ({e})")

    had_speak = "--speak" in args
    speak_arg, args = _pop_arg(args, "--speak")
    if had_speak:
        if not speak_arg or args:
            sys.exit("--speak demande un fichier de texte, et rien d'autre que --lang et --lexicon")
        try:
            respeak(speak_arg, lang_arg, lexicon_arg)
        except (OSError, GenerationError, ValueError) as e:
            log.error(f"Audio non refait : {e}")
            sys.exit(1)
        sys.exit(0)

    theme_arg, args = _pop_arg(args, "--theme")

    had_format = "--format" in args
    format_arg, args = _pop_arg(args, "--format")
    length = FORMATS.get((format_arg or "").lower()) if had_format else "short"
    if not length:
        print(f"--format : valeur attendue parmi {', '.join(FORMATS)}", file=sys.stderr)
        sys.exit(2)

    had_plan = "--plan" in args
    plan_arg, args = _pop_arg(args, "--plan")
    parts = None
    if had_plan:
        try:
            parts = read_plan(plan_arg or "")
        except (OSError, UnicodeDecodeError) as e:
            sys.exit(f"--plan : fichier illisible ({e})")
        if not parts:
            sys.exit("--plan : aucune partie dans le fichier")
        if length != "long" or not args:
            sys.exit("--plan demande --format long et un titre")

    had_subparts = "--subparts" in args
    subparts_arg, args = _pop_arg(args, "--subparts")
    subparts = SUBPARTS
    if had_subparts:
        if not (subparts_arg or "").isdigit() or not 1 <= int(subparts_arg) <= MAX_SUBPARTS:
            sys.exit(f"--subparts : nombre entier de 1 à {MAX_SUBPARTS} attendu")
        if length != "long":
            sys.exit("--subparts demande --format long")
        subparts = int(subparts_arg)

    if lang_arg:
        lang_arg = lang_arg.lower()

    if args:
        leftover = " ".join(args)

    try:
        create_podcast(topic=(leftover if args else None), lang=lang_arg, theme=theme_arg, length=length, parts=parts, subparts=subparts, lexicon=lexicon_arg)
    except SearchSuspended as e:
        log.error(f"Podcast annulé : {e}. Réessayez plus tard, ou depuis une autre adresse")
        sys.exit(SEARCH_SUSPENDED_EXIT)
    except Exception:
        log.exception("Échec de la génération du podcast")
        sys.exit(1)