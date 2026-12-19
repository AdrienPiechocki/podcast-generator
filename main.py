import asyncio
import hashlib
import edge_tts
import voix_perso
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
ARCHIVE_DIR = "podcast_archives"
LANG_DIR = os.path.join(os.path.dirname(__file__), "lang")
HISTORY_SIZE = 10
HISTORY_FILE = os.path.join(os.path.dirname(__file__), ".podcast_history.json")
TITLES_PER_GENERATION = 5
MAX_TITLE_CHECKS = 3
TITLE_ROUNDS = 3
# Au-delà de ce nombre de noms propres repris des parties précédentes, on réécrit.
# Des reprises sont normales : toutes les parties parlent du même sujet.
MAX_REPEATED_NAMES = 5
# Une phrase est redite quand cette part de ses mots (pondérés par leur rareté) figure
# déjà dans une seule phrase précédente. En dessous de MIN_SENTENCE_STEMS mots, on la garde.
REPEATED_SENTENCE_SHARE = 0.5
MIN_SENTENCE_STEMS = 4
# Passe finale sur l'intro et la conclusion, qui annoncent et résument le corps par nature :
# plus stricte, car elles redisent plus souvent des reformulations que des phrases identiques.
FINAL_REPEATED_SENTENCE_SHARE = 0.4
# Entre sous-parties, qui puisent dans les mêmes pages : une reformulation partage moins de mots
# avec sa jumelle qu'une phrase recopiée, d'où un seuil plus bas que dans une même sous-partie
CROSS_SUBPART_SHARE = 0.4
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
# Deux fiches qui partagent cette part de leurs mots disent la même chose
SAME_FACT_SHARE = 0.6
HOOK_TRIES = 3
# Parties du plan, puis sous-parties de chacune (3 par défaut, réglable avec --subparts)
PARTS = 5
SUBPARTS = 3
MAX_SUBPARTS = 10
SUBPART_MIN_WORDS = 250
SUBPART_MAX_WORDS = 500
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
MAX_DEFINITIONS = 12
MAX_DEFINITION_WORDS = 35
# Recherche élargie : pages sur le sujet, puis sur les sujets voisins qu'elles citent
LONG_TOPIC_SOURCES = 6
MAX_RELATED_SUBJECTS = 8
RELATED_PAGES = 4
EXPAND_TRIES = 2
# Une sous-partie à qui le retrait des redites enlève cette part de ses mots ne se tient plus :
# elle est réécrite d'un bloc, un complément collé à la suite ne réparerait pas les trous
MIN_PARAGRAPH_WORDS = 60  # en dessous, un paragraphe est un fragment
MAX_CUT_SHARE = 0.25
REWRITE_TRIES = 2
# Résumé des parties précédentes : le texte entier ne tiendrait plus dans le contexte
MAX_COVERED_CHARS = 6000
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
SEARCH_ATTEMPTS = 6
SEARCH_BACKENDS = ["yahoo,brave,mojeek,startpage", "bing", "yahoo"]
SEARCH_RETRY_DELAY = 2  # secondes entre deux essais (le moteur ne répond qu'une fois sur deux ou trois)
# Après autant de recherches échouées d'affilée, le moteur bloque : moins d'essais jusqu'à ce qu'il réponde
SEARCH_BLOCKED_AFTER = 2
SEARCH_BLOCKED_ATTEMPTS = 3

# Cache des recherches, des pages et de Wikipédia : un même sujet relancé réutilise ses sources (--no-cache l'ignore)
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
CACHE_DAYS = 7
use_cache = True
cache_hits = Counter()

def cache_file(kind: str, key: str) -> str:
    return os.path.join(CACHE_DIR, f"{kind}-{hashlib.sha1(key.encode()).hexdigest()}.json")

def cache_get(kind: str, key: str):
    """La valeur gardée, ou None si elle manque, a plus de CACHE_DAYS jours ou est illisible."""
    if not use_cache:
        return None
    path = cache_file(kind, key)
    try:
        with open(path, encoding="utf-8") as f:
            entry = json.load(f)
        if time.time() - entry["time"] > CACHE_DAYS * 86400:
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
# Code de sortie d'un podcast annulé parce que les moteurs sont suspendus (EX_TEMPFAIL : à retenter plus tard).
# La radio le reconnaît et prévient l'utilisateur
SEARCH_SUSPENDED_EXIT = 75

