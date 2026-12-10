"""Mnemo Cortex sqlite-vec backed vector index (v4 Phase 2).

Per-agent SQLite database with two tables:
  - vec_sources: memory_id, text, source_file, created_at (rebuild-from-text source)
  - vec_embeddings: vec0 virtual table, FLOAT[768] (nomic-embed-text)

Auto-detected operating modes (decided at first init for a tenant):
  - migration: tenant memory_dir already has JSON entries on disk
  - clean: tenant memory_dir is empty

Migration mode schedules a one-shot backfill that re-embeds existing memory
entries. Clean mode just initializes an empty index. New writes flow into
the same vec0 table either way.

Dimension is locked to 768 (nomic-embed-text). Mismatched-dim vectors are
rejected at insert time and surfaced to the caller — silent vector loss is
worse than a loud crash (Vapor Truth).
"""
from __future__ import annotations

import json
import logging
import math
import functools
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable, Iterable, Optional

import httpx
import sqlite_vec

from agentb.fsutil import atomic_write_text, locked_record

log = logging.getLogger("agentb.vec")

EMBED_DIM = 768  # nomic-embed-text
SCHEMA_VERSION = 3  # v3: bounded Analyst/Muse lens progress index

# nomic-embed-text accepts ~2048 tokens. For typical English prose that's
# ~6-8k chars, but path-heavy content (long file URIs, UUIDs, hash strings)
# tokenizes much denser — a 6000-char wiki FILE INDEX batch still 400'd
# on production data because the path tokens consumed more of the window
# than a chars-based estimate predicted. 4000 chars is conservative enough
# to survive the worst observed shapes while still retaining useful signal.
# Oversize entries get truncated with a warning; the truncated text is what
# lands in vec_sources so source and vector stay consistent.
MAX_EMBED_INPUT_CHARS = 4000


@dataclass
class VecHit:
    memory_id: str
    text: str
    distance: float
    source_file: Optional[str] = None
    created_at: Optional[float] = None
    category: Optional[str] = None


@dataclass
class LexHit:
    """One lexical-lane hit. `score` is positive, higher is better."""
    memory_id: str
    text: str
    score: float
    source_file: Optional[str] = None
    created_at: Optional[float] = None
    category: Optional[str] = None


# Words that carry no lexical evidence on their own. Deliberately short:
# BM25's idf already discounts common words, this list only keeps the
# MATCH expression from being ten OR-terms of filler. Anything a prompt
# would say about ITSELF ("what did we decide") rather than about the memory.
_LEX_STOPWORDS = frozenset("""
a an the and or but if then so of to in on at by for from with without into
onto over under about as is are was were be been being am do does did done
have has had having will would shall should can could may might must
what which who whom whose when where why how this that these those there
here it its it's we our us you your they them their he she his her i me my
not no yes any all some each every much many more most very just also
than too again ever never now still yet only even
""".split())
_LEX_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
# 4.21.3: a dotted number run — a version ('4.20.2', '2026.9.7', an
# optional 'v' in front) or a dotted address. The tokenizer splits it on
# the dots on BOTH sides of the match, so the run is searched as an FTS5
# PHRASE (its tokens adjacent, in order) rather than OR-ed as '20' and
# '2': before, '4.20.2' contributed one common token and the memory
# holding it sat at lexical rank 19 (CC2 diagnostic, 2026-09-10).
# Guards: not glued to a word on either side, and not entered mid-word
# after a dot ('rev4.20.2' yields no run rather than the junk '20.2';
# '4.20.2v' yields none rather than a backtracked '4.20' — review,
# 2026-09-10). Glued spellings are the stated limit.
_LEX_DOTTED = re.compile(r"(?<![^\W_])(?<![^\W_]\.)v?\d+(?:\.\d+)+(?!\.?[^\W_])", re.UNICODE)
LEX_MAX_TERMS = 12
LEX_SCHEMA = 5  # bump to force every index to rebuild its lexical table on next open (2: phon column, 4.22.0; 3: ch->x keys, 4.22.1; 4: names-only keys, 4.22.2; 5: media column, 4.24.0)
# 4.22.0 — the phonetic fallback. A name-shaped word the store has never
# seen ("Elenore", "Fershow") gets its phonetic key OR-ed into the MATCH
# against the `phon` column, so the memory that spells it "Eleanor" /
# "Fershaw" is still a lexical candidate. 4.22.2: the column holds keys of
# NAME-shaped words only (capitalised in the memory) — a name search, not a
# sound-alike lane for every word. Only words of PHON_MIN_LEN+
# letters with a key of PHON_MIN_KEY+ characters take part: a three-letter
# name has no skeleton to match on ("guy" and "gay" would fold), and only
# when the word's own document count is ZERO — a correctly spelled name
# never picks up its sound-alikes. At most PHON_MAX_QUERY_KEYS per query.
PHON_MIN_LEN = 4
PHON_MIN_KEY = 3
PHON_MAX_QUERY_KEYS = 4
# 4.24.0 — media association (Guy, 2026-09-15: "the association between
# .mp3 and .ogg should stand out screaming ... media ... associate"). A
# file's extension is a FORMAT, not part of its name: Guy asks for
# "RockLobster.mp3", the disk holds "rock-lobster-alert.ogg", and the only
# memory the bare token "mp3" picked out was the one that had learned the
# wrong extension from his words. Both sides now key the extension to a
# media CLASS in the `media` column — mp3, ogg and wav all say "audio" —
# and the extension itself never becomes a text term. Four classes, chosen
# for this fleet: audio, image, video, and model (the 3D-print formats of
# Project Sparks). An extension outside the table is an ordinary token.
MEDIA_CLASSES: dict[str, str] = {
    **{e: "audio" for e in ("mp3", "ogg", "oga", "wav", "flac", "m4a", "aac", "wma", "aiff", "aif")},
    **{e: "image" for e in ("png", "jpg", "jpeg", "gif", "webp", "svg", "bmp", "tiff", "tif", "heic")},
    **{e: "video" for e in ("mp4", "mkv", "mov", "avi", "webm", "m4v")},
    **{e: "model" for e in ("stl", "3mf", "glb", "gltf", "fbx")},
}
# Not in the table (review 2026-09-15): extensions that are English words or
# code idioms — step, stp, opus, blend, obj ("file.Step 3", "claude.opus",
# "self.obj") — would delete a real term and add a false class.
# a media extension: after a dot, not glued to a following word character
_LEX_MEDIA_EXT = re.compile(r"\.(" + "|".join(sorted(MEDIA_CLASSES, key=len, reverse=True)) + r")(?![^\W_])", re.IGNORECASE)
# a CamelCase run ("RockLobster", "OpenClaw"): the lower->upper seam. The
# unicode61 tokenizer keeps it as one token, so a query's "RockLobster"
# never met the store's "Rock Lobster". The glued token is KEPT (the store
# writes "OpenClaw" glued) and the parts are added after it.
_LEX_CAMEL = re.compile(r"[^\W\d_]*[a-z][A-Z][^\W\d_]*")
_LEX_CAMEL_SEAM = re.compile(r"(?<=[a-z])(?=[A-Z])")
# Pruning (2026-09-10): a term present in most of the store is what makes
# the FTS5 MATCH slow (every matching row is BM25-scored, LIMIT does not
# bound the work — 87 ms for eight common words on a 17k-row tenant vs
# 0.2 ms for a rare identifier) and is exactly what BM25's idf values least.
# A term is dropped when its document count exceeds LEX_COMMON_FRACTION of
# the rows AND LEX_COMMON_MIN rows — the floor keeps a small store (the
# recall harnesses' 44 and 75 memories) unpruned, so every term still counts
# there. A prompt of only common words yields no lexical evidence at all,
# which is the honest answer: those words pick nothing out.
LEX_COMMON_FRACTION = 0.10
LEX_COMMON_MIN = 50
# Exact identifiers (4.21.1): an identifier-shaped term that appears in at
# most LEX_EXACT_MAX_DF memories is a PIN, not a topic — a commit hash, an
# advisory id, a CVE. The memory that holds it is served first (server.py),
# because on a real tenant a long, diffuse memory that carries the hash
# sits far below the pool's top on cosine and no honest lexical weight
# lifts it (live smoke 2026-09-10: the cc tenant, 'what happened with
# commit 379f571', 20 vector chunks served, the one memory holding the
# hash absent — CC2's diagnostic put it at lexical rank 19, cut by the
# lane's own top_k before the ranker saw it).
# Shape: letters AND digits at 4+ chars ('379f571', '7q2x', 'c6xx'), or
# all digits at 5+ ('50001', '40412') — a bare 4-digit number ('2000
# words', a year) pinned an unrelated memory in review, so it is out; the
# 4-digit ports ('9137') go with it, the honest trade. The df cap is 25,
# not 5: auto-capture echoes every query and bus receipt that mentions a
# hash, so a discussed identifier sits in a dozen memories and is still
# the thing the prompt named. A year or a port everyone mentions is in
# hundreds and stays a topic. The served window is protected separately
# (ranking.exact_first limit): pins re-order it, never own it.
LEX_EXACT_MAX_DF = 25
LEX_EXACT_MIN_LEN = 4        # letters + digits
LEX_EXACT_MIN_LEN_DIGITS = 5  # digits only


