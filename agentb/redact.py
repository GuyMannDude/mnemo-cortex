"""
Mnemo Cortex — secret redaction at ingest (v4.1)
================================================
A memory system that remembers everything will also remember the API key you
accidentally printed. Two real key leaks in one week arrived through the
auto-capture pipeline (terminal output → JSONL sync → /writeback). This module
is the single choke point: every byte that enters the store via /writeback or
/ingest passes through redact_text() first.

Design rules learned the hard way:
  - Patterns must match REAL key shapes, not idealized ones. The Session-73
    rotation leak happened because a grep mask used `sk-or-[A-Za-z0-9]{20}`
    which does not match `sk-or-v1-…` (hyphen in the body). Every pattern here
    is tested against the actual shape of the credential it claims to catch.
  - Fail toward redaction: a redacted non-secret costs a few characters of
    context; an unredacted secret costs a key rotation across 9 config files.
  - Redaction is loud, never silent: callers receive a count and the server
    logs a warning naming the kinds found (never the values).

Replacement token: [REDACTED:<kind>] — greppable, and tells a future reader
what category of secret was removed without leaking entropy.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from functools import partial

# GIL hand-off (#7620). A big transcript upload is redacted in a worker
# thread: tens of thousands of redact_text calls in a row. Without a
# deliberate hand-off, every GIL request from the event loop waits out a
# full switch interval (5 ms) for the worker to let go, about 19 of them per
# /health call. So each redact_text call first releases the GIL on purpose
# (short strings inside embedded JSON do not: see _EMBEDDED_YIELD_EVERY).
# Measured on IGOR: yielding by elapsed time (every 0.2 to 1 ms) barely
# helped, because the waiting thread often wakes too late to catch one
# release; a release per call gives it enough chances. sleep(0), never a
# non-zero sleep: on Windows that can round up to a 15.6 ms timer tick.
# Never on a thread that runs an event loop (/ingest, /preflight and
# /trajectory/save redact on the loop): there a hand-off would make the
# loop wait for the worker, the wrong way round. No change to what is
# redacted.
# OFF on Windows (#7637). On the live Windows host (Python 3.12.10, switch
# interval 5 ms), during a ~3 MB upload, /health got SLOWER with the
# hand-off: mean 0.273 s, max 0.547 s without it; 0.607 s, 0.451 s, then a
# run of 4.916 / 0.592 / 0.543 s with it; 0.249 s, max 0.296 s after the
# rollback. Why Windows loses is not known. So on Windows (sys.platform
# "win32", read at call time) there is no hand-off and the host stays at
# the #7605 level; Linux and macOS keep it.
def _yield_gil() -> None:
    time.sleep(0)    # releases the GIL so a waiting thread can take it


def _maybe_yield() -> None:
    if sys.platform != "win32" and asyncio._get_running_loop() is None:
        _yield_gil()


# Field names that hold a credential, matched against the WHOLE name
# (case-insensitive). Used for dict keys in redact_obj and for the JSON
# `"name": "value"` shape in redact_text (v4.25.3, inspection #1): the
# name-then-[=:] patterns below never see a JSON key next to its value --
# redact_obj walks them as separate strings, and in raw JSON the closing
# quote sits between the name and the colon. A bare `*_key` is too common in
# ordinary code (sort_key, primary_key, public_key) to redact case-blind, so
# the catch-all is UPPERCASE only -- the env-var convention, as in
# env-credential below.
_CREDENTIAL_NAME = (
    r"(?:(?i:[a-z0-9_.-]*(?:password|passwd|passphrase|secret|token|credentials?|"
    r"authorization|cookie|(?:api|access|secret|private|client|signing|encryption|master)"
    r"[_-]?key))|[A-Z0-9_.-]*_KEY)"
)
_CREDENTIAL_KEY_RE = re.compile(_CREDENTIAL_NAME)
# The same names at the start of a name-character run (v4.26.1): the
# lookbehind keeps a scan from restarting inside the run of name characters.
# Values stay linear too: each pattern below stops its value at a character
# that also ends the next restart's reach (review of the 4.26.1 draft: a
# value class that allowed `=` rescanned `password=password=…` to the end
# from every name, 12 s at 100k chars).
# CC ruling I1 (#3837): no bare UPPERCASE *_KEY here -- SORT_KEY=created_at
# is config, not a secret. A *_KEY gets the 6 floor only after a credential
# word (any case); a bare *_KEY keeps 16 (env-credential).
_ASSIGN_WORD = (
    r"(?i:[a-z0-9_.-]*(?:password|passwd|passphrase|secret|token|credentials?|"
    r"authorization|cookie|(?:api|access|secret|private|client|signing|encryption|"
    r"master|auth|session|service)[_-]?key))"
)
_ASSIGN_NAME = r"(?<![A-Za-z0-9_.-])" + _ASSIGN_WORD
# A command-line flag that names a credential: a name that starts with a dash
# and ENDS in one of the words above (--password, --api-key, -token; not
# --token-file or --max-tokens). Used for an argv list (redact_obj); in text
# the flag pattern in _CONTEXT_PATTERNS reads the same names.
_FLAG_RE = re.compile(r"--?" + _ASSIGN_WORD)

# Each entry: (kind, compiled pattern). Order matters only for overlapping
# matches (first pattern wins via the combined scan below); more specific
# prefixes go before generic ones.
SECRET_PATTERNS: list[tuple[str, re.Pattern]] = [
    # ── Vendor-prefixed API keys (high confidence — distinctive prefixes) ──
    # OpenRouter: sk-or-v1-<64 hex>, but tolerate future variants: sk-or- then
    # any run of key-ish chars INCLUDING hyphens (the Session-73 lesson).
    ("openrouter", re.compile(r"\bsk-or-[A-Za-z0-9-]{20,}")),
    # Anthropic: sk-ant-api03-… / sk-ant-… (body may contain - and _)
    ("anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    # OpenAI project/service keys, then classic sk- keys. The generic sk- form
    # requires 30+ chars to avoid eating prose like "sk-learn".
    ("openai", re.compile(r"\bsk-(?:proj|svcacct|None)-[A-Za-z0-9_-]{20,}")),
    ("openai", re.compile(r"\bsk-[A-Za-z0-9]{30,}")),
    # GitHub tokens: classic + fine-grained.
    ("github", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    ("github", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}")),
    # AWS access key id (distinctive 4-letter prefixes, 16 uppercase body).
    ("aws", re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}\b")),
    # Google API key.
    ("google", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    # Leading HALF of a key standing alone (v4.26.3): `ls: cannot access
    # 'AIzaSyB…nxcN'` prints each half of a space-split file name on its own
    # line, and 14 characters are not a key by the strict shape. Every
    # Google key starts `AIzaSy`, every current Anthropic key `sk-ant-api`
    # + digits + `-`: those prefixes plus a SHORT tail are a fragment of a
    # real key, not prose ("AIzaSy" alone, 6 chars, survives). The trailing
    # half has no prefix and no shape; that stays a hand fix at the source.
    ("google", re.compile(r"\bAIzaSy[0-9A-Za-z_-]{6,29}(?![0-9A-Za-z_-])")),
    ("anthropic", re.compile(r"\bsk-ant-api\d+-[0-9A-Za-z_-]{4,19}(?![0-9A-Za-z_-])")),
    # Slack tokens (bot/user/app/refresh) + webhook URLs.
    ("slack", re.compile(r"\bxox[abeprs]-[A-Za-z0-9-]{10,}")),
    ("slack-webhook", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]+")),
    # Discord bot tokens (base64-ish triplet) + webhook URLs.
    ("discord-webhook", re.compile(r"https://(?:\w+\.)?discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]{30,}")),
    # Stripe live/restricted keys (test keys too — they still authenticate).
    ("stripe", re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{20,}")),
    # Tailscale auth keys.
    ("tailscale", re.compile(r"\btskey-[A-Za-z0-9-]{15,}")),
    # Hugging Face.
    ("huggingface", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    # npm automation tokens.
    ("npm", re.compile(r"\bnpm_[A-Za-z0-9]{30,}")),
    # Shopify tokens (admin/custom-app/storefront).
    ("shopify", re.compile(r"\bshp(?:at|ca|pa|ss)_[a-fA-F0-9]{20,}")),
    # ── Structural secrets ──
    # PEM private key blocks (multiline, the whole block goes). v4.25.3
    # (inspection #2): a key with no END line (`head` of a key file, a
    # clipped tool_result) still goes -- the BEGIN line plus the body runs
    # after it: base64 runs that are long (16+), carry a digit/+/=, or have
    # a capital past the first letter (a short final line), and
    # `Proc-Type:`-style header lines, across whitespace or JSON-escaped
    # newlines. Prose after the key (plain words) and the closing quote of a
    # JSON string that carried it survive.
    ("private-key", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
        r"(?:.*?-----END [A-Z ]*PRIVATE KEY-----"
        r"|(?:(?:\s|\\[nr])*(?:[A-Za-z0-9+/=]{16,}|[A-Za-z]*[0-9+/=][A-Za-z0-9+/=]*"
        r"|[A-Za-z][a-z]*[A-Z][A-Za-z]*|[A-Z][A-Za-z-]+:[^\n\\\"]*))*)",
        re.DOTALL)),
    # JWTs: three dot-separated base64url segments, first decodes to {"alg"….
    # eyJ is base64url for '{"' — distinctive enough combined with structure.
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    # ── Generic assignment forms (lower confidence — require a long opaque
    #    value right after a credential-ish name to keep false positives low).
    #    The name may be prefixed (MNEMO_AUTH_TOKEN, SHOPIFY_API_KEY, …). ──
    #    The name prefix is BOUNDED ({0,64}): unbounded `*` ate a whole hostile
    #    run of key characters and backtracked from every \b -- O(n^2), 93 s on
    #    an 80k-char "-hf_" repeat (snag-redactor-strict-patterns-quadratic).
    ("generic-assignment", re.compile(
        r"""(?ix)\b
        [a-z0-9_-]{0,64}
        (api[_-]?key|api[_-]?secret|auth[_-]?token|access[_-]?token|
         secret[_-]?key|client[_-]?secret|webhook[_-]?secret|password|passwd)
        \s*[=:]\s*["']?
        (?P<val>[A-Za-z0-9_\-./+]{16,})["']?
        """)),
    # Bare credential names the alternation above misses (DISCORD_TOKEN=…,
    # SECRET: …, PRIVATE_KEY=…, MY_PASSPHRASE=…). Case-SENSITIVE uppercase on
    # purpose: lowercase `token = self.access_token` is ordinary code —
    # captured sessions are full of it — and redacting the right-hand side
    # would corrupt legitimate code memories (review catch). Uppercase names
    # are the env-var convention where real secrets actually live.
    ("env-credential", re.compile(
        r"""(?x)\b
        [A-Z0-9_]{0,64}
        (TOKEN|SECRET|PRIVATE[_-]?KEY|PASSPHRASE|_KEY)
        \s*[=:]\s*["']?
        (?P<val>[A-Za-z0-9_\-./+]{16,})["']?
        """)),
    # Cookie / Set-Cookie headers (v4.26.1): the whole header value goes --
    # every Cookie pair is a credential, and a Set-Cookie's attributes carry
    # nothing worth the parsing. Needs name=value after the colon, so prose
    # about cookies survives. A quoted cookie value (RFC 6265) goes whole: a
    # quote right after `=` opens one. The cookie name has no `:`, so
    # `cookie:cookie:…` cannot rescan.
    ("cookie", re.compile(
        r"(?i)(?<![\w-])(?:set-)?cookie\s*:[ \t]*"
        r"(?P<val>[^\s=;,:\"'\\]+=(?:[^\r\n\"'\\]|(?<==)\"[^\"\r\n\\]*\")*)")),
    # Short secrets under a credential NAME (v4.26.1, snag-redactor-short-kv):
    # generic-assignment and env-credential need 16+ chars; a credential-
    # named key gets a floor of 6. Generic names keep 16. Two shapes only:
    #  - quoted literal, any spacing: password = "abc123" (escaped quotes too,
    #    as in raw JSONL text);
    #  - unquoted, no spaces, ending at whitespace / & ; / a quote / a
    #    backslash / , / ) / end: env files, CLI flags, query strings, and
    #    (CC ruling D4, #3837: fail closed) kwargs and call arguments. A
    #    comma between value characters stays inside the value
    #    (PASSWORD=abc,123 goes whole) unless the next chunk starts a new
    #    name= (token=abc123,page=2), a call, an index or a comparison --
    #    then the comma ends it. The 6 floor counts non-comma chars ahead
    #    and may count into a following name=, which errs toward redacting.
    #    Code that survives: a call RHS ends at (, an index at [, and
    #    `x = y` has spaces. `token=self.access_token` is redacted (ruling
    #    I2). `=` is not a value character (linear time), except as base64
    #    padding at the end.
    ("credential-assignment", re.compile(
        rf"{_ASSIGN_NAME}\s*=\s*\\?(?P<q>[\"'])"
        r"(?P<val>(?:(?!(?P=q))[^\\\n]){6,})\\?(?P=q)")),
    ("credential-assignment", re.compile(
        rf"{_ASSIGN_NAME}=(?![=\"'])"
        r"(?P<val>(?=_V(?:,*+_V){5})_V++(?:,++_V++(?![(\[{=]))*+=*+)(?=[\s&;,)\"'\\<>]|$)"
        .replace("_V", r"[^\s&;,=\"'\\()\[\]{}<>]"))),
    # JSON credential field: "password": "…", "api_key": "…" (v4.25.3,
    # inspection #1). Any non-empty value -- the field name is the evidence.
    ("credential-field", re.compile(
        rf'"{_CREDENTIAL_NAME}"\s*:\s*"(?P<val>(?:[^"\\]|\\.)+)"')),
    # Credentials embedded in connection URLs (postgres://user:pass@host,
    # amqp/redis/mongodb/… — any scheme). Only the password is redacted.
    ("url-credential", re.compile(
        r"(?i)\b[a-z][a-z0-9+.-]{1,30}://[^\s/:@]{1,64}:(?P<val>[^\s/@]{4,})@")),
    # Authorization headers pasted from curl/log output.
    ("bearer-token", re.compile(
        r"(?i)\bBearer\s+(?P<val>[A-Za-z0-9_\-./+=]{20,})")),
]

REPLACEMENT_FMT = "[REDACTED:{kind}]"

# ── Split keys (v4.26.2, snag-redactor-misses-whitespace-split-keys) ──
# A vendor key broken by whitespace -- a file NAME with a space in it echoed
# by `ls`, a wrapped terminal line, a JSON-escaped newline in raw JSONL --
# fails every vendor pattern above: each fragment is too short on its own
# (the 09-24 leak: 14 + 25 characters of a Google key, missed by the v5
# re-scrub). The loose scan takes a vendor prefix, then key-character runs
# separated by whitespace or a literal \n \r \t, up to four gaps. It runs
# BEFORE the strict loop (review of the first draft: strict-first redacts
# the long first half of a wrapped key and the tail leaks). The callback
# joins leading fragments while the strict vendor pattern accepts the join
# and the next fragment is not a plain lowercase word, and redacts the
# longest such span: prose after the key survives ("sk-ant- keys are
# rotated" is prose; a key's fragments carry digits and capitals), a wrapped
# tail is taken, a join that never passes is left alone and the scan
# restarts one character in (a prefix in prose must not hide a key behind
# it). Bounded runs keep a hostile run of prefixes linear-ish. A lone
# fragment with no prefix is not findable by shape.
_VENDOR_KINDS = frozenset({"openrouter", "anthropic", "openai", "github", "aws",
                           "google", "slack", "stripe", "tailscale",
                           "huggingface", "npm", "shopify"})
_VENDOR_STRICT = [(k, p) for k, p in SECRET_PATTERNS if k in _VENDOR_KINDS]
_KEY_GAP = r"(?:\s|\\[nrt])+"
_KEY_GAP_RE = re.compile(_KEY_GAP)
_PROSE_FRAG_RE = re.compile(r"[a-z]+(?:[-_][a-z]+)*")
_SPLIT_KEY_RE = re.compile(
    r"\b(?:AIza|sk-(?:or|ant|proj|svcacct|None)-|gh[pousr]_|github_pat_"
    r"|(?:AKIA|ASIA|ABIA|ACCA)|xox[abeprs]-|[rs]k_(?:live|test)_|tskey-"
    r"|hf_|npm_|shp(?:at|ca|pa|ss)_)"
    r"[A-Za-z0-9_-]{0,256}(?:" + _KEY_GAP + r"[A-Za-z0-9_-]{1,256}){1,4}")


def _join_runs(raw: str):
    """The longest join of the leading runs of a loose match that is a key by
    the strict patterns: (kind, [(start, end), ...] of its runs), or None."""
    gaps = list(_KEY_GAP_RE.finditer(raw))
    starts = [0] + [g.end() for g in gaps]
    ends = [g.start() for g in gaps] + [len(raw)]
    runs = list(zip(starts, ends))
    best = None
    joined = ""
    for k, (a, b) in enumerate(runs, 1):
        if k > 1 and _PROSE_FRAG_RE.fullmatch(raw[a:b]):
            break
        joined += raw[a:b]
        for kind, pat in _VENDOR_STRICT:
            if pat.fullmatch(joined):
                best = (kind, runs[:k])
                break
    return best


def _redact_split_keys(text: str, found: dict[str, int], places: list) -> str:
    edits: list[tuple[int, int, int]] = []

    def _sub(m: re.Match, base: int = 0) -> str:    # base: where m.string starts in text
        raw = m.group(0)
        at = base + m.start()
        best = _join_runs(raw)
        if best is None:
            return raw[:1] + _SPLIT_KEY_RE.sub(partial(_sub, base=at + 1), raw[1:])
        kind, runs = best
        end = runs[-1][1]
        found[kind] = found.get(kind, 0) + 1
        marker = REPLACEMENT_FMT.format(kind=kind)
        edits.append((at, at + end, len(marker)))
        return marker + raw[end:]

    out = _SPLIT_KEY_RE.sub(_sub, text)
    _carry(places, edits)
    return out


# ── The rest of a wrapped key, by PLACE ──
# The split-key scan resumes after its whole loose match, so a wrapped key
# that starts inside that match may never be offered: a strict pattern may
# then take its first half and leave the second. So redact_text notes the
# places of every such key's runs in the text it is given, carries the places
# through each replacement, and hides what still stands there once the
# patterns have settled. By place, never by the run's text: the same word
# elsewhere is not the key.
def _find_places(text: str) -> list:
    """[(start, end, kind), ...], in order and apart: the runs of every
    wrapped key the split-key rule joins, offered from EVERY prefix."""
    spans = []
    m = _SPLIT_KEY_RE.search(text)
    while m is not None:
        best = _join_runs(m.group(0))
        if best is not None and len(best[1]) > 1:
            spans += [(m.start() + a, m.start() + b, best[0]) for a, b in best[1]]
        m = _SPLIT_KEY_RE.search(text, m.start() + 1)
    return _merge_places(spans)


def _merge_places(spans: list) -> list:
    places: list = []
    for a, b, kind in sorted(spans):
        if places and a < places[-1][1]:
            places[-1] = (places[-1][0], max(b, places[-1][1]), places[-1][2])
        else:
            places.append((a, b, kind))
    return places


def _carry(places: list, edits: list) -> None:
    """Move places (in place) to where they stand after edits: (start, end,
    new length), in order and apart. What an edit covered is gone from them."""
    if not places or not edits:
        return
    moved = []
    i = shift = 0
    for a, b, kind in places:
        while i < len(edits) and edits[i][1] <= a:
            shift += edits[i][2] - (edits[i][1] - edits[i][0])
            i += 1
        j, sh = i, shift
        while j < len(edits) and edits[j][0] < b:
            s, e, new = edits[j]
            if s > a:
                moved.append((a + sh, s + sh, kind))
            a = max(a, e)
            sh += new - (e - s)
            j += 1
        if a < b:
            moved.append((a + sh, b + sh, kind))
    places[:] = moved


def _hide_places(text: str, places: list, found: dict[str, int]) -> str:
    out = []
    pos = 0
    for a, b, kind in places:
        out += [text[pos:a], REPLACEMENT_FMT.format(kind=kind)]
        found[kind] = found.get(kind, 0) + 1
        pos = b
    out.append(text[pos:])
    return "".join(out)


# Values that look secret-shaped to the generic-assignment pattern but are
# clearly not credentials (paths, placeholders, env-var references).
_GENERIC_VALUE_ALLOWLIST = re.compile(
    r"""(?ix)^(
        \$\{?[A-Z_]+\}? |          # ${ENV_VAR} / $ENV_VAR
        <[^>]+> |                  # <placeholder>
        x{8,} | \*{4,} |           # xxxxxxxx / ****
        (?:/[\w.-]+){2,} |         # /file/system/path
        \[REDACTED:[\w-]+\]        # already redacted
    )$""")


# A value left with no name: a step above can take the NAME of the next
# NAME=value for a key fragment or a password, and the value is then left
# behind, right after the marker and its sign. NOT in SECRET_PATTERNS: it may
# only run on text those patterns have finished with (see _settle). Its
# own marker does not trigger it.
_ORPHAN_PATTERNS = [("orphan-value", re.compile(
    r"\[REDACTED:(?!orphan-value\])[\w-]{1,40}\][ \t]*[=:][ \t]*"
    r"(?:\\?(?P<q>[\"']))?(?!\[REDACTED:)"
    r"(?P<val>(?(q)(?:(?!(?P=q))[^\r\n\\])+|[^\s\"'\\]+))"))]

# A value known only by the words before it. NOT in SECRET_PATTERNS: these run
# on text that everything above has finished with (see _redact_base), so
# they can only hide more. Run earlier, they would cut into a value that
# another pattern hides whole, and leave the rest of it shown.
_CONTEXT_PATTERNS = [
    # A flag, blanks, then its value (--password X, as a command line prints
    # it): one word of 6 or more characters. The word is spared when it is
    # another flag, a command substitution ($( or a backtick), something the
    # allowlist above spares, or a plain lowercase word under 16 characters
    # (prose: "the --password flag").
    # A QUOTED value: an opening quote (", ' or \") runs to the same closing
    # quote on the same line, and may hold spaces and the other kind of quote,
    # never a backslash or a newline. The lookahead finds that closing quote
    # first (group qm). With none, the word right after the opening quote is
    # read alone. Quoted text that the allowlist spares stays whole.
    # Known limits: a short flag (-p X, -pX, -u user:X) cannot be told from a
    # port or a path by shape, and a short lowercase password reads as prose.
    ("credential-assignment", re.compile(
        rf"(?=-){_ASSIGN_NAME}[ \t]++"
        r"(?:(?P<fq>\\(?=\")|)(?P<qc>[\"'])"
        r"(?:(?=(?!-|\$\(|`|[a-z]{1,15}(?P=fq)(?P=qc))_Q{6,}+(?P=fq)(?P=qc))(?P<qm>))?)?"
        r"(?(qm)|(?!-|\$\(|[a-z]{1,15}(?![^\s\"'\\`])))"
        r"(?P<val>(?(qm)_Q++|[^\s\"'\\`]{6,}+))"
        .replace("_Q", r"(?:(?!(?P=qc))[^\\\n])"))),
    # An Authorization header that is not Bearer (Basic, Token, Digest, or no
    # scheme at all). The scheme word stays; the value after it goes at 8 or
    # more characters, a value with no scheme word at 16 or more. A plain
    # lowercase word under 16 characters is prose ("Authorization: required
    # for all endpoints"). A scheme word is at most 15 characters (letters,
    # digits, _ and -, as in SCRAM-SHA-256): a first word of 16 or more is the
    # value itself, and the text after it stays. Known limit: a raw value of 15
    # or fewer characters followed by more text reads as a scheme word.
    ("credential-assignment", re.compile(
        r"(?<![\w-])(?i:authorization)[ \t]*:[ \t]*+"
        r"(?:(?P<sch>(?!(?i:bearer)(?![\w-]))[A-Za-z][\w-]{0,14}+[ \t]++))?"
        r"(?![a-z]{1,15}(?![^\s\"'\\]))"
        r"(?P<val>(?(sch)[^\s\"'\\]{8,}+|[^\s\"'\\]{16,}+))")),
]
# Fields and quoted literals whose quotes are escaped. NOT in SECRET_PATTERNS:
# they run last, on the finished text of _redact_plain (see redact_text). Run
# earlier, a value could take the words that give the next one away (a flag at
# the end of a field value), and that next value would then show.
_ESCAPED_PATTERNS = [
    # The quoted literal two or more escape levels down (REDACTION_VERSION
    # 12): password = \\\"abc123\\\" (one level is the \\? above).
    ("credential-assignment", re.compile(
        rf"{_ASSIGN_NAME}\s*=\s*(?P<bs>\\{{2,}})\""
        r'(?P<val>[^"\\\n]{6,})(?P=bs)"')),
    # The same field with its quotes escaped (REDACTION_VERSION 12): JSON
    # printed inside a JSON string carries \"password\": \"...\" (one
    # backslash), one level deeper \\\"...\\\" (three). The name and value
    # quotes need the same run (bs, 2**L - 1 at level L). Before a quote,
    # whole groups of 2*bs+2 backslashes are escaped backslashes in the
    # value; what is left decides: bs closes the value, 2*bs+1 is a quote
    # inside it (so a value may end in a backslash). Runs are taken whole
    # (possessive), and the lookbehind keeps a scan from restarting inside
    # one, so a long backslash run stays linear.
    ("credential-field", re.compile(
        rf'(?<!\\)(?P<bs>\\+)"{_CREDENTIAL_NAME}(?P=bs)"\s*:\s*(?P=bs)"'
        r'(?P<val>(?:[^"\\\n]|\\++(?!")|(?:(?P=bs)\\(?P=bs)\\)*+(?P=bs)\\(?P=bs)")+'
        r'(?:(?P=bs)\\(?P=bs)\\)*+)(?P=bs)"')),
]
_MAX_RUNS = 8

# What a text must hold before any step of redact_text can change it. Every
# pattern above, the split-key scan and the key tail step need one of these:
# a credential word (KEY covers the PEM lines and tskey-, pass covers
# password, passwd and passphrase), :// (URLs, webhooks), a marker, or the
# prefix of a vendor key. The words are case-insensitive as in the patterns,
# by the same engine (it reads the long s as s, for one). The lookahead only
# saves time: it holds the first character of every alternative.
# A NEW PATTERN THAT NEEDS NONE OF THESE MUST ADD ITS OWN HERE, or it is
# never tried.
_TRIGGER_RE = re.compile(
    r"(?=(?i:[pstcakb:\[rgxhne]))(?:"
    r"(?i:pass|secret|token|credential|authorization|cookie|key|bearer)"
    r"|://|\[REDACTED:"
    r"|sk-|[rs]k_|gh[pousr]_|github_pat_|A(?:KIA|SIA|BIA|CCA|Iza)"
    r"|xox|hf_|npm_|shp|eyJ)")


def _apply_patterns(text: str, found: dict[str, int], patterns, places: list) -> str:
    for kind, pattern in patterns:
        if pattern.search(text) is None:    # nothing to replace, count or carry
            continue
        edits: list[tuple[int, int, int]] = []
        size = len(REPLACEMENT_FMT.format(kind=kind))
        if "val" in pattern.groupindex:
            # Value-capturing patterns: redact only the value, and skip values
            # that are clearly placeholders/paths (see allowlist).
            def _sub(m: re.Match, _kind=kind) -> str:
                val = m.group("val")
                if _GENERIC_VALUE_ALLOWLIST.match(val):
                    return m.group(0)
                found[_kind] = found.get(_kind, 0) + 1
                # Splice by span: str.replace would hit the first copy of the
                # value, which can sit inside the NAME ("password": "pass").
                edits.append((m.start("val"), m.end("val"), size))
                s, e = m.start("val") - m.start(), m.end("val") - m.start()
                return m.group(0)[:s] + REPLACEMENT_FMT.format(kind=_kind) + m.group(0)[e:]
            text = pattern.sub(_sub, text)
        else:
            if places:
                edits = [(*m.span(), size) for m in pattern.finditer(text)]
            text, n = pattern.subn(REPLACEMENT_FMT.format(kind=kind), text)
            if n:
                found[kind] = found.get(kind, 0) + n
        _carry(places, edits)
    return text


# ── Key tails: the END line of a private key with no BEGIN line before it ──
# (a key whose head was clipped away, or a key split across two strings).
# Run last, on text that everything above has finished with (_redact_base), so
# it can only hide more; redact_obj reads its neighbours before this step too.
# From each END line the walk goes BACK over runs of base64 characters and over
# markers that stand among them, with gaps between:
# whitespace, JSON-escaped newlines and tabs (\n, \r, \t, escaped once or
# more), nothing, or one of > | - : and the arrow U+2192 when it starts its
# line or follows a line number of up to 7 digits that does (grep -n, grep -C,
# file viewers); the number itself is a short run. A run is key body when it
# is 16 or more characters, or touches a marker, or when a gap, the start of
# the text or the previous END line sits right before it and it holds a digit,
# +, / or =, or a capital after its first letter (a short final line). The run
# right before the END line needs none of that when a run of 16 or more stands
# above it.
# The walk stops at anything else, at the previous END line, or after
# _KEY_TAIL_MAX characters (a run that reaches that limit stays whole). Only
# the look-aheads read a character again, so the time is linear. The text is
# read reversed, one match per step: there an escaped newline is n and then
# backslashes, and what starts a line stands before a newline. Body, markers
# and END line become one marker. With no body run but only markers, or
# nothing, before it, an END line stays as it is.
# Known limits: body lines with no END line after them stay (any base64 looks
# like that), and so do lines that carry anything else beside the body: a # or
# *, quotes, a second >, a file name before the line number, colour codes, a
# slash written as \/ (some JSON writers).
_KEY_END_RE = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")
_TAIL_GAP_REV_RE = re.compile(
    r"(?:\s|[nrt]\\+"
    r"|[-:>|\u2192](?=[0-9]{0,7}(?:[ \t]|t\\+)*(?:[\r\n]|[nr]\\|\Z)))*")
_TAIL_RUN_REV_RE = re.compile(r"(?:(?![nrt]\\)[A-Za-z0-9+/=])+")
_TAIL_LONG_REV_RE = re.compile(r"(?:(?![nrt]\\)[A-Za-z0-9+/=]){16}")
_TAIL_MARK_REV_RE = re.compile(r"\][\w-]{1,40}:DETCADER\[")
_TAIL_SHORT_RE = re.compile(r"[0-9+/=]|.[A-Z]")
_KEY_TAIL_MAX = 32768


def _redact_key_tails(text: str, found: dict[str, int]) -> str:
    out: list[str] = []
    kept = 0       # text[:kept] is already in out
    walked = 0     # nothing before this is walked again
    for end in _KEY_END_RE.finditer(text):
        lo = max(walked, end.start() - _KEY_TAIL_MAX)
        clipped = lo > walked          # the first run may be cut
        walked = end.end()
        rev = text[lo:end.start()][::-1]
        n = len(rev)
        pos = _TAIL_GAP_REV_RE.match(rev).end()
        start = None
        body = False
        while pos < n:
            if mark := _TAIL_MARK_REV_RE.match(rev, pos):
                e = mark.end()
            elif run := _TAIL_RUN_REV_RE.match(rev, pos):
                e = run.end()
                if e == n and clipped:
                    break              # cut by the limit: stays whole
                touches = pos and rev[pos - 1] == "[" or _TAIL_MARK_REV_RE.match(rev, e)
                up = _TAIL_GAP_REV_RE.match(rev, e).end()
                gapped = e == n or up > e
                if not (e - pos >= 16 or touches
                        or gapped and _TAIL_SHORT_RE.search(rev[pos:e][::-1])
                        or start is None and _TAIL_LONG_REV_RE.match(rev, up)):
                    break
                body = True
            else:
                break
            start = lo + n - e
            pos = _TAIL_GAP_REV_RE.match(rev, e).end()
        if not body:
            continue
        out.append(text[kept:start])
        out.append(REPLACEMENT_FMT.format(kind="private-key"))
        kept = end.end()
        found["private-key"] = found.get("private-key", 0) + 1
    if not out:
        return text
    out.append(text[kept:])
    return "".join(out)


def _redact_base(text: str, hand_over: bool = True) -> tuple[str, dict[str, int]]:
    """Everything but the key tail step. Returns (clean_text, {kind: count}).
    hand_over: whether each run hands the GIL over (no effect on the result).

    _settle runs the patterns until nothing changes. Then what still stands of
    a wrapped key noted in the input (carried by place), or found in the
    settled text, is hidden. When none is left, _CONTEXT_PATTERNS run once.
    Each time either of the two changed something, all of it runs again: at
    most _MAX_RUNS times, then the cap of _settle.

    A second call on a result returns that result and an empty dict: the
    patterns change nothing in it and no wrapped key is found in it. So does
    the cap marker alone as input.
    """
    if not text:
        return text, {}
    found: dict[str, int] = {}
    if hand_over:
        _maybe_yield()
    places = _find_places(text)
    for _ in range(_MAX_RUNS + 1):
        text = _settle(text, found, places)
        if "unsettled" in found:
            return text, found
        places = _merge_places(places + _find_places(text))
        settled = text
        if places:
            text = _hide_places(text, places, found)
            places = []
        else:
            text = _apply_patterns(text, found, _CONTEXT_PATTERNS, places)
            if text == settled:
                return text, found
    found["unsettled"] = 1
    return REPLACEMENT_FMT.format(kind="unsettled"), found


def _redact_plain(text: str, hand_over: bool = True) -> tuple[str, dict[str, int]]:
    """Everything but _ESCAPED_PATTERNS. Returns (clean_text, {kind: count}).

    _redact_base to its end, then the key tail step on its result. A new
    marker can open the way for a pattern, so after each change _redact_base
    runs again: at most _MAX_RUNS changes, then the whole text becomes
    [REDACTED:unsettled]. A second call on a result returns that result and
    an empty dict.
    """
    text, found = _redact_base(text, hand_over)
    for _ in range(_MAX_RUNS + 1):
        tailed = _redact_key_tails(text, found)
        if tailed == text:
            return text, found
        text, more = _redact_base(tailed, hand_over)
        for kind, n in more.items():
            found[kind] = found.get(kind, 0) + n
    found["unsettled"] = 1
    return REPLACEMENT_FMT.format(kind="unsettled"), found


def redact_text(text: str, hand_over: bool = True) -> tuple[str, dict[str, int]]:
    """Redact secrets in `text`. Returns (clean_text, {kind: count}).

    _redact_plain to its end, then _ESCAPED_PATTERNS on its result, so they
    can only hide more. After each change _redact_plain runs again: at most
    _MAX_RUNS changes, then the whole text becomes [REDACTED:unsettled]. A
    second call on a result returns that result and an empty dict.
    """
    if _TRIGGER_RE.search(text) is None:
        if text and hand_over:
            _maybe_yield()
        return text, {}
    text, found = _redact_plain(text, hand_over)
    for _ in range(_MAX_RUNS + 1):
        opened = _apply_patterns(text, found, _ESCAPED_PATTERNS, [])
        if opened == text:
            return text, found
        text, more = _redact_plain(opened, hand_over)
        for kind, n in more.items():
            found[kind] = found.get(kind, 0) + n
    found["unsettled"] = 1
    return REPLACEMENT_FMT.format(kind="unsettled"), found


# What the walk calls for a string inside embedded JSON. The same function, not
# a wrapper: one more call level would make a very deep nest reach Python's
# recursion limit earlier, and _embedded then leaves the leaf unwalked.
_redact_inner = redact_text


def _settle(text: str, found: dict[str, int], places: list) -> str:
    """The pattern loops. Returns the settled text; `found` and `places` are
    updated in place.

    Order: one replacement can open the way for another, so SECRET_PATTERNS
    (with the split-key step before them) run until a pass changes nothing.
    THEN the orphan-value pattern runs once; if it changed something, both
    again.

    Budget: each of the two loops may make _MAX_RUNS (8) changing passes and
    then needs one that changes nothing. The first loop's budget starts again
    after each orphan-value pass that changed something. Plain nested URLs
    settle at once. The nest that costs a pass per level is a URL password
    that is a backslash and then PASSWORD="...", with the next such URL inside
    the quotes: n levels need n + 1 changing passes, so 7 levels settle and 8
    are capped.

    At the cap it fails closed: the WHOLE text becomes [REDACTED:unsettled]
    and nothing of the input is returned, so nothing in it can show.
    "unsettled" is counted 1 and the counts collected so far stay in the dict
    (that nest, 8 levels: url-credential 9, credential-assignment 8,
    unsettled 1). A caller that passes many lines gets that ONE marker for all
    of them.

    The counts are replacements made over all passes, not secrets found: one
    secret can count more than once (that nest with one level holds one
    password and counts url-credential 2, credential-assignment 1).
    """
    for _ in range(_MAX_RUNS + 1):
        for _ in range(_MAX_RUNS + 1):   # both loops: _MAX_RUNS changing passes, then one that must change nothing
            run_start = text
            if _SPLIT_KEY_RE.search(text):
                text = _redact_split_keys(text, found, places)
            text = _apply_patterns(text, found, SECRET_PATTERNS, places)
            if text == run_start:
                break
        else:
            break
        settled = text
        text = _apply_patterns(text, found, _ORPHAN_PATTERNS, places)
        if text == settled:
            return text
    found["unsettled"] = 1
    return REPLACEMENT_FMT.format(kind="unsettled")


def _is_spared(value: str) -> bool:
    """The allowlist, for a whole string. <...> with a marker in it held a
    secret, so it is no <placeholder>."""
    return bool(_GENERIC_VALUE_ALLOWLIST.match(value)
                and not (value.startswith("<") and "[REDACTED:" in value))


def _is_credential_value(value) -> bool:
    """A leaf worth redacting under a credential-named key: a non-empty
    string that is not a placeholder/path/already-redacted, or a number."""
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, (int, float)):
        return True
    return (isinstance(value, str) and bool(value.strip())
            and not _is_spared(value))


# Lists whose context sits in the NEIGHBOURING string (redact_obj). Redacting
# can take away the very word that gives the next string away (a Bearer right
# after a key), so a pair is read four ways, and hidden when one of them says
# so: both strings before the key tail step, both as _redact_plain returns
# them, the first string as given with the second from _redact_plain, and both
# as they are returned (what a second call reads):
#  - an argv flag (_FLAG_RE, the whole element) then its value: the value
#    goes whatever its length, unless it is empty, starts with a dash, or
#    the allowlist spares it (<...> with a marker in it is not spared). A flag
#    decides its pair alone: the pair rule below does not look at it (['--token', '--json'] stays);
#  - an element ending in the word Bearer, then a bearer-shaped value;
#  - a list of exactly two strings, a credential name then a credential
#    value that is not itself a credential name (['X-Api-Key', '...']).
_BEARER_BEFORE_RE = re.compile(r"(?i)(?<![\w-])bearer\s*$")
_BEARER_VALUE_RE = re.compile(r"[A-Za-z0-9_\-./+=]{20,}")


def _neighbour_kind(prev: str, item: str, pair: bool) -> str | None:
    """The kind item is redacted as, given the string before it, or None.
    pair: the two are the whole list."""
    if _FLAG_RE.fullmatch(prev):
        if item and not item.startswith("-") and not _is_spared(item):
            return "credential-assignment"
        return None
    if _BEARER_BEFORE_RE.search(prev) and _BEARER_VALUE_RE.fullmatch(item):
        return "bearer-token"
    if (pair and _CREDENTIAL_KEY_RE.fullmatch(prev)
            and _is_credential_value(item) and not _CREDENTIAL_KEY_RE.fullmatch(item)):
        return "credential-field"
    return None


def _names_credential(node: dict) -> bool:
    """True for a name/value record ({'name': 'API_KEY', 'value': '...'},
    keys in any case, 'key' for 'name') whose name is a credential name."""
    return any(isinstance(k, str) and k.lower() in ("name", "key")
               and isinstance(v, str) and _CREDENTIAL_KEY_RE.fullmatch(v)
               for k, v in node.items())


# Embedded JSON (REDACTION_VERSION 12, snag-mnemo-redaction-misses-secret-
# two-json-levels-deep): a tool output that printed JSON holding a JSON
# string reaches redact_obj as a string leaf whose quotes, one level down,
# carry backslashes, so neither the key walk nor the field pattern sees
# the name next to its value. A string leaf that is, as a whole, a JSON
# object or array is walked as the object it carries, strings inside it
# too, up to this many levels of strings inside strings. At the cap a string
# gets the text patterns, and becomes [REDACTED:unsettled] whole when their
# result still is a JSON object or array. A string that is no JSON (cut off,
# several JSON values) stands with the text patterns, the escaped field form
# above among them; one that looks like JSON and cannot be read or walked (a
# number too long, nested too deep) becomes the marker too.
_EMBEDDED_JSON_MAX_DEPTH = 6
# Nodes walked inside embedded JSON between GIL hand-offs. A string in there
# hands over by itself only at this many characters or more: one hand-off per
# short string cost more than all the patterns.
_EMBEDDED_YIELD_EVERY = 4096


class _Repeats(dict):
    """A parsed JSON object that had a key twice. The dict holds each key's
    last value, as json.loads does; record is _names_credential over every
    pair, the dropped ones too."""
    record = False


def _load_embedded(s: str, dropped: list):
    """The object or array the JSON string s carries, or None when s is no
    such string. Raises ValueError or RecursionError when s looks like one
    and cannot be read. Each dropped earlier value of a repeated key goes
    into dropped, under its key, with its object's record verdict."""
    t = s.strip()
    if not (len(t) > 1 and t[0] in "{[" and t[-1] in "}]"):
        return None

    def _pairs(pairs):
        d = {}
        twice = []
        for k, v in pairs:
            if k in d:
                twice.append(_Repeats({k: d[k]}))
            d[k] = v
        if twice:
            d = _Repeats(d)
            record = any(_names_credential({k: v}) for k, v in pairs)
            for one in (d, *twice):
                one.record = record
            dropped.extend(twice)
        return d

    try:
        return json.loads(s, object_pairs_hook=_pairs)
    except json.JSONDecodeError:
        return None


def _free_key(key, taken: dict):
    """key, or key#2, key#3, ... when taken already has it."""
    if key not in taken:
        return key
    n = 2
    while f"{key}#{n}" in taken:
        n += 1
    return f"{key}#{n}"


# A node's full text that is one marker, of any kind.
_WHOLE_MARKER_RE = re.compile(r"\[REDACTED:[a-z-]+\]")


def _only_hides(given: str, node: str) -> bool:
    """Whether node adds nothing to given: what stands between node's markers
    stands in given, in the same order."""
    at = 0
    for piece in _WHOLE_MARKER_RE.split(node):
        at = given.find(piece, at)
        if at < 0:
            return False
        at += len(piece)
    return True


def _join_readings(given, one, two):
    """What either reading of given hides, node by node, by position: where
    one reading left a node as it was, the other's is taken; where both
    changed it to different things that cannot be joined inside, reading
    one's when each is one whole marker, else the unsettled marker. Equal
    length does not prove that the places line up: reading two's node is
    taken only when it adds nothing to the given one (_only_hides, a string
    as it is, anything else as json.dumps), else the unsettled marker. A JSON
    string that comes out as reading one has it keeps reading one's text,
    unless that text was hidden in and still carries a dropped pair."""
    if isinstance(one, str) and isinstance(two, str):
        if one == given:
            if not _only_hides(given, two):
                return REPLACEMENT_FMT.format(kind="unsettled")
            one = two
        elif two == given:
            two = one
        if one == given:
            return one
        repeats: list = []
        a = _load_embedded(one, repeats)
        b = a if one == two else _load_embedded(two, [])
        g = _load_embedded(given, []) if isinstance(given, str) else None
        if a is None or b is None or (g is None and one != two):
            if one == two or (_WHOLE_MARKER_RE.fullmatch(one)
                              and _WHOLE_MARKER_RE.fullmatch(two)):
                return one
            return REPLACEMENT_FMT.format(kind="unsettled")
        joined = json.dumps(_join_readings(g, a, b))
        return one if not repeats and joined == json.dumps(a) else joined
    same = one is two
    if (isinstance(one, dict) and isinstance(two, dict) and len(one) == len(two)
            and (same or isinstance(given, dict) and len(given) == len(one))):
        old = (list(given.items()) if isinstance(given, dict) and len(given) == len(one)
               else [(None, None)] * len(one))
        out: dict = {}
        for (gk, gv), (ak, av), (bk, bv) in zip(old, one.items(), two.items()):
            out[_free_key(_join_readings(gk, ak, bk), out)] = _join_readings(gv, av, bv)
        return out
    if (isinstance(one, list) and isinstance(two, list) and len(one) == len(two)
            and (same or isinstance(given, list) and len(given) == len(one))):
        old = (given if isinstance(given, list) and len(given) == len(one)
               else [None] * len(one))
        return [_join_readings(g, a, b) for g, a, b in zip(old, one, two)]
    # Compared as text: NaN is not equal to itself, and True equals 1.
    g, a, b = json.dumps(given), json.dumps(one), json.dumps(two)
    if a == g:
        fits = _only_hides(given if isinstance(given, str) else g,
                           two if isinstance(two, str) else b)
        return two if fits else REPLACEMENT_FMT.format(kind="unsettled")
    return one if b in (g, a) else REPLACEMENT_FMT.format(kind="unsettled")


def redact_obj(obj):
    """Recursively redact every string inside dicts/lists/strings.

    Returns (clean_obj, {kind: count}). Non-string leaves pass through
    untouched. Used for /ingest metadata, key_facts lists, etc.

    A string leaf that is a whole JSON object or array is walked as that
    object (see _EMBEDDED_JSON_MAX_DEPTH for the cap and for a leaf that
    cannot be read). Where the text patterns change it, it is read a second
    time, the walk first, and what either reading hides is hidden. It comes
    back byte-identical when nothing in it was redacted, and with its own
    spacing when the text patterns alone hid all there was and no repeated
    key is left in what they changed. Otherwise it is
    re-serialized (json.dumps, default separators, ASCII escapes), without
    the earlier values of a repeated key. A re-serialization the text patterns
    hide in and leave as no JSON becomes [REDACTED:unsettled].

    unsettled counts, for each string and each dict key outside any JSON
    string, at least the [REDACTED:unsettled] markers it holds more than it
    held as given.
    """
    totals: dict[str, int] = {}
    marker = REPLACEMENT_FMT.format(kind="unsettled")
    uncounted: list[int] = []   # per string at depth 0: markers gained, not counted
    walked = [0]

    def _merge(into: dict[str, int], counts: dict[str, int]) -> None:
        for k, v in counts.items():
            into[k] = into.get(k, 0) + v

    def _hands_over(s: str, depth: int) -> bool:
        return not depth or len(s) >= _EMBEDDED_YIELD_EVERY

    def _unsettled(into: dict[str, int]) -> str:
        into["unsettled"] = into.get("unsettled", 0) + 1
        return REPLACEMENT_FMT.format(kind="unsettled")

    def _string(s: str, depth: int, into: dict[str, int]) -> str:
        # Reading 1: the text patterns first, on the string as given (they
        # read escapes that the parse below undoes), then the walk of what it
        # carries, on their result. The top leaf repeats the walk until
        # nothing changes; the levels inside repeat with it. Then, when the
        # text patterns changed s, reading 2 and the join, which only take
        # away; the top leaf repeats all of it until the join changes nothing.
        for _ in range(_MAX_RUNS + 1):
            clean, counts = _redact_inner(s, _hands_over(s, depth)) if depth else redact_text(s)
            if depth >= _EMBEDDED_JSON_MAX_DEPTH:
                _merge(into, counts)
                try:
                    return clean if _load_embedded(clean, []) is None else _unsettled(into)
                except (ValueError, RecursionError):
                    return _unsettled(into)
            changed = clean != s
            for _ in range(_MAX_RUNS + 1):
                opened = _embedded(clean, depth, counts)
                if opened is None or opened == clean:
                    break
                clean = opened
                if depth:
                    break
            else:
                _merge(into, counts)
                into["unsettled"] = 1
                return REPLACEMENT_FMT.format(kind="unsettled")
            joined = _both(s, clean, depth, counts) if changed else None
            _merge(into, counts)
            if joined is None:
                return clean
            if depth:
                return joined
            s = joined
        return _unsettled(into)

    def _both(s: str, first: str, depth: int, counts: dict[str, int]):
        """Reading 2 of s, joined with reading 1 (first, its counts in
        counts). None when first stands: it is the marker, s is no JSON, or
        the join hides nothing more and drops nothing."""
        if first == REPLACEMENT_FMT.format(kind="unsettled"):
            return None
        found: dict[str, int] = {}
        try:
            dropped: list = []
            given = _load_embedded(s, dropped)
            if given is None:
                return None
            out = json.dumps(_walk_embedded(given, dropped, depth, found))
            out, more = _redact_inner(out, _hands_over(out, depth)) if depth else redact_text(out)
            _merge(found, more)
            if _load_embedded(first, []) is None or _load_embedded(out, []) is None:
                return _unsettled(counts)
            joined = _join_readings(s, first, out)
        except (ValueError, RecursionError):
            return _unsettled(counts)
        if joined == first:
            return None
        for kind, n in found.items():
            counts[kind] = max(counts.get(kind, 0), n)
        return joined

    def _walk_embedded(inner, dropped: list, depth: int, found: dict[str, int]):
        """The walk of what a JSON string carries. The rewrite leaves a
        repeated key's earlier value out; a secret in it still counts."""
        clean = _walk(inner, depth + 1, found)
        for value in dropped:
            _walk(value, depth + 1, found)
        return clean

    def _embedded(s: str, depth: int, into: dict[str, int]):
        """The redacted re-serialization of s, the marker when s looks like
        JSON and cannot be read or walked or when the text patterns leave its
        re-serialization as no JSON, or None when s is no JSON object or
        array or nothing inside it was redacted (s then stands)."""
        dropped: list = []
        found: dict[str, int] = {}
        try:
            inner = _load_embedded(s, dropped)
            if inner is None:
                return None
            clean = _walk_embedded(inner, dropped, depth, found)
            if not found:
                return None
            rewrite = json.dumps(clean, ensure_ascii=True)
        except (ValueError, RecursionError):
            return _unsettled(into)
        # The text patterns over the rewrite: a new marker or the ASCII
        # escapes can open the way for one.
        out, counts = (_redact_inner(rewrite, _hands_over(rewrite, depth)) if depth
                       else redact_text(rewrite))
        _merge(into, found)
        _merge(into, counts)
        if out != rewrite and out != marker:    # the marker: redact_text gave up and counted it
            try:
                if _load_embedded(out, []) is None:
                    return _unsettled(into)
            except (ValueError, RecursionError):
                return _unsettled(into)
        return out

    def _credential_leaf(value, depth: int, into: dict[str, int]):
        # Under a credential name. A value the allowlist spares is walked, and
        # goes after all when the walk hid a part of it.
        before = len(uncounted)
        clean = value if _is_credential_value(value) else _walk(value, depth, into)
        if _is_credential_value(clean):
            del uncounted[before:]      # its markers go with it
            into["credential-field"] = into.get("credential-field", 0) + 1
            return REPLACEMENT_FMT.format(kind="credential-field")
        return clean

    def _walk(node, depth: int, into: dict[str, int]):
        if depth:
            walked[0] += 1
            if walked[0] % _EMBEDDED_YIELD_EVERY == 0:
                _maybe_yield()
        if isinstance(node, str):
            if depth:
                return _string(node, depth, into)
            # The join writes markers and counts none. What this string gained
            # is settled here, at the top: inside a JSON string a count also
            # decides whether that string is rewritten.
            counts: dict[str, int] = {}
            clean = _string(node, depth, counts)
            _merge(into, counts)
            if clean != node:
                short = clean.count(marker) - node.count(marker) - counts.get("unsettled", 0)
                if short > 0:
                    uncounted.append(short)
            return clean
        if isinstance(node, list):
            clean = []
            before = None      # the string before, in its four forms
            for item in node:
                if not isinstance(item, str):
                    before = None
                    clean.append(_walk(item, depth, into))
                    continue
                owed = len(uncounted)
                full = _walk(item, depth, into)
                # Before the escaped and embedded steps, then before the key
                # tail step (only a string with an END line can differ there).
                over = _hands_over(item, depth)
                plain = _redact_plain(item, over)[0] if full != item else full
                base = _redact_base(item, over)[0] if _KEY_END_RE.search(item) else plain
                kind = None
                if before:
                    pair = len(node) == 2
                    kind = (_neighbour_kind(before[1], base, pair)
                            or _neighbour_kind(before[2], plain, pair)
                            or _neighbour_kind(before[0], plain, pair)
                            or _neighbour_kind(before[3], full, pair))
                before = (item, base, plain, full)
                if kind:
                    del uncounted[owed:]        # its markers go with it
                    _merge(into, {kind: 1})
                    full = REPLACEMENT_FMT.format(kind=kind)
                clean.append(full)
            return clean
        if isinstance(node, dict):
            # v4.25.1: KEYS too. A secret used as a dict key (a tool_use
            # input keyed by a token, an attachment map) used to pass
            # through untouched with counts == {} (review of 3138ba7).
            # v4.25.2: two secrets of one kind both redact to the same
            # key, and the later one overwrote the earlier value. A key
            # that lands on an occupied slot gets '#2', '#3', ... so every
            # value survives (review of 1717aeb).
            out: dict = {}
            record = node.record if isinstance(node, _Repeats) else _names_credential(node)
            for key, value in node.items():
                new_key = _free_key(_walk(key, depth, into) if isinstance(key, str) else key, out)
                if (isinstance(key, str) and _CREDENTIAL_KEY_RE.fullmatch(key)
                        and isinstance(value, list)):
                    # v4.26.1: a list under a credential name (Node gives
                    # set-cookie as an array) -- each scalar element goes.
                    out[new_key] = [_credential_leaf(item, depth, into) for item in value]
                    continue
                if (isinstance(key, str)
                        and (_CREDENTIAL_KEY_RE.fullmatch(key)
                             or record and key.lower() == "value")):
                    # v4.25.3 (inspection #1): the key names a credential,
                    # so the value goes whatever its shape.
                    out[new_key] = _credential_leaf(value, depth, into)
                    continue
                out[new_key] = _walk(value, depth, into)
            return out
        return node

    out = _walk(obj, 0, totals)
    if uncounted:
        totals["unsettled"] = totals.get("unsettled", 0) + sum(uncounted)
    return out, totals