class OffTopicResults(ValueError):
    """Le moteur a répondu, mais à côté du sujet : ce n'est pas un refus, il ne compte pas pour le coupe-circuit."""

class SearchSuspended(BaseException):
    """Les moteurs de recherche refusent l'adresse : le podcast serait écrit sans sources. Elle hérite de BaseException
    pour traverser les « except Exception » de la génération, qui l'avaleraient."""

def search_web(query: str) -> list[dict]:
    global failed_searches, engines_paused_until
    # Un article en tête de requête (« La guerre froide », « Le mur de Berlin ») fait chercher le mot lui-même :
    # « La » rend Los Angeles, « Le » une page de grammaire
    query = re.sub(r"^(?:(?:l|d|de l)['’]|(?:le|la|les|un|une|des|du|de la)\s+)", "", query.strip(), flags=re.IGNORECASE) or query
    kept = cache_get("search", query)
    if kept:
        return kept
    if time.time() < engines_paused_until:
        log.debug(f"Moteurs en pause, recherche sautée : {query}")
        return []
    # Une pause finie : un seul essai pour savoir si les moteurs répondent de nouveau
    attempts = (1 if failed_searches >= SEARCH_BREAKER_AFTER
                else SEARCH_BLOCKED_ATTEMPTS if failed_searches >= SEARCH_BLOCKED_AFTER else SEARCH_ATTEMPTS)
    refused = False   # un moteur a-t-il refusé (erreur, délai dépassé, rien du tout) au lieu de répondre à côté ?
    for attempt in range(1, attempts + 1):
        try:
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
    if not refused:
        return []   # que des réponses à côté du sujet : ni refus, ni preuve que les moteurs répondent
    failed_searches += 1
    if failed_searches >= SEARCH_BREAKER_AFTER:
        engines_paused_until = time.time() + SEARCH_BREAKER_SECONDS
        log.warning(f"Moteurs de recherche suspendus {SEARCH_BREAKER_SECONDS // 60} min après {failed_searches} échecs d'affilée")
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

def get_section_context(query: str, fallback: str, default: str, question: str = "", wiki_lang: str = "", topic: str = "") -> str:
    """Documentation d'une partie. Les mots-clés séparés par « ; » donnent une recherche chacun,
    pour que la chose la mieux référencée ne prenne pas toute la place."""
    subjects = [q.strip() for q in query.split(";") if q.strip()][:MAX_SUBJECTS]
    if len(subjects) > 1:
        contexts = [get_web_context(q, default="", max_sources=MAX_SOURCES_PER_SUBJECT, focus=question, wiki_lang=wiki_lang, topic=topic)
                    for q in subjects]
        found = "\n".join(c for c in contexts if c)
        if found:
            return found
    return get_web_context(" ".join(subjects), fallback=fallback, default=default, focus=question, wiki_lang=wiki_lang, topic=topic)

# ---------------------------
# 🔧 LLM utilities
# ---------------------------
# Assez de variété entre les titres, sans partir dans l'abstrait
TOPIC_OPTIONS = {"temperature": 0.9, "top_k": 50}

class GenerationError(Exception):
    """La génération a échoué : aucun fichier ne doit être produit."""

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
            response = ollama.chat(model=MODEL, messages=messages, options=options,
                                   keep_alive=SESSION_KEEP_ALIVE, think=False)
            content = response["message"]["content"].strip()
            if not content:
                raise ValueError("Empty response from model")
        except Exception as e:
            log.warning(f"Attempt {attempt}/{MAX_RETRIES} failed: {e}")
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
        ollama.generate(model=MODEL, keep_alive=KEEP_ALIVE)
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

def repeated_names(text: str, previous_texts: list[str], subject: str) -> list[str]:
    """Noms des sections précédentes réutilisés ici, hors mots du sujet et du plan."""
    subject_words = {w.lower() for w in WORD_PATTERN.findall(subject)}
    seen = set().union(*(proper_nouns(t) for t in previous_texts))
    return sorted(
        name for name in seen
        if not set(name.lower().split()) <= subject_words and re.search(rf"\b{re.escape(name)}\b", text)
    )


# Pas de coupure après une initiale seule (« George R. R. Martin »)
# ni après une abréviation qui précède la suite de la phrase (« 300 av. J.-C. », « M. Dupont »)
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