_PHON_INITIAL_SILENT = ("kn", "gn", "pn", "wr")
# 4.22.1: "ch" folds to the sh-sound, Metaphone's rule — Guy's friend is
# spelt Ferchau and said "Fershaw"; before this the two keyed apart (frk /
# frx). Metaphone's two exceptions keep the hard k: "sch" -> sk (school)
# and "chr" -> kr (Christina = Kristina). "anchor"/"Michael" still key as
# x: the stated trade.
_PHON_DIGRAPHS = (("sch", "sk"), ("chr", "kr"), ("ch", "x"), ("ph", "f"), ("ck", "k"), ("sh", "x"), ("th", "0"))
_PHON_SILENT_GH = re.compile(r"(?<=[a-z])gh")
_PHON_SOFT_C = re.compile(r"c(?=[eiy])")
_PHON_DROP = re.compile(r"[aeiouyhw]")
_PHON_DOUBLE = re.compile(r"(.)\1+")


@functools.lru_cache(maxsize=1 << 16)
def phonetic_key(word: str) -> str:
    """A consonant-skeleton key for a name-shaped word, "" when the word is
    too short to have one. Built from zero for the misspelled-name case
    (Guy, 2026-09-13: Opie searched "Elenore", the records say "Eleanor").
    Soundex was tried first and folds too much ("guy"/"gay", "rocky"/"ricky",
    "andre"/"andrea" all collide); this key keeps the first letter and
    the consonant skeleton after common English spellings are normalised:
    initial silent clusters dropped (knight -> night), ph->f, ck->k, sch->sk,
    sh, ch and th to one symbol each, silent gh after a letter dropped, soft c
    -> s, hard c and q -> k, z -> s, vowels and h/w/y dropped after the first
    letter, letter runs collapsed ("misisipi" and "mississippi" agree).
    "elenore", "eleanor", "elinor" -> "elnr";
    "fershow"/"fershaw"/"ferchau" -> "frx"; "hutchins" != "hutchinson". Lower-case
    letters and the digit 0 only, so the key is one unicode61 token on
    both sides of the match."""
    w = word.lower()
    if len(w) < PHON_MIN_LEN or not w.isalpha() or not w.isascii():
        return ""
    for pre in _PHON_INITIAL_SILENT:
        if w.startswith(pre):
            w = w[1:]
            break
    for src, dst in _PHON_DIGRAPHS:
        w = w.replace(src, dst)
    w = _PHON_SILENT_GH.sub("", w)
    w = _PHON_SOFT_C.sub("s", w)
    w = w.replace("c", "k").replace("q", "k").replace("z", "s")
    key = w[0] + _PHON_DROP.sub("", w[1:])
    key = _PHON_DOUBLE.sub(r"\1", key)
    return key if len(key) >= PHON_MIN_KEY else ""


def is_name_shaped(tok: str) -> bool:
    """A proper-name-shaped token as it appears in the memory: capitalised
    initial, not shouted (ECONNRESET is an identifier), letters only."""
    return tok[0].isupper() and not tok.isupper() and tok.isalpha()


def phonetic_keys(text: str) -> str:
    """The distinct phonetic keys of a memory's NAME-shaped words, space-
    joined for the `phon` column (stopwords and short words contribute
    nothing). 4.22.2 (Guy, 2026-09-14): a name search and a word search are
    different searches with different criteria — a name is matched by
    sound, a word by its spelling — so everyday words never enter the
    column. Before this every word keyed: "fresh" keyed the same as the
    surname Fershaw and sat in ~1,000 memories of a working tenant, so the
    name's phonetic evidence ranked 428th of 1,005 (CC2, 4.22.1 live proof).
    A sentence-initial common word still keys; that noise is rare."""
    keys: set[str] = set()
    for tok in _LEX_TOKEN.findall(text):
        if not is_name_shaped(tok) or tok.lower() in _LEX_STOPWORDS:
            continue
        key = phonetic_key(tok)
        if key:
            keys.add(key)
    return " ".join(sorted(keys))


def media_classes(text: str) -> list[str]:
    """The distinct media classes of the file extensions in `text`, sorted
    (4.24.0). "RockLobster.mp3" -> ["audio"]; "rock-lobster-alert.ogg" ->
    ["audio"]; "screenshot.png and demo.mp4" -> ["image", "video"]. Used
    on both sides: space-joined into the `media` column at index time, and
    OR-ed as media:"<class>" terms at query time. A bare word ("audio",
    "mp3" with no dot) is not an extension and adds nothing."""
    return sorted({MEDIA_CLASSES[m.group(1).lower()] for m in _LEX_MEDIA_EXT.finditer(text)})


def prompt_words(text: str) -> str:
    """Lower-cased words of `text` for whole-name matching (4.24.0, the facts
    store's locked_for_prompt): CamelCase split, media extensions dropped,
    every non-alphanumeric run one space — "where is RockLobster.mp3" ->
    "where is rocklobster rock lobster", "IGOR-2" -> "igor 2"."""
    t = _split_camel(_LEX_MEDIA_EXT.sub(" ", text or ""))
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def _split_camel(prompt: str) -> str:
    """Append the words of every CamelCase run to the prompt, keeping the
    run itself in place (4.24.0)."""
    parts = [_LEX_CAMEL_SEAM.sub(" ", m.group(0)) for m in _LEX_CAMEL.finditer(prompt)]
    return prompt + (" " + " ".join(parts) if parts else "")


def is_phrase(term: str) -> bool:
    """A lexical term that is more than one FTS5 token — a dotted run from
    lexical_terms(). Searched and counted as a phrase, never a vocab seek."""
    return _LEX_TOKEN.fullmatch(term) is None


def is_identifier_shaped(term: str) -> bool:
    """Letters and digits mixed at LEX_EXACT_MIN_LEN+, or digits only at
    LEX_EXACT_MIN_LEN_DIGITS+, or (4.21.3) a dotted run of three or more
    parts: '4.20.2' and '2026.9.7' pin, '3.12' and '1.5' stay topics — a
    two-part number is a Python or a page size as often as a release."""
    if not any(ch.isdigit() for ch in term):
        return False
    if is_phrase(term):
        return term.count(".") >= 2
    if term.isdigit():
        return len(term) >= LEX_EXACT_MIN_LEN_DIGITS
    return len(term) >= LEX_EXACT_MIN_LEN