def generate_section(topic: str, section: str, goal: str, previous_texts: list[str], other_sections: list[str], L: dict, system_prompt: str, own_points: str = "", other_points: str = "", earlier: str = "", rules: str = "", define: bool = True) -> str:
    """`earlier` : résumé de ce qui précède `previous_texts`, quand tout redonner prendrait trop de place."""
    # Le texte entier : un résumé ne dit pas quels termes ont déjà été expliqués
    already_covered = ""
    if previous_texts or earlier:
        covered = "\n\n".join(filter(None, [earlier, *previous_texts]))
        already_covered = L["prompts"]["already_covered_label"].format(text=covered)

    # Sans ce partage, chaque partie reprend les notions de base depuis le début
    scope = "\n".join(
        L["prompts"][label].format(points=points)
        for label, points in (("own_points_label", own_points), ("other_points_label", other_points))
        if points and label in L["prompts"]
    )
    # Ce que l'auteur du plan demande de ne pas faire : respecté, sans devenir un fait ni une phrase du texte
    if rules and "writing_rules_label" in L["prompts"]:
        scope = "\n".join(filter(None, [scope, L["prompts"]["writing_rules_label"].format(rules=rules)]))

    # Format long : les définitions viennent d'une passe sur le texte entier (add_definitions), une par terme
    if not define and "no_definitions" in L["prompts"]:
        scope = "\n".join(filter(None, [scope, L["prompts"]["no_definitions"]]))

    base_prompt_kwargs = dict(
        terms=L["prompts"]["terms_rule"] if define else L["prompts"]["terms_rule_none"],
        topic=topic,
        section=section,
        goal=goal,
        already_covered=already_covered,
        other_sections=", ".join(other_sections),
        scope=scope,
        style=L["target_style"] if define else L["target_style_no_terms"]
    )

    prompt = L["prompts"]["section_generation"].format(**base_prompt_kwargs)
    raw = call_llm(prompt, system_prompt, temperature=0.4, max_tokens=1600)
    content = extract_tag(raw, "P") or clean_text(raw)

    # Une seule réécriture si trop de noms reviennent ; on garde la meilleure version
    subject = " ".join([topic, section, *other_sections])
    repeated = repeated_names(content, previous_texts, subject)
    if len(repeated) <= MAX_REPEATED_NAMES:
        log.debug(L["log_messages"]["log_verify_ok"].format(section=section))
        return content

    violations_str = ", ".join(repeated)
    log.debug(L["log_messages"]["log_verify_fail"].format(section=section, violations=violations_str))
    regen_prompt = L["prompts"]["section_regenerate"].format(**base_prompt_kwargs, violations=violations_str)
    raw = call_llm(regen_prompt, system_prompt, temperature=0.6, max_tokens=1600)
    rewritten = extract_tag(raw, "P") or clean_text(raw)

    if len(repeated_names(rewritten, previous_texts, subject)) < len(repeated):
        return rewritten
    return content


def long_style(label: str, L: dict) -> str:
    """Le format long ne définit rien dans ses textes : add_definitions le fait une fois, sur le texte entier."""
    return L["target_style_no_terms"] if label.startswith("long") and "target_style_no_terms" in L else L["target_style"]


def generate_intro(topic: str, outline: list[str], body: list[str], L: dict, system_prompt: str, label: str = "intro_generation") -> str:
    # En liste numérotée avec son nombre : sinon le modèle annonce « quatre étapes » et en oublie une sur cinq
    outline_str = "\n".join(f"{i}. {q}" for i, q in enumerate(outline, 1)) if label.startswith("long") else ", ".join(outline)
    prompt = L["prompts"][label].format(
        topic=topic,
        count=len(outline),
        outline_str=outline_str,
        script="\n\n".join(body),
        style=long_style(label, L)
    )

    raw = call_llm(prompt, system_prompt, temperature=0.8)
    content = extract_tag(raw, "I")
    return content if content else clean_text(raw)

# Nombres écrits en chiffres, avec leurs séparateurs : « 2 000 », « 37,6 », « 1.5 »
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


def generate_conclusion(topic: str, processed_sections: list[dict], L: dict, system_prompt: str, label: str = "conclusion_generation") -> str:
    all_ideas = "\n".join(f"- {s['ideas']}" for s in processed_sections if s.get('ideas'))
    all_keywords = "\n".join(f"- {kw}" for s in processed_sections for kw in s.get('keywords', '').splitlines() if kw.strip())
    key_points = f"Idées couvertes :\n{all_ideas}\n\nTermes déjà utilisés (ne pas répéter) :\n{all_keywords}"

    prompt = L["prompts"][label].format(
        topic=topic,
        key_points=key_points,
        style=long_style(label, L)
    )

    raw = call_llm(prompt, system_prompt, temperature=0.3)
    content = extract_tag(raw, "C")
    return content if content else clean_text(raw)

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


def already_explained(content: str, mention: re.Match) -> bool:
    """Le texte explique déjà le terme à cet endroit : apposition (« la génération procédurale, une technique qui… »),
    « est un… », ou une phrase suivante qui commence par « C'est… »."""
    after = content[mention.end():mention.end() + 220]
    return bool(re.match(r"[^.!?]{0,8}(?:,|\()\s*(?:une?|des|les|ces|cette|ce|l[ae]|l')\s", after, re.IGNORECASE)
                or re.match(r"\s+(?:est|sont|désigne|signifie)\s+(?:une?|des|les|l[ae]|l')", after, re.IGNORECASE)
                or re.search(r"[.!?]\s+(?:C'est|Ce sont|Il s'agit|Cela désigne)\b", after[:220]))


def add_definitions(content: str, L: dict) -> tuple[str, int]:
    """Texte avec la définition de ses termes techniques, une seule fois, après la phrase qui les cite en
    premier. Le modèle ne fait que la liste des termes et leurs définitions : le texte n'est jamais réécrit."""
    if "definitions" not in L["prompts"]:
        return content, 0
    try:
        raw = call_llm(L["prompts"]["definitions"].format(text=content, count=MAX_DEFINITIONS), temperature=0.2, max_tokens=1500)
    except GenerationError:
        return content, 0
    inserts: dict[int, str] = {}
    for item in extract_tag_list(raw, "D"):
        term, _, definition = (part.strip() for part in item.partition("|"))
        definition = definition.rstrip()
        # Une définition générale : sans chiffre, courte, et qui ne dit pas autre chose que le sens du terme
        if not term or not definition or re.search(r"\d", definition) or len(definition.split()) > MAX_DEFINITION_WORDS:
            continue
        # Un nom propre (« Radiant AI ») ou un système de l'épisode ne se définit pas de mémoire ; les sigles (HUD) oui
        if term[0].isupper() and not term.isupper():
            continue
        # La définition nomme le terme : sans cela (« C'est… »), elle tombe à côté de lui
        if term.lower()[:max(4, len(term) - 3)] not in definition.lower():
            continue
        found = re.search(rf"(?<!\w){re.escape(term)}(?!\w)", content, re.IGNORECASE)
        if not found or already_explained(content, found):
            continue
        end = re.compile(r"[.!?…](?=\s|$)").search(content, found.end())
        position = end.end() if end else len(content)
        # Plusieurs termes dans la même phrase : leurs définitions se suivent
        inserts[position] = f"{inserts[position]} {definition}" if position in inserts else f" {definition}"
    # Du dernier au premier : les positions des précédents ne bougent pas
    for position in sorted(inserts, reverse=True):
        content = content[:position] + inserts[position] + content[position:]
    return content, len(inserts)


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
            prompt = L["prompts"]["figure_fix"].format(**{k: doubt[k] for k in ("passages", "context", "sentence", "reason")})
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


def extract_facts(topic: str, beat: str, documentation: str, used: list[str], L: dict, system_prompt: str) -> list[str]:
    """Fiches de faits d'une étape : des phrases autonomes tirées de la documentation, sans nombre inventé
    et sans redite des étapes précédentes. La première fiche est la plus marquante."""
    already = "\n".join(f"- {f}" for f in used) or "-"
    raw = call_llm(L["prompts"]["fact_cards"].format(topic=topic, beat=beat, context=documentation, used=already, count=MAX_BEAT_FACTS),
                   system_prompt, temperature=0.2, max_tokens=1600)
    facts: list[str] = []
    for card in extract_tag_list(raw, "F"):
        card = clean_text(card).lstrip("*-• ").strip()
        if len(card.split()) < 5:
            continue
        if not supported(card, documentation):
            log.debug(f"Fiche écartée, un nombre n'est pas dans la documentation : {card}")
            continue
        stems = word_stems(card)
        if any(len(stems & other) / max(1, len(stems | other)) >= SAME_FACT_SHARE for other in map(word_stems, [*used, *facts])):
            continue
        facts.append(card)
    return facts[:MAX_BEAT_FACTS]