def lexical_terms(prompt: str) -> list[str]:
    """Turn a prompt into the lexical lane's search terms, [] when nothing
    in it is worth matching.

    Tokenises the way FTS5's default unicode61 tokenizer does (runs of
    letters/digits; `-`, `.`, `_`, `/` all split) so "GHSA-8cw4-87c7-c6xx"
    becomes the same four tokens on both sides of the match. A dotted
    number run ("4.20.2", "v2026.9.7") is lifted out whole as a PHRASE
    term (4.21.3). Drops stopwords and short filler (alpha < 3 chars;
    digit-bearing tokens keep from 2 chars so "c6xx" stays).
    Digit-bearing tokens (ids, hashes, ports, versions) go first: they are
    the identifiers the lane exists for, and the term cap trims from the
    tail. VecStore.lexical_search turns the list into a MATCH expression —
    every term quoted, so no prompt character reaches the parser, and
    OR-ed: a prompt is a question, not a phrase, and the AND FTS5 applies
    by default would match nothing."""
    seen: set[str] = set()
    ids: list[str] = []
    words: list[str] = []
    # 4.24.0: a media extension is a format, not a word — it is keyed by
    # class (media_classes) and removed here so "mp3" never becomes a term;
    # a CamelCase run also contributes its words (see _LEX_CAMEL).
    lowered = _split_camel(_LEX_MEDIA_EXT.sub(" ", prompt)).lower()
    # 4.21.3: dotted runs first, as phrases. A three-part run (the shape
    # that pins) goes in BOTH spellings — the store writes 'v4.20.2' and
    # '4.20.2' about equally (changelog vs bus), and a phrase matches only
    # its own tokens, adjacent and in order. Other shapes (an address, a
    # price, a clock time, a four-part build) get one spelling: the 'v'
    # form of 192.0.2.7 is a guaranteed miss that still costs a term slot
    # and two doc counts (review, 2026-09-10). The run's own digits never
    # reach the token loop below: '20' alone is filler.
    for run in _LEX_DOTTED.findall(lowered):
        spellings = [run]
        if run.count(".") == 2:
            spellings.append(run[1:] if run.startswith("v") else "v" + run)
        for spelling in spellings:
            if spelling not in seen:
                seen.add(spelling)
                ids.append(spelling)
    lowered = _LEX_DOTTED.sub(" ", lowered)
    for tok in _LEX_TOKEN.findall(lowered):
        if tok in seen or tok in _LEX_STOPWORDS:
            continue
        has_digit = any(ch.isdigit() for ch in tok)
        if len(tok) < (2 if has_digit else 3):
            continue
        seen.add(tok)
        (ids if has_digit else words).append(tok)
    return (ids + words)[:LEX_MAX_TERMS]


class VecDimMismatch(ValueError):
    """Raised when a write attempts to insert a vector of the wrong dimension."""