def document_beat(topic: str, beat: tuple[str, str], used: list[str], web_data: str, wiki_lang: str, L: dict, system_prompt: str,
                  required: bool = False) -> Optional[tuple[list[str], str]]:
    """(fiches, documentation) d'une étape, ou None si les sources n'y répondent pas.
    Une seconde recherche, plus large, avant d'abandonner."""
    question, query = beat
    subject = " ".join(sorted(proper_nouns(topic))) or topic.split(":")[0].strip()
    search = dict(wiki_lang=wiki_lang, topic=topic)
    data = get_section_context(query, fallback=subject, default=web_data, question=question, **search)
    facts = extract_facts(topic, question, data, used, L, system_prompt)
    if len(facts) < MIN_BEAT_FACTS:
        more = get_web_context(f"{subject} {search_keywords(question)}", default="", focus=question, **search)
        if more:
            data = merge_pages(more, data, web_data)
            facts = extract_facts(topic, question, data, used, L, system_prompt)
    if len(facts) >= MIN_BEAT_FACTS or (required and facts):
        return facts, data
    return None


def generate_beat(topic: str, central: str, beat: str, facts: list[str], position: tuple[int, int], previous: str,
                  upcoming: str, opening: str, L: dict, system_prompt: str) -> str:
    """Une étape du récit, écrite à partir de ses seules fiches. `previous` : ce qui vient d'être dit,
    `upcoming` : l'étape suivante, `opening` : l'accroche que l'introduction racontera."""
    number, total = position
    prompt = L["prompts"]["beat_generation"].format(
        topic=topic, central=central, beat=beat, number=number, total=total,
        facts="\n".join(f"- {f}" for f in facts),
        previous=(L["prompts"]["beat_previous"].format(text=previous) if previous
                  else L["prompts"]["beat_first"].format(hook=opening) if opening else L["prompts"]["beat_start"]),
        upcoming=L["prompts"]["beat_upcoming"].format(question=upcoming) if upcoming else L["prompts"]["beat_last"],
        style=L["target_style"])
    raw = call_llm(prompt, system_prompt, temperature=0.7, max_tokens=1600)
    return clean_text(extract_tag(raw, "P") or raw)


def generate_cold_open(topic: str, central: str, hook: str, body: list[str], L: dict, system_prompt: str) -> str:
    prompt = L["prompts"]["cold_open"].format(topic=topic, central=central, hook=hook or "-",
                                              script="\n\n".join(body), style=L["target_style"])
    raw = call_llm(prompt, system_prompt, temperature=0.8, max_tokens=700)
    return clean_text(extract_tag(raw, "I") or raw)


def generate_closing(topic: str, central: str, ideas: list[dict], L: dict, system_prompt: str) -> str:
    points = "\n".join(f"- {s['ideas']}" for s in ideas if s.get("ideas"))
    prompt = L["prompts"]["closing"].format(topic=topic, central=central, key_points=points, style=L["target_style"])
    raw = call_llm(prompt, system_prompt, temperature=0.5, max_tokens=700)
    return clean_text(extract_tag(raw, "C") or raw)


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
        found = document_beat(topic, beat, used, web_data, wiki_lang, L, system_date + L["prompts"]["system_data"].format(context=web_data), required=not i)
        if not found:
            log.warning(msgs["skipping_section"].format(section=beat[0]))
            continue
        facts, data = found
        sources.append(f"=== {beat[0]} ===\n{data}")
        used += facts
        documented.append((beat[0], facts))

    sections: list[str] = []
    ideas: list[dict] = []
    for i, (question, facts) in enumerate(documented):
        log.info(msgs["generating_section"].format(i=i + 1, total=len(documented), section=question))
        upcoming = documented[i + 1][0] if i + 1 < len(documented) else ""
        text = generate_beat(topic, central, question, facts, (i + 1, len(documented)), sections[-1].split("\n\n")[-1] if sections else "",
                             upcoming, hook, L, system_date)
        text = drop_repeated_sentences(text, sections, back_reference=dedup_reference(L))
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
    intro = drop_repeats_keeping_some(intro, sections, dedup_reference(L))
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
            if same_asked(sub, [d[0] for d in documented], role["goal"], L):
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