class VecStore:
    """Per-tenant sqlite-vec index over memory entries."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = self._connect()
        try:
            self._ensure_schema()
            self._ensure_unit_norm()
        except BaseException:
            # A half-built store is never returned, so nothing would call
            # close(); on Windows the open handle pins the index file
            # (snag-mnemo-vecstore-init-leaks-connection). close() never
            # raises, so the original error is the one the caller sees.
            self.close()
            raise

    def _connect(self) -> sqlite3.Connection:
        # FastAPI lifespan setup and request handling may run on different
        # worker threads (notably TestClient, and some ASGI deployments).
        # sqlite is built in serialized mode; permit the connection to follow
        # the app while bounded dedup queries use their own worker connection.
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)
        except BaseException:
            try:
                conn.close()
            except Exception:
                pass
            raise
        return conn

    def _ensure_unit_norm(self) -> int:
        """v4.18.4 one-time migration: rows written before vectors were
        normalised at the boundary keep whatever length the provider gave
        them. Against a unit query such a row sits at L2 ~|v| — behind every
        row written since, for ever. Scale every non-unit row in place (a
        pure vector op, no re-embedding) and stamp vec_meta so this scan
        runs once per index. Batched: each batch is its own transaction so
        the write lock is held for milliseconds, and the work is idempotent
        (a unit row is skipped), so a crash or a concurrent opener mid-way
        simply resumes on the next open. Cost is one read of every stored
        vector, once (measured ~3 s / 20k rows on the all-unit live case).
        Returns the number of rows fixed."""
        row = self._conn.execute("SELECT value FROM vec_meta WHERE key = 'unit_norm'").fetchone()
        if row is not None:
            return 0
        fixed = 0
        batch = 500
        ids = [r[0] for r in self._conn.execute("SELECT memory_id FROM vec_sources ORDER BY memory_id").fetchall()]
        for start in range(0, len(ids), batch):
            chunk = ids[start:start + batch]
            marks = ",".join("?" * len(chunk))
            rows = self._conn.execute(
                f"SELECT memory_id, embedding FROM vec_embeddings WHERE memory_id IN ({marks})", chunk).fetchall()
            with self._conn:
                for r in rows:
                    vec = _deserialize_vector(r["embedding"])
                    n = math.sqrt(sum(x * x for x in vec))
                    if n > 0.0 and abs(n - 1.0) > 1e-3:
                        self._conn.execute("DELETE FROM vec_embeddings WHERE memory_id = ?", (r["memory_id"],))
                        self._conn.execute("INSERT INTO vec_embeddings(memory_id, embedding) VALUES (?, ?)",
                                           (r["memory_id"], _serialize_vector(unit_vector(vec))))
                        fixed += 1
        with self._conn:
            self._conn.execute("INSERT OR REPLACE INTO vec_meta(key, value) VALUES ('unit_norm', '1')")
        if fixed:
            log.warning(f"vec index {self.db_path}: normalised {fixed} pre-4.18.4 non-unit row(s) in place")
        return fixed

    def _ensure_schema(self) -> None:
        self._conn.executescript(f"""
            PRAGMA journal_mode=WAL;

            CREATE TABLE IF NOT EXISTS vec_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS vec_sources (
                memory_id TEXT PRIMARY KEY,
                text TEXT NOT NULL,
                source_file TEXT,
                created_at REAL NOT NULL,
                category TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_vec_sources_created ON vec_sources(created_at DESC);

            CREATE VIRTUAL TABLE IF NOT EXISTS vec_embeddings USING vec0(
                memory_id TEXT PRIMARY KEY,
                embedding FLOAT[{EMBED_DIM}]
            );

            -- v4.1: recall access tracking, feeds the composite ranking's
            -- access-frequency signal. Kept here (not in the memory JSONs)
            -- so serving a recall never rewrites a memory file.
            CREATE TABLE IF NOT EXISTS recall_stats (
                memory_id TEXT PRIMARY KEY,
                access_count INTEGER NOT NULL DEFAULT 0,
                last_accessed REAL
            );

            CREATE TABLE IF NOT EXISTS lens_processed (
                memory_id TEXT NOT NULL,
                lens TEXT NOT NULL,
                processed_at REAL NOT NULL,
                PRIMARY KEY(memory_id, lens)
            );

            -- v4.21: the lexical lane. FTS5 over the same text the vectors
            -- were built from, so an exact identifier (an advisory id, an
            -- error string, a file name, a commit hash) is found by the
            -- words it contains when the embedding geometry misses it. A
            -- standalone table (not external-content over vec_sources: that
            -- table's rowid is implicit and VACUUM may renumber it); the
            -- text is short and stored twice on purpose.
            -- 4.24.0: 'media' holds the media CLASSES of the file extensions
            -- in the text (audio/image/video/model) — see media_classes().
            CREATE VIRTUAL TABLE IF NOT EXISTS vec_lex USING fts5(
                memory_id UNINDEXED,
                text,
                phon,
                media
            );
            -- per-term document counts over vec_lex (an FTS5 index seek per
            -- lookup): lexical_search prunes the terms that match most of
            -- the store before running the MATCH — see LEX_COMMON_FRACTION.
            -- 4.22.0: 'col' mode, so a document count can be asked of the
            -- text column alone — the phon column's keys are not words.
            CREATE VIRTUAL TABLE IF NOT EXISTS vec_lex_vocab USING fts5vocab('vec_lex', 'col');
        """)
        # v4.21: an index created before the lexical table has rows in
        # vec_sources and none in vec_lex; rebuild the lexical side from the
        # source text ONCE and stamp vec_meta, the way unit_norm is stamped.
        # The stamp is the guard: dedup opens a fresh VecStore on every
        # /writeback, and probing the FTS5 table's row count on each open
        # was measured at ~28 ms on a 17k-row tenant (review, 2026-09-10).
        # Bumping LEX_SCHEMA (a tokenizer change, say) forces one rebuild
        # everywhere; so does deleting the key by hand. A downgrade to 4.20
        # writes vec_sources without vec_lex — memories written under the
        # old binary lack lexical evidence until the key is cleared; they
        # are still found by the vectors (disclosed in the 4.21.0 notes).
        # 4.22.0 migration: a 4.21 index carries a two-column vec_lex and a
        # 'row'-mode vocab. CREATE IF NOT EXISTS cannot reshape either, so
        # both are dropped and re-made in the new shape (the data is the
        # source text, rebuilt below); clearing the stamp forces that rebuild.
        lex_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(vec_lex)")}
        vocab_row = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'vec_lex_vocab'").fetchone()
        vocab_sql = (vocab_row["sql"] if vocab_row and vocab_row["sql"] else "")
        # 4.24.0: same path adds the media column — a 4.22/4.23 index is
        # re-made in the four-column shape and rebuilt below.
        if "phon" not in lex_cols or "media" not in lex_cols or "'col'" not in vocab_sql:
            self._conn.executescript("""
                DROP TABLE IF EXISTS vec_lex_vocab;
                DROP TABLE IF EXISTS vec_lex;
                CREATE VIRTUAL TABLE vec_lex USING fts5(memory_id UNINDEXED, text, phon, media);
                CREATE VIRTUAL TABLE vec_lex_vocab USING fts5vocab('vec_lex', 'col');
                DELETE FROM vec_meta WHERE key = 'lex_schema';
            """)
            log.info(f"vec index {self.db_path}: lexical table re-made in the 4.24 shape (text + phon + media)")
        stamp = self._conn.execute(
            "SELECT value FROM vec_meta WHERE key = 'lex_schema'").fetchone()
        if stamp is None or stamp["value"] != str(LEX_SCHEMA):
            n_src = self._conn.execute("SELECT COUNT(*) AS n FROM vec_sources").fetchone()["n"]
            self._conn.execute("DELETE FROM vec_lex")
            # 4.22.0: the phon column is computed in Python, so the rebuild
            # walks the rows (one pass; the key function is a few regexes).
            src_rows = self._conn.execute("SELECT memory_id, text FROM vec_sources")
            self._conn.executemany(
                "INSERT INTO vec_lex(memory_id, text, phon, media) VALUES (?, ?, ?, ?)",
                ((r["memory_id"], r["text"], phonetic_keys(r["text"]), " ".join(media_classes(r["text"])))
                 for r in src_rows))
            self._conn.execute(
                "INSERT OR REPLACE INTO vec_meta(key, value) VALUES ('lex_schema', ?)", (str(LEX_SCHEMA),))
            log.info(f"vec index {self.db_path}: lexical lane built over {n_src} row(s) (lex_schema {LEX_SCHEMA})")
        # v2 (#468): `category` column on an existing v1 table. Additive and
        # idempotent — old code ignores the column, search-without-category is
        # unchanged, so this is safe to run live. The column starts NULL on
        # existing rows; `backfill_categories` (migrate vec-backfill) populates
        # it from disk truth, and every upsert keeps it current thereafter.
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(vec_sources)")}
        if "category" not in cols:
            self._conn.execute("ALTER TABLE vec_sources ADD COLUMN category TEXT")
        self._conn.execute(
            "INSERT OR REPLACE INTO vec_meta(key, value) VALUES (?, ?)",
            ("schema_version", str(SCHEMA_VERSION)),
        )
        self._conn.execute(
            "INSERT OR IGNORE INTO vec_meta(key, value) VALUES (?, ?)",
            ("embed_dim", str(EMBED_DIM)),
        )
        self._conn.commit()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    # ── Writes ──

    def upsert(
        self,
        memory_id: str,
        text: str,
        embedding: list[float],
        *,
        source_file: Optional[str] = None,
        created_at: Optional[float] = None,
        category: Optional[str] = None,
    ) -> None:
        """Insert or replace a memory's source text and embedding.

        `category` (#468) is the same value the memory JSON carries, promoted to
        a column so category-filtered search filters inside the kNN instead of
        reading every candidate's JSON. The handler's disk-truth filter stays the
        correctness authority — this column is a pre-filter for speed.
        """
        if len(embedding) != EMBED_DIM:
            raise VecDimMismatch(
                f"Expected embedding of dim {EMBED_DIM}, got {len(embedding)}. "
                f"memory_id={memory_id}. Refusing silent vector loss."
            )
        ts = created_at if created_at is not None else time.time()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO vec_sources(memory_id, text, source_file, created_at, category)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(memory_id) DO UPDATE SET
                    text = excluded.text,
                    source_file = excluded.source_file,
                    created_at = excluded.created_at,
                    category = excluded.category
                """,
                (memory_id, text, source_file, ts, category),
            )
            self._conn.execute("DELETE FROM vec_lex WHERE memory_id = ?", (memory_id,))
            self._conn.execute("INSERT INTO vec_lex(memory_id, text, phon, media) VALUES (?, ?, ?, ?)",
                               (memory_id, text, phonetic_keys(text), " ".join(media_classes(text))))
            self._conn.execute(
                "DELETE FROM vec_embeddings WHERE memory_id = ?",
                (memory_id,),
            )
            self._conn.execute(
                "INSERT INTO vec_embeddings(memory_id, embedding) VALUES (?, ?)",
                (memory_id, _serialize_vector(unit_vector(embedding))),
            )

    def delete(self, memory_id: str) -> None:
        self.delete_many([memory_id])

    def delete_many(self, memory_ids: Iterable[str], chunk: int = 500) -> None:
        """The one delete path: every table, one transaction. vec_lex keys
        memory_id UNINDEXED, so each DELETE there scans the table; a chunked
        IN (...) pays that once per chunk, not once per id (item 14 C: 5,000
        single deletes blocked the loop ~18 s on a Linux laptop, one transaction 0.6 s)."""
        ids = list(dict.fromkeys(memory_ids))
        with self._conn:
            for start in range(0, len(ids), chunk):
                part = ids[start:start + chunk]
                marks = ",".join("?" * len(part))
                for table in ("vec_sources", "vec_lex", "vec_embeddings"):
                    self._conn.execute(
                        f"DELETE FROM {table} WHERE memory_id IN ({marks})", part)

    def update_category(self, memory_id: str, category: Optional[str]) -> None:
        """Refresh a memory's category column without re-embedding.

        Reclassification rewrites the JSON category but historically left
        vec_sources untouched (category was disk-only). Now that category is a
        search pre-filter column, a stale value would wrongly EXCLUDE a
        reclassified memory from category-filtered recall — a silent
        false-negative. Every reclassify path must call this so the column
        tracks disk truth. No-op if the memory isn't indexed.
        """
        with self._conn:
            self._conn.execute(
                "UPDATE vec_sources SET category = ? WHERE memory_id = ?",
                (category, memory_id),
            )

    # ── Reads ──

    def pending_lens_sources(self, lens: str, limit: int) -> list[tuple[str, str]]:
        """Return oldest indexed session logs not yet processed by a lens."""
        rows = self._conn.execute(
            """
            SELECT s.memory_id, s.source_file
            FROM vec_sources AS s
            LEFT JOIN lens_processed AS p
              ON p.memory_id = s.memory_id AND p.lens = ?
            WHERE s.category = 'session_log' AND p.memory_id IS NULL
            ORDER BY s.created_at ASC, s.memory_id ASC
            LIMIT ?
            """, (lens, max(0, int(limit))),
        ).fetchall()
        return [(r["memory_id"], r["source_file"] or "") for r in rows]

    def session_log_source_count(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM vec_sources WHERE category = 'session_log'"
        ).fetchone()
        return int(row["n"])

    def mark_lens_processed(self, memory_id: str, lens: str) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO lens_processed(memory_id, lens, processed_at) "
                "VALUES (?, ?, ?)", (memory_id, lens, time.time()),
            )

    def search(
        self,
        query_embedding: list[float],
        *,
        top_k: int = 8,
        include_category: Optional[str] = None,
        exclude_categories: Optional[Iterable[str]] = None,
        overfetch_multiplier: int = 5,
    ) -> list[VecHit]:
        """kNN search, optionally category-filtered inside the index (#468).

        Without a category filter this is the original top-k nearest search.

        With `include_category` and/or `exclude_categories`, the kNN fetches
        `top_k * overfetch_multiplier` candidates and filters them by the
        `category` column, returning the nearest `top_k` survivors. This keeps
        a session_log-dominated store from handing back an all-hidden top-k that
        forces the slow L3 disk-walk — the category-blindness this fixes.

        Filter semantics mirror the handler's metadata predicate exactly so the
        column stays a pure pre-filter (the disk-truth check remains authority):
          - include: keep only rows whose category == include_category
            (a NULL-category row can't satisfy a positive category filter)
          - exclude: drop rows whose category is in exclude_categories
            (a NULL-category row is NOT excluded — unknown ≠ hidden)
        If the filtered set is smaller than top_k, the partial set is returned —
        the caller must NOT fall through to L3 (partial beats a timeout).
        """
        if len(query_embedding) != EMBED_DIM:
            raise VecDimMismatch(
                f"Query embedding dim {len(query_embedding)} != index dim {EMBED_DIM}"
            )
        exclude = set(exclude_categories or ())
        filtering = bool(include_category) or bool(exclude)
        k = top_k * overfetch_multiplier if filtering else top_k
        rows = self._conn.execute(
            """
            SELECT s.memory_id, s.text, s.source_file, s.created_at, s.category, v.distance
            FROM vec_embeddings v
            JOIN vec_sources s ON s.memory_id = v.memory_id
            WHERE v.embedding MATCH ? AND k = ?
            ORDER BY v.distance
            """,
            (_serialize_vector(unit_vector(query_embedding)), k),
        ).fetchall()
        hits: list[VecHit] = []
        for r in rows:
            cat = r["category"]
            if include_category is not None and cat != include_category:
                continue
            if cat is not None and cat in exclude:
                continue
            hits.append(
                VecHit(
                    memory_id=r["memory_id"],
                    text=r["text"],
                    distance=float(r["distance"]),
                    source_file=r["source_file"],
                    created_at=r["created_at"],
                    category=cat,
                )
            )
            if filtering and len(hits) >= top_k:
                break
        return hits

    def lexical_search(
        self,
        terms: list[str],
        *,
        top_k: int = 8,
        include_category: Optional[str] = None,
        exclude_categories: Optional[Iterable[str]] = None,
        overfetch_multiplier: int = 5,
        prune: bool = True,
        phonetic: bool = True,
        media: Optional[list[str]] = None,
    ) -> list[LexHit]:
        """The lexical lane (v4.21): BM25 over the stored text.

        `media` (4.24.0) are the classes from media_classes(prompt); each is
        OR-ed against the `media` column, so a prompt naming any audio file
        is lexical evidence for every memory that names one. A class is a
        CO-SIGNAL: it joins only when at least one text term survived
        pruning — "the .png" alone picks nothing out, "RockLobster.mp3"
        picks out rock + lobster and the class ranks the audio memories
        among them. A class most of the store carries is pruned like a
        common word (same ceiling, computed once).

        `terms` come from lexical_terms(); terms that match most of the
        store are pruned first (LEX_COMMON_FRACTION), the rest are quoted
        and OR-ed into the MATCH expression, so prompt punctuation can never
        reach the parser. Hits come back best first with a POSITIVE score
        (FTS5's bm25() is negative-is-better; negated here so callers reason
        in one direction). Category filtering mirrors search() exactly —
        include must equal, exclude drops, NULL is never excluded — and
        over-fetches the same way so a filtered lane still fills.
        """
        # prune=False for terms already known rare (the exact pass): the
        # prune's COUNT(*) over the vec0 table was 97% of a single-term
        # seek's cost in review (2.9 ms of 3.0 on 17k rows).
        if prune:
            terms = self.prune_common_terms(terms)
        if not terms:
            return []
        media = list(media or ())
        if media and prune:
            ceiling = self._common_ceiling()
            media = [m for m in media if self.term_doc_count(m, col="media") <= ceiling]
        # FTS5 escapes a quote inside a phrase by doubling it; the tokenizer
        # never emits one, but a caller handing terms in raw still gets a
        # string the parser cannot read as syntax.
        # every lexical term is qualified to the text column: an unqualified
        # FTS5 term matches EVERY column, and 130 dictionary words ("msg",
        # "url", "err", "ids") are some other word's phonetic key (review
        # 2026-09-13) — only the fallback below may touch phon.
        clauses = ['text:"' + t.replace('"', '""') + '"' for t in terms]
        clauses += [f'media:"{m}"' for m in media]
        match = " OR ".join(clauses)
        # 4.22.0: an unseen name-shaped word searches by sound as well
        if phonetic:
            keys = self.phonetic_fallback(terms)
            if keys:
                match += "".join(f' OR phon:"{k}"' for k in keys)
        exclude = set(exclude_categories or ())
        filtering = bool(include_category) or bool(exclude)
        k = top_k * overfetch_multiplier if filtering else top_k
        rows = self._conn.execute(
            """
            SELECT s.memory_id, s.text, s.source_file, s.created_at, s.category,
                   bm25(vec_lex) AS score
            FROM vec_lex
            JOIN vec_sources s ON s.memory_id = vec_lex.memory_id
            WHERE vec_lex MATCH ?
            ORDER BY score
            LIMIT ?
            """,
            (match, k),
        ).fetchall()
        hits: list[LexHit] = []
        for r in rows:
            cat = r["category"]
            if include_category is not None and cat != include_category:
                continue
            if cat is not None and cat in exclude:
                continue
            hits.append(
                LexHit(
                    memory_id=r["memory_id"],
                    text=r["text"],
                    score=-float(r["score"]),
                    source_file=r["source_file"],
                    created_at=r["created_at"],
                    category=cat,
                )
            )
            if filtering and len(hits) >= top_k:
                break
        return hits

    def phonetic_fallback(self, terms: list[str]) -> list[str]:
        """The phonetic keys to add for `terms` (4.22.0): only a plain word
        of PHON_MIN_LEN+ letters that NO memory contains (one vocab seek
        each) contributes its key; a word the store spells the same way is
        matched exactly and never widened to its sound-alikes. Capped at
        PHON_MAX_QUERY_KEYS, first come."""
        keys: list[str] = []
        for t in terms:
            if is_phrase(t) or not t.isalpha() or len(t) < PHON_MIN_LEN:
                continue
            if self.term_doc_count(t) > 0:
                continue
            key = phonetic_key(t)
            if key and key not in keys:
                keys.append(key)
                if len(keys) >= PHON_MAX_QUERY_KEYS:
                    break
        return keys

    def term_doc_count(self, term: str, col: str = "text") -> int:
        """How many memories contain `term` (one FTS5 vocab seek; 0 if none).
        A phrase term (4.21.3) has no vocab row: it is counted by a MATCH
        over the phrase — under 1 ms on a 17k-row tenant for a version,
        up to ~8 ms when every token of the phrase is in nearly every row
        (spike + review, 2026-09-10); the positional check is the cheap
        part, the posting-list walk is the cost."""
        if is_phrase(term):
            row = self._conn.execute(
                "SELECT count(*) AS doc FROM vec_lex WHERE vec_lex MATCH ?",
                ('text:"' + term.replace('"', '""') + '"',)).fetchone()
            return int(row["doc"])
        row = self._conn.execute(
            "SELECT doc FROM vec_lex_vocab WHERE term = ? AND col = ?", (term, col)).fetchone()
        return int(row["doc"]) if row else 0

    def exact_terms(self, terms: list[str]) -> list[str]:
        """The identifier-shaped terms among `terms` (see is_identifier_shaped)
        present in 1..LEX_EXACT_MAX_DF memories."""
        return [t for t in terms
                if is_identifier_shaped(t) and 1 <= self.term_doc_count(t) <= LEX_EXACT_MAX_DF]

    def prune_common_terms(self, terms: list[str]) -> list[str]:
        """Drop the terms whose document count exceeds LEX_COMMON_FRACTION of
        the store (past the LEX_COMMON_MIN floor). One index seek per term."""
        if not terms:
            return []
        ceiling = self._common_ceiling()
        return [t for t in terms if self.term_doc_count(t) <= ceiling]

    def _common_ceiling(self) -> float:
        return max(LEX_COMMON_MIN, LEX_COMMON_FRACTION * self.count())

    def newest(
        self,
        query_embedding: list[float],
        *,
        n: int,
        include_category: Optional[str] = None,
        exclude_categories: Optional[Iterable[str]] = None,
    ) -> list[VecHit]:
        """The `n` most recently created rows, with each row's L2 distance
        to the (unit-normalised) query computed here — the `recent` lens's
        retrieval leg (v4.18.4). A kNN pool holds the nearest neighbours;
        on a store of thousands of near-identical session logs the newest
        one is routinely outside it. Category filters mirror search() and
        are applied IN SQL, before the LIMIT. Two statements on purpose: a
        join against vec0 made SQLite scan every embedding blob (review
        2026-09-05: 2.7 s on 20k rows vs 4 ms for the metadata alone)."""
        if len(query_embedding) != EMBED_DIM:
            raise VecDimMismatch(
                f"Query embedding dim {len(query_embedding)} != index dim {EMBED_DIM}"
            )
        q = unit_vector(query_embedding)
        where, params = [], []
        if include_category is not None:
            where.append("s.category = ?"); params.append(include_category)
        exclude = list(exclude_categories or ())
        if exclude:
            where.append(f"(s.category IS NULL OR s.category NOT IN ({','.join('?' * len(exclude))}))")
            params.extend(exclude)
        sql = "SELECT s.memory_id, s.text, s.source_file, s.created_at, s.category FROM vec_sources s"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY s.created_at DESC, s.memory_id DESC LIMIT ?"
        rows = self._conn.execute(sql, (*params, n)).fetchall()
        if not rows:
            return []
        ids = [r["memory_id"] for r in rows]
        blobs = {r["memory_id"]: r["embedding"] for r in self._conn.execute(
            f"SELECT memory_id, embedding FROM vec_embeddings WHERE memory_id IN ({','.join('?' * len(ids))})",
            ids).fetchall()}
        hits: list[VecHit] = []
        for r in rows:
            blob = blobs.get(r["memory_id"])
            if blob is None:
                continue
            vec = _deserialize_vector(blob)
            d = math.sqrt(sum((a - b) * (a - b) for a, b in zip(q, vec)))
            hits.append(VecHit(memory_id=r["memory_id"], text=r["text"], distance=d,
                               source_file=r["source_file"], created_at=r["created_at"], category=r["category"]))
        return hits

    # ── Recall access stats (v4.1, composite ranking signal) ──

    def bump_access(self, memory_ids: Iterable[str]) -> None:
        ids = [i for i in memory_ids if i]
        if not ids:
            return
        now = time.time()
        with self._conn:
            self._conn.executemany(
                """
                INSERT INTO recall_stats(memory_id, access_count, last_accessed)
                VALUES (?, 1, ?)
                ON CONFLICT(memory_id) DO UPDATE SET
                    access_count = access_count + 1,
                    last_accessed = excluded.last_accessed
                """,
                [(i, now) for i in ids],
            )

    def access_counts(self, memory_ids: Iterable[str]) -> dict[str, int]:
        ids = [i for i in memory_ids if i]
        if not ids:
            return {}
        placeholders = ",".join("?" * len(ids))
        rows = self._conn.execute(
            f"SELECT memory_id, access_count FROM recall_stats WHERE memory_id IN ({placeholders})",
            ids,
        ).fetchall()
        return {r["memory_id"]: int(r["access_count"]) for r in rows}

    def count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS n FROM vec_embeddings").fetchone()
        return int(row["n"])

    def source_files(self) -> list[tuple[str, Optional[str]]]:
        """(memory_id, source_file) for every row: what /vec/status checks
        against the memory folder (item 14 B)."""
        return [(r["memory_id"], r["source_file"]) for r in
                self._conn.execute("SELECT memory_id, source_file FROM vec_sources")]

    def source_row(self, memory_id: str) -> Optional[dict]:
        """One vec_sources row as a dict, or None: what the orphan prune
        archives before it deletes (item 14 C)."""
        row = self._conn.execute(
            "SELECT memory_id, text, source_file, created_at, category "
            "FROM vec_sources WHERE memory_id = ?", (memory_id,)).fetchone()
        return dict(row) if row else None

    def get_embedding(self, memory_id: str) -> Optional[list[float]]:
        """Read back a stored vector (v4.1 — analyst dedup needs true cosine
        against existing memories, not a kNN distance heuristic)."""
        try:
            row = self._conn.execute(
                "SELECT embedding FROM vec_embeddings WHERE memory_id = ?",
                (memory_id,),
            ).fetchone()
        except sqlite3.Error as e:
            log.warning(f"get_embedding({memory_id}) failed: {e}")
            return None
        if row is None:
            return None
        return _deserialize_vector(row["embedding"])

    def has(self, memory_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM vec_embeddings WHERE memory_id = ? LIMIT 1",
            (memory_id,),
        ).fetchone()
        return row is not None

    def missing_ids(self, candidate_ids: Iterable[str]) -> list[str]:
        ids = list(candidate_ids)
        if not ids:
            return []
        placeholders = ",".join("?" * len(ids))
        rows = self._conn.execute(
            f"SELECT memory_id FROM vec_embeddings WHERE memory_id IN ({placeholders})",
            ids,
        ).fetchall()
        present = {r["memory_id"] for r in rows}
        return [i for i in ids if i not in present]


def _serialize_vector(vec: list[float]) -> bytes:
    """sqlite-vec accepts vectors as little-endian float32 byte blobs."""
    import struct
    return struct.pack(f"<{len(vec)}f", *vec)


def unit_vector(vec: list[float]) -> list[float]:
    """Scale a vector to unit length (a zero vector is returned unchanged).

    v4.18.4 (E1, proving ground): the index stores and queries vec0 with L2
    distance, and the ranker maps that distance back to cosine assuming BOTH
    sides are unit vectors (ranking._to_cosine: cos = 1 - d^2/2). Ollama's
    nomic-embed-text happens to return unit vectors, so this held in
    production by luck of the provider. fastembed's nomic-embed-text-v1.5
    returns norm ~20: every L2 distance came out 8-17, every cosine clamped
    to -1, the pool normaliser scored every hit 1.0 and similarity went
    inert — recency and access count alone decided the order (the S289
    finding, reproduced on a 4-memory store). Normalising at THIS boundary
    makes the cosine mapping exact for any provider; on already-unit
    vectors it is a no-op, so the live index is unchanged."""
    n = math.sqrt(sum(x * x for x in vec))
    if n == 0.0:
        return vec
    return [x / n for x in vec]


def _deserialize_vector(blob: bytes) -> list[float]:
    import struct
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))


# ── Mode detection + backfill ──

def detect_mode(memory_dir: Path) -> str:
    """Return 'migration' if memory_dir has JSON entries, else 'clean'."""
    if not memory_dir.exists():
        return "clean"
    for _ in memory_dir.glob("*.json"):
        return "migration"
    return "clean"


def record_file(source_file: Optional[str],
                memory_dir: Optional[Path] = None) -> Optional[Path]:
    """Where a vec row's record is on disk (item 14 A). source_file is stored
    absolute, so a data dir that moved (new disk, restored copy) points every
    row nowhere: fall back to <memory_dir>/<its basename>. None = no
    source_file, or no record at either place."""
    if not source_file:
        return None
    if os.path.isfile(source_file):
        return Path(source_file)
    if memory_dir is not None:
        moved = memory_dir / Path(source_file).name
        if os.path.isfile(moved):
            return moved
    return None


def orphan_candidates(rows: Iterable[tuple[str, Optional[str]]],
                      names_on_disk: Iterable[str],
                      pathmod=os.path,
                      ) -> tuple[list[tuple[str, str]], list[str]]:
    """Item 14 B. rows = (memory_id, source_file) from the index; names_on_disk
    = the regular files in the tenant's memory folder. Returns (the rows whose
    source_file's file name is not in the folder, the ids with no
    source_file). Names only, never the filesystem, so a test can pin each
    platform's rule by passing ntpath or posixpath: on Windows, where the
    Mnemo host runs, the compare folds case and reads both separators; on
    Linux and macOS it is exact and splits on / only. That is the name rule
    record_file uses (Path(source_file).name), so a row this finds in the
    folder is a row recall finds there too."""
    present = {pathmod.normcase(n) for n in names_on_disk}
    missing: list[tuple[str, str]] = []
    unknown: list[str] = []
    for memory_id, source_file in rows:
        if not source_file:
            unknown.append(memory_id)
        elif pathmod.normcase(pathmod.basename(source_file)) not in present:
            missing.append((memory_id, source_file))
    return missing, unknown