def trim_words(text: str, limit: int = SUBPART_MAX_WORDS) -> str:
    """Retire les dernières phrases d'un texte trop long."""
    paragraphs, used = [], 0
    for paragraph in text.split("\n\n"):
        kept = []
        for sentence in SENTENCE_END.split(paragraph.strip()):
            if used + word_count(sentence) > limit:
                break
            kept.append(sentence)
            used += word_count(sentence)
        else:
            paragraphs.append(" ".join(kept))
            continue
        paragraphs.append(" ".join(kept))
        break
    return "\n\n".join(p for p in paragraphs if p)


def merge_paragraphs(text: str, minimum: int = MIN_PARAGRAPH_WORDS) -> str:
    """Un paragraphe trop court est joint au suivant : les retraits de redites en laissent de tout petits."""
    blocks: list[str] = []
    for paragraph in (p.strip() for p in text.split("\n\n") if p.strip()):
        if blocks and word_count(blocks[-1]) < minimum:
            blocks[-1] = f"{blocks[-1]} {paragraph}"
        else:
            blocks.append(paragraph)
    if len(blocks) > 1 and word_count(blocks[-1]) < minimum:
        # Le dernier bloc d'abord retiré : « blocks[-2] = … blocks.pop() » viserait, une fois la liste
        # raccourcie, le bloc d'avant (doublon et perte de paragraphe), ou n'existerait plus à deux blocs
        last = blocks.pop()
        blocks[-1] = f"{blocks[-1]} {last}"
    return "\n\n".join(blocks)


def is_choppy(text: str) -> bool:
    paragraphs = [p for p in text.split("\n\n") if p.strip()]
    return len(paragraphs) >= 3 and word_count(text) / len(paragraphs) < MIN_PARAGRAPH_WORDS


def smooth_subpart(text: str, section: str, L: dict, system_prompt: str) -> str:
    """Les retraits de redites et les compléments laissent parfois des paragraphes d'une phrase, des
    renvois sans objet (« la seconde est… ») : le modèle relie le texte sans y ajouter un fait."""
    if not is_choppy(text):
        return merge_paragraphs(text)
    log.info(L["log_messages"]["smoothing_subpart"].format(section=section))
    try:
        raw = call_llm(L["prompts"]["subpart_smooth"].format(section=section, text=text, style=L["target_style"]),
                       system_prompt, temperature=0.3, max_tokens=1600)
    except GenerationError:
        return merge_paragraphs(text)
    new = clean_text(extract_tag(raw, "P") or "")
    # Rien de nouveau (aucun nombre), rien de perdu (la longueur reste), et plus de fragments
    if (not new or numbers(new) - numbers(text) or word_count(new) < word_count(text) * 0.8
            or word_count(new) > word_count(text) * 1.15 or is_choppy(new)):
        return merge_paragraphs(text)
    return new


def too_cut(before: str, after: str) -> bool:
    return word_count(after) < word_count(before) * (1 - MAX_CUT_SHARE)


def dedup_subpart(text: str, section: str, previous_texts: list[str], L: dict, system_prompt: str) -> str:
    """Retire les redites. Un texte trop amputé est réécrit ; si les réécritures le sont aussi,
    on garde la dernière entière : une redite gêne moins qu'un texte décousu."""
    back_reference = dedup_reference(L)
    kept = drop_repeated_sentences(text, previous_texts, CROSS_SUBPART_SHARE, back_reference)
    for _ in range(REWRITE_TRIES):
        if not too_cut(text, kept):
            return kept
        log.info(L["log_messages"]["rewriting_subpart"].format(section=section))
        removed = [s for p in text.split("\n\n") for s in SENTENCE_END.split(p.strip()) if s not in kept]
        prompt = L["prompts"]["subpart_rewrite"].format(
            section=section, text=kept, removed="\n".join(f"- {s}" for s in removed), style=L["target_style"])
        raw = call_llm(prompt, system_prompt, temperature=0.5, max_tokens=1600)
        rewritten = clean_text(extract_tag(raw, "P") or raw)
        if not rewritten:
            break
        text = rewritten
        kept = drop_repeated_sentences(text, previous_texts, CROSS_SUBPART_SHARE, back_reference)
    return text if too_cut(text, kept) else kept