def count_orphans(rows: Iterable[tuple[str, Optional[str]]],
                  memory_dir: Path) -> tuple[list[str], list[str]]:
    """(orphan ids, ids with no source_file). An orphan is a row recall drops:
    record_file finds nothing for it. The folder listing (regular files only:
    a directory or a broken link with a memory's name is not its record) is
    the fast first pass; each row it misses is checked with record_file
    itself, so a record kept outside the folder, or a case-insensitive disk
    the listing compare did not fold, still counts as there. With the folder
    missing, a row is an orphan unless its stored path still holds its
    record, which is what recall sees too."""
    names: list[str] = []
    if memory_dir.is_dir():
        with os.scandir(memory_dir) as it:
            names = [e.name for e in it if e.is_file()]
    missing, unknown = orphan_candidates(rows, names)
    return [mid for mid, sf in missing if record_file(sf, memory_dir) is None], unknown


ORPHAN_PRUNE_MAX_FRACTION = 0.25   # the stick's mass-delete guard number


class OrphanPruneRefused(Exception):
    """The prune did not run: nothing was archived and nothing deleted."""


def prune_orphans(store: VecStore, memory_dir: Path, orphan_ids: Iterable[str],
                  archive_dir: Path, agent: str, *, force: bool = False,
                  dry_run: bool = False) -> dict:
    """Item 14 C: remove the index rows whose record is gone, archive first.

    orphan_ids comes from count_orphans, which runs off the loop; this runs ON
    the loop with no await inside, so each id is re-checked here and a save
    that re-indexed one meanwhile keeps its row. Refuses (OrphanPruneRefused,
    nothing touched) when the memory folder is missing or holds no file (that
    is a reindex question, never a prune; force does not override it), and
    when the orphans are more than 25 % of the index unless force. Every row
    is appended to <archive_dir>/<agent>-<utc stamp>.jsonl and fsynced BEFORE
    any delete: its text is the last copy of that memory. Deletes go through
    VecStore.delete_many, the one delete path (delete calls it): all three
    tables, one transaction. dry_run runs
    the same checks and refusals, then archives and deletes nothing."""
    # A record is a *.json file, what every memory walk reads: a stray
    # desktop.ini or *.json.tmp must not disarm this guard.
    try:
        with os.scandir(memory_dir) as it:
            has_records = any(entry.name.lower().endswith(".json") and entry.is_file()
                              for entry in it)
    except OSError:
        has_records = False
    if not has_records:
        raise OrphanPruneRefused(
            f"memory folder {memory_dir.as_posix()} is missing or holds no record: every row would "
            f"read as an orphan. That is a reindex question, never a prune; force does "
            f"not override it.")
    current = dict(store.source_files())
    orphans = [m for m in dict.fromkeys(orphan_ids)
               if current.get(m) and record_file(current[m], memory_dir) is None]
    indexed = store.count()
    if orphans and not force and len(orphans) > ORPHAN_PRUNE_MAX_FRACTION * indexed:
        raise OrphanPruneRefused(
            f"{len(orphans)} of {indexed} index rows have no record: more than "
            f"{ORPHAN_PRUNE_MAX_FRACTION:.0%}. Check the memory folder first; "
            f"force=true removes them anyway (archived first).")
    stats = {"orphans_found": len(orphans), "orphans_removed": 0, "orphans_archive": None}
    if dry_run or not orphans:
        return stats
    archive_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    archive = archive_dir / f"{agent}-{stamp}.jsonl"
    with archive.open("x", encoding="utf-8") as f:
        for memory_id in orphans:
            f.write(json.dumps(store.source_row(memory_id), ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    store.delete_many(orphans)
    log.warning(f"Pruned {len(orphans)} vec rows with no record on disk; archived to "
                f"{archive.as_posix()}")
    stats.update(orphans_removed=len(orphans), orphans_archive=archive.as_posix())
    return stats


def superseded_by(path: "Path | str | None") -> Optional[str]:
    """The record's superseded_by value, or None. No path, or a record that
    cannot be read or parsed, reads as live (None). /writeback reads it to
    answer a re-send of a demoted id with what demoted it (item 16)."""
    if not path:
        return None
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8")).get("superseded_by")
    except Exception:
        return None
    return str(value) if value else None


def write_unless_superseded(path: Path, entry: dict) -> Optional[str]:
    """Item 17 (b): the fixed-id writers' check and write as ONE step, under
    the record's lock. Returns the record's superseded_by (nothing written)
    or None (written). Unreadable reads as live and is overwritten, as the
    item 16 check did. Blocking: call it from a worker."""
    with locked_record(path):
        prior = superseded_by(path)
        if prior:
            return prior
        atomic_write_text(Path(path), json.dumps(entry, indent=2, default=str))
        return None


def is_superseded(path: "Path | str | None") -> bool:
    """True when the record at `path` carries superseded_by. No path, or a
    record that cannot be read or parsed, reads as live. The one reader for
    recall, preflight, dedup, analyst, rulekeeper, backfill and writeback;
    backfill calls it after an embed await and before the upsert, with no
    await in between, so a demote that landed while the embed ran is not
    undone."""
    return superseded_by(path) is not None


def memory_text(entry: dict, memory_id: str) -> str:
    """The text writeback embeds for a memory record: summary + key_facts,
    stripped, capped at MAX_EMBED_INPUT_CHARS. Empty string = nothing to embed."""
    summary = entry.get("summary", "") or ""
    key_facts = entry.get("key_facts") or []
    text = summary + "\n" + "\n".join(key_facts) if key_facts else summary
    text = text.strip()
    if len(text) > MAX_EMBED_INPUT_CHARS:
        log.warning(
            f"Truncating oversize memory {memory_id} for embedding: "
            f"{len(text)} -> {MAX_EMBED_INPUT_CHARS} chars"
        )
        text = text[:MAX_EMBED_INPUT_CHARS]
    return text


def iter_memory_entries(
    memory_dir: Path,
    superseded: Optional[list[str]] = None,
) -> Iterable[tuple[str, str, Path, Optional[float], Optional[str]]]:
    """Yield (memory_id, canonical_text, source_path, created_at, category) per memory JSON.

    Canonical text matches what writeback embeds: summary + key_facts joined
    by newline. Texts longer than MAX_EMBED_INPUT_CHARS are truncated — the
    embedder's context window is finite and an oversize input would 400, trip
    the circuit breaker, and kill the rest of the run.

    Records carrying `superseded_by` (replaced by a newer save, or demoted)
    are NOT yielded: demotion's whole effect on recall is that the vector
    leaves the index, so re-embedding them would undo it. Pass a list as
    `superseded` to collect their ids.
    """
    for path in sorted(memory_dir.glob("*.json")):
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            log.warning(f"Skipping malformed memory file {path}: {e}")
            continue
        memory_id = entry.get("id") or path.stem
        if entry.get("superseded_by"):
            if superseded is not None:
                superseded.append(memory_id)
            continue
        text = memory_text(entry, memory_id)
        if not text:
            continue
        yield memory_id, text, path, entry.get("created_at"), entry.get("category")


async def embed_with_adaptive_truncation(
    embed: Callable[[str], Awaitable[list[float]]],
    text: str,
    *,
    min_chars: int = 500,
) -> tuple[list[float], str]:
    """Embed text. On a 400 (context-length) error, halve and retry.

    Returns (vector, text_actually_embedded). The returned text is what
    the caller should persist in vec_sources so the source row stays in
    sync with the vector that was actually computed.

    Why this exists: Ollama embedding endpoints reject inputs that exceed
    the model's context window with HTTP 400. The character-based cap in
    iter_memory_entries is a heuristic that breaks down on token-dense
    content (UUIDs, hash strings, file URIs). Adaptive halving handles
    the rest without tripping the embedder's circuit breaker.
    """
    current = text
    while True:
        try:
            return await embed(current), current
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 400 and len(current) > min_chars:
                new_len = max(min_chars, len(current) // 2)
                log.warning(
                    f"Embed 400 at {len(current)} chars; retrying at {new_len}"
                )
                current = current[:new_len]
                continue
            raise


async def backfill(
    store: VecStore,
    memory_dir: Path,
    embed: Callable[[str], Awaitable[list[float]]],
    *,
    skip_existing: bool = True,
    progress_every: int = 50,
    adaptive: bool = True,
    dry_run: bool = False,
) -> dict:
    """Walk memory_dir, embed live entries that aren't in the vec index, upsert.

    Superseded/demoted records are never embedded, and any of them still in
    the index (an earlier backfill or reindex put it back) is deleted from it.

    `adaptive=True` (default) retries on HTTP 400 with progressively shorter
    input — the safe path for production backfill. `adaptive=False` falls
    back to the raw embed call, used by tests with synthetic embedders.
    `dry_run=True` embeds and deletes nothing; it only counts.

    Returns a stats dict: {total, embedded, skipped, failed, elapsed_sec,
    truncated, unindexed, superseded_indexed, superseded_removed, dry_run}.
    `unindexed` = live records that were not in the index when the walk
    reached them; `superseded_indexed` = demoted records found in the index.
    """
    start = time.time()
    total = 0
    embedded = 0
    skipped = 0
    failed = 0
    truncated = 0
    unindexed = 0
    superseded: list[str] = []
    for memory_id, text, path, created_at, category in iter_memory_entries(memory_dir, superseded):
        total += 1
        indexed = store.has(memory_id)
        if not indexed:
            unindexed += 1
        if skip_existing and indexed:
            skipped += 1
            continue
        if dry_run:
            continue
        try:
            if adaptive:
                vec, stored_text = await embed_with_adaptive_truncation(embed, text)
                if len(stored_text) < len(text):
                    truncated += 1
            else:
                vec = await embed(text)
                stored_text = text
            if is_superseded(path):
                superseded.append(memory_id)
                continue
            store.upsert(
                memory_id,
                stored_text,
                vec,
                source_file=path.as_posix(),
                created_at=created_at,
                category=category,
            )
            embedded += 1
        except Exception as e:
            failed += 1
            log.error(f"Backfill failed for {memory_id} ({path}): {e}")
        if total % progress_every == 0:
            log.info(
                f"Backfill progress: {total} seen, {embedded} embedded, "
                f"{skipped} skipped, {failed} failed, {truncated} adaptively truncated"
            )
    revived = [m for m in superseded if store.has(m)]
    if not dry_run:
        for memory_id in revived:
            store.delete(memory_id)
    elapsed = time.time() - start
    log.info(
        f"Backfill {'dry run' if dry_run else 'done'}: {total} seen, {unindexed} unindexed, "
        f"{embedded} embedded, {skipped} skipped, {failed} failed, "
        f"{truncated} adaptively truncated, {len(revived)} superseded found in the index"
        f"{'' if dry_run else ' (removed)'}, {elapsed:.1f}s"
    )
    return {
        "total": total,
        "embedded": embedded,
        "skipped": skipped,
        "failed": failed,
        "truncated": truncated,
        "unindexed": unindexed,
        "superseded_indexed": len(revived),
        "superseded_removed": 0 if dry_run else len(revived),
        "dry_run": dry_run,
        "elapsed_sec": round(elapsed, 2),
    }


class PendingIndex:
    """Ids of memories saved raw because the embedder failed, one per line.

    Writeback adds an id when it cannot index a save; `drain_pending` embeds
    them once the embedder answers again (next good save, and at startup).
    The file is removed when the list is empty, so `path.exists()` is the
    cheap "anything owed?" check. Callers run on the event loop, the same
    rule as VecStore, so add and the drain's rewrite never interleave.
    """

    def __init__(self, path: Path):
        self.path = path

    def add(self, memory_id: str) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(memory_id + "\n")

    def ids(self) -> list[str]:
        try:
            lines = self.path.read_text(encoding="utf-8").split()
        except FileNotFoundError:
            return []
        return list(dict.fromkeys(lines))

    def discard(self, done: set[str], *, to_tail: Optional[str] = None) -> None:
        """Drop the `done` ids; move `to_tail` (an id that just failed) to the
        end, so one record that always fails cannot hold up the rest."""
        left = [m for m in self.ids() if m not in done]
        if to_tail in left:
            left.remove(to_tail)
            left.append(to_tail)
        if not left:
            self.path.unlink(missing_ok=True)
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("".join(m + "\n" for m in left), encoding="utf-8")
        tmp.replace(self.path)


async def drain_pending(
    store: VecStore,
    memory_dir: Path,
    pending: PendingIndex,
    embed: Callable[[str], Awaitable[list[float]]],
) -> dict:
    """Index every pending memory that is still live and still unindexed.

    Stops at the first embed failure (the embedder is still down; the rest
    wait for the next drain) and moves that id to the tail, so a record that
    always fails cannot hold up the others. Ids that are superseded, already indexed, gone
    from disk, or empty leave the list without an embed.
    Returns {embedded, dropped, failed, left}.
    """
    done: set[str] = set()
    embedded = dropped = failed = 0
    stuck: Optional[str] = None
    for memory_id in pending.ids():
        path = memory_dir / f"{memory_id}.json"
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            entry = None
        text = memory_text(entry, memory_id) if entry else ""
        if store.has(memory_id) or not text or entry.get("superseded_by"):
            done.add(memory_id)
            dropped += 1
            continue
        try:
            vec, stored_text = await embed_with_adaptive_truncation(embed, text)
            if is_superseded(path):
                done.add(memory_id)
                dropped += 1
                continue
            store.upsert(
                memory_id, stored_text, vec,
                source_file=path.as_posix(),
                created_at=entry.get("created_at"),
                category=entry.get("category"),
            )
        except Exception as e:
            failed += 1
            stuck = memory_id
            log.warning(f"Pending re-index stopped at {memory_id}: {e}")
            break
        done.add(memory_id)
        embedded += 1
    pending.discard(done, to_tail=stuck)
    return {"embedded": embedded, "dropped": dropped, "failed": failed,
            "left": len(pending.ids())}


def backfill_categories(store: VecStore, memory_dir: Path) -> dict:
    """Populate vec_sources.category from disk truth for already-indexed rows.

    The #468 one-time deploy step: existing v1 stores have a NULL category
    column after the ALTER. This reads each indexed memory's category from its
    JSON and writes it to the column — NO embedding, just metadata, so it's fast
    and safe to run while the server is up (each UPDATE is a single row). Rows
    not on disk keep their existing value; the category-filtered search still
    disk-truths every survivor, so a missed row is at worst a slower fall-through,
    never a wrong result.

    Returns {indexed, updated, missing_json}.
    """
    start = time.time()
    updated = 0
    indexed = 0
    for path in sorted(memory_dir.glob("*.json")):
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            log.warning(f"backfill_categories: skipping unreadable {path}: {e}")
            continue
        memory_id = entry.get("id") or path.stem
        if not store.has(memory_id):
            continue
        indexed += 1
        store.update_category(memory_id, entry.get("category"))
        updated += 1
    # vec rows with no JSON on disk (orphans) keep whatever category they had.
    # store.has() gates `indexed` 1:1 with a vec row (memory_id is the PK), so
    # this difference is exact, not an estimate.
    missing = max(0, store.count() - indexed)
    elapsed = time.time() - start
    log.info(
        f"Category backfill done: {indexed} indexed rows updated from disk, "
        f"{missing} indexed rows without a JSON on disk, {elapsed:.1f}s"
    )
    return {"indexed": indexed, "updated": updated, "missing_json": missing}