def expand_subpart(text: str, section: str, previous_texts: list[str], L: dict, system_prompt: str) -> str:
    """Complète une sous-partie trop courte avec des faits pas encore dits."""
    for _ in range(EXPAND_TRIES):
        if word_count(text) >= SUBPART_MIN_WORDS:
            break
        prompt = L["prompts"]["subpart_expand"].format(
            section=section, text=text, missing=SUBPART_MIN_WORDS - word_count(text) + 50, style=L["target_style"])
        raw = call_llm(prompt, system_prompt, temperature=0.4, max_tokens=1200)
        more = clean_text(extract_tag(raw, "P") or raw)
        more = drop_repeated_sentences(more, [*previous_texts, text], CROSS_SUBPART_SHARE, dedup_reference(L))
        if not more:
            break
        text = f"{text}\n\n{more}"
    return text


def generate_transition(previous: str, question: str, part: str, L: dict) -> str:
    """Quelques mots qui mènent à la suite. `part` : la question de la nouvelle partie, s'il y en a une."""
    prompt = L["prompts"]["part_transition" if part else "subpart_transition"].format(
        previous=previous.split("\n\n")[-1], question=question, part=part)
    raw = call_llm(prompt, temperature=0.5, max_tokens=300)
    return drop_unsupported_figures(clean_text(extract_tag(raw, "T") or ""), [previous, question, part], L)


def log_duration(step: str, since: float, L: dict) -> float:
    """Écrit la durée d'une étape et rend l'heure où la suivante commence."""
    now_ = time.monotonic()
    msgs = L["log_messages"]
    log.info(msgs["step_time"].format(step=msgs[step], minutes=f"{(now_ - since) / 60:.1f}"))
    return now_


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
        raise GenerationError("Aucune sous-partie documentée : génération arrêtée")
    started = log_duration("time_plan", started, L)
    if cache_hits:
        log.info(msgs["cache_used"].format(count=sum(cache_hits.values())))

    written: list[str] = []
    summaries: list[dict] = []
    part_ideas: list[tuple[str, list[str]]] = []  # les idées de chaque partie, sous sa question
    body: list[str] = []
    done, total = 0, len(taken)
    for part_number, (part_question, role, subparts) in enumerate(plan):
        earlier = "\n".join(s["ideas"] for s in summaries)[-MAX_COVERED_CHARS:]
        texts: list[str] = []
        asked: list[str] = []  # la question de chaque texte gardé
        prompts: list[str] = []  # et le prompt système, avec sa documentation
        for i, (section, own_points, data) in enumerate(subparts):
            done += 1
            log.info(msgs["generating_section"].format(i=done, total=total, section=section))
            section_prompt = system_date + L["prompts"]["system_data"].format(context=data)
            others = [q for q, _, _ in subparts if q != section]
            other_points = ", ".join(p for j, (_, p, _) in enumerate(subparts) if j != i and p)
            text = generate_section(topic, section, role["goal"], texts, others, L, section_prompt,
                                    own_points, other_points, earlier, role.get("rules", ""), define=False)
            previous = written + texts
            text = dedup_subpart(text, section, previous, L, section_prompt)
            text = trim_words(expand_subpart(text, section, previous, L, section_prompt))
            if not text:
                continue
            if word_count(text) < SUBPART_MIN_WORDS:
                log.warning(msgs["short_subpart"].format(section=section, words=word_count(text)))
            texts.append(text)
            asked.append(section)
            prompts.append(section_prompt)
        if not texts:
            continue

        # La relecture ne doit pas faire repasser une sous-partie sous la longueur demandée
        reviewed = remove_repeated_passages(texts, L)
        texts = [new if word_count(new) >= min(SUBPART_MIN_WORDS, word_count(old)) and not too_cut(old, new) else old
                 for old, new in zip(texts, reviewed)]

        texts = [smooth_subpart(text, section, L, prompt) for text, section, prompt in zip(texts, asked, prompts)]

        # Les transitions viennent après les retraits de redites, qui les prendraient pour telles
        for i, text in enumerate(texts):
            if written or i:
                new_part = part_question if not i else ""
                link = generate_transition((written + texts[:i])[-1], asked[i], new_part, L)
                if link:
                    body.append(link)
            body.append(text)
            summaries.append(resume_section(text, L))
        written += texts
        part_ideas.append((part_question, [s["ideas"] for s in summaries[-len(texts):]]))

    log.info(msgs["generating_intro"])
    # Les idées sont données par partie : en vrac, le modèle prête à une partie ce qu'une autre a dit
    ideas = [f"« {question} »\n" + "\n".join(texts) for question, texts in part_ideas]
    plan_questions = [question for question, _, _ in plan]
    subject = f"{topic}\n{central}" if central else topic
    # Sans la documentation : elle fournit à l'introduction et à la conclusion des faits que l'épisode n'a pas dits
    intro = generate_intro(subject, plan_questions, ideas, L, system_date, "long_intro_generation")
    intro = drop_unsupported_figures(intro, written, L)

    log.info(msgs["generating_conclusion"])
    conclusion = generate_conclusion(subject, summaries, L, system_date, "long_conclusion_generation")
    conclusion = drop_repeats_keeping_some(conclusion, [intro, *written], dedup_reference(L))

    log_duration("time_writing", started, L)
    log.info(msgs["content_length"].format(words=word_count("\n\n".join([intro, *body, conclusion]))))
    # Les guillemets de code des pages techniques n'ont rien à faire dans un texte lu
    return "\n\n".join([intro, *body, conclusion]).replace("`", "")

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
# L'audio d'edge-tts est un MP3 à débit constant : sa durée se déduit de sa taille
TTS_BYTES_PER_SECOND = 48_000 // 8

def split_for_tts(text: str) -> list[str]:
    """Des blocs de phrases entières, jamais à cheval sur deux paragraphes :
    les raccords tombent là où la voix marque déjà une pause."""
    pieces = []
    for paragraph in re.split(r"\n\s*\n", text):
        current = ""
        for sentence in SENTENCE_END.split(paragraph.strip()):
            joined = f"{current} {sentence}".strip()
            if current and len(escape(joined).encode()) > TTS_MAX_BYTES:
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

def generate_audio_and_subs_local(text, audio_path, srt_path, max_chars=1200):
    """Même sortie qu'avec edge-tts, mais la voix vient du serveur VOIX_URL (français seulement)."""
    blocks = [""]
    for sentence in re.split(r"(?<=[.!?…])\s+", text.strip()):
        if blocks[-1] and len(blocks[-1]) + len(sentence) + 1 > max_chars:
            blocks.append(sentence)
        else:
            blocks[-1] = f"{blocks[-1]} {sentence}".strip()
    writer = voix_perso.WavWriter(audio_path)
    all_cues = []
    try:
        for block in blocks:
            wav, phrases = voix_perso.synthesize(block)
            all_cues += voix_perso.cues(phrases, writer.add(wav))
    finally:
        writer.close()
    voix_perso.write_vtt(srt_path, all_cues)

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

    local_voice = voix_perso.enabled() and lang == "fr"

    def speak():
        log.info(msgs["generating_audio"])
        if local_voice:
            generate_audio_and_subs_local(content, tmp_audio, tmp_srt)
        else:
            asyncio.run(generate_audio_and_subs(content, L["voice_model"], tmp_audio, tmp_srt, L.get("voice_rate", "+0%")))

    try:
        # La vérification corrige le texte : la voix vient après. Elle libère aussi le modèle.
        try:
            started = time.monotonic()
            log.info(msgs.get("checking_figures", "Checking facts..."))
            # Des centaines de phrases au format long : le contrôle n'y explique que ses refus
            label = "figure_check_brief" if length == "long" else "figure_check"
            if length == "long":
                content, defined = add_definitions(content, L)
                log.info(msgs["definitions_added"].format(count=defined))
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
                   "podcast_a_verifier.txt": figures_report(changes, L)}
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


HELP_TEXT = """Usage: ./run.sh [--lang LANG] [--theme THEME] [--format FORMAT] [--subparts N] [--plan FILE] [--no-cache] [--debug] [TITLE]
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
        create_podcast(topic=(leftover if args else None), lang=lang_arg, theme=theme_arg, length=length, parts=parts, subparts=subparts)
    except SearchSuspended as e:
        log.error(f"Podcast annulé : {e}. Réessayez plus tard, ou depuis une autre adresse")
        sys.exit(SEARCH_SUSPENDED_EXIT)
    except Exception:
        log.exception("Échec de la génération du podcast")
        sys.exit(1)