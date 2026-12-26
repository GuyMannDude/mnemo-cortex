"""v4.1 secret redaction — pattern coverage + server wiring.

The pattern tests use realistic FAKE key shapes (correct prefix + length,
random bodies). The sk-or-v1 case is the Session-73 regression: the old grep
mask `sk-or-[A-Za-z0-9]{20}` missed the hyphen in `v1-`, leaking two live keys
into a transcript. Every shape here must match the credential it claims to.
"""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from agentb.redact import redact_text, redact_obj
from agentb.config import (
    AgentBConfig, ResilientProviderConfig, ProviderConfig,
    CacheConfig, ServerConfig, ClassificationConfig, DEFAULT_PERSONAS,
)

VEC = [0.0] * 768
VEC[0] = 1.0
_STATUS = {"primary": "fake", "active": "fake", "failed_over": False,
           "circuit_open": False, "primary_retry_in": None, "fallback_count": 0}


class FakeEmbedding:
    active_label = "fake/embed"
    @property
    def status(self): return _STATUS
    async def embed(self, text, *, use_breaker=True, task_type="document"): return list(VEC)
    async def health_check(self): return True


class FakeReasoning:
    active_label = "fake/reason"
    @property
    def status(self): return _STATUS
    async def generate(self, prompt, system="", max_tokens=2048, *, use_breaker=True): return "decision"
    async def health_check(self): return True


@pytest.fixture
def client(tmp_path):
    cfg = AgentBConfig(
        reasoning=ResilientProviderConfig(primary=ProviderConfig(provider="ollama", model="x")),
        embedding=ResilientProviderConfig(primary=ProviderConfig(provider="ollama", model="nomic-embed-text")),
        cache=CacheConfig(), server=ServerConfig(host="127.0.0.1", port=50099),
        data_dir=str(tmp_path),
        classification=ClassificationConfig(enabled=False),
        personas=dict(DEFAULT_PERSONAS),
    )
    with patch("agentb.server.create_resilient_embedding", return_value=FakeEmbedding()), \
         patch("agentb.server.create_resilient_reasoning", return_value=FakeReasoning()):
        from agentb.server import create_app
        with TestClient(create_app(cfg)) as c:
            yield c


# ── Pattern coverage (realistic fake shapes) ──
# Samples are assembled at RUNTIME from fragments. A full key-shaped literal
# in this file trips GitHub push protection and any other secret scanner —
# which is exactly the behavior these patterns exist to feed. (The first
# version of this file was blocked at push for precisely that reason.)

_B = "AbCdEfGh" + "IjKlMnOp" + "QrStUvWx" + "Yz012345"  # 32 opaque chars
_HEX = "9f86" + "d081" + "884c" + "7d65" + "9a2f" + "eaa0" + "c55a" + "d015"  # 32 hex

SECRET_SAMPLES = [
    # (kind, sample) — bodies are synthetic, prefixes/structure are real
    ("openrouter", "sk-or-" + "v1-" + _HEX + _HEX),
    ("openrouter", "sk-or-" + _B),
    ("anthropic", "sk-ant-" + "api03-" + _B + "_-" + _B[:8]),
    ("openai", "sk-proj-" + _B),
    ("openai", "sk-" + _B),
    ("github", "ghp_" + _B + "6789"),
    ("github", "github_pat_" + "11ABCDEFG0_" + _B + _B[:10]),
    ("aws", "AKIA" + "IOSFODNN" + "7EXAMPLE"),
    ("google", "AIza" + "SyA-" + _B + "9"),
    ("slack", "xoxb-" + "1234567890-" + "1234567890123-" + _B[:16]),
    ("stripe", "sk_live_" + _B),
    ("tailscale", "tskey-" + "auth-" + "kFGiAS5CNTRL-" + _B[:16]),
    ("huggingface", "hf_" + _B + "6789"),
    ("npm", "npm_" + _B + "6789"),
    ("shopify", "shpat_" + _HEX),
    ("jwt", "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0" + "." + _B + _B[:11]),
]


@pytest.mark.parametrize("kind,sample", SECRET_SAMPLES)
def test_redacts_known_key_shapes(kind, sample):
    text = f"oops, printed it: {sample} in the terminal"
    clean, counts = redact_text(text)
    assert sample not in clean, f"{kind} sample survived redaction"
    assert f"[REDACTED:{kind}]" in clean
    assert counts.get(kind, 0) >= 1


def test_redacts_pem_private_key_block():
    pem = ("-----BEGIN " + "OPENSSH PRIVATE KEY-----\n"
           + "b3Blbn" + "NzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMw\n"
           + "-----END " + "OPENSSH PRIVATE KEY-----")
    clean, counts = redact_text(f"key file contents:\n{pem}\ndone")
    assert "BEGIN OPENSSH" not in clean
    assert counts["private-key"] == 1


def test_redacts_generic_assignment():
    clean, counts = redact_text("set MNEMO_AUTH_TOKEN=Zx9kQp3vTn8wRy2mLb6cHd4f then restart")
    assert "Zx9kQp3vTn8wRy2mLb6cHd4f" not in clean
    assert counts["generic-assignment"] == 1


def test_generic_assignment_skips_placeholders_and_paths():
    for text in [
        "api_key=${OPENROUTER_API_KEY} from env",
        "password: <your-password-here>",
        "auth_token=/home/guy/.mnemo-auth-token",
        "api_key=xxxxxxxxxxxxxxxx",
    ]:
        clean, counts = redact_text(text)
        assert counts == {}, f"false positive on: {text}"
        assert clean == text


def test_clean_prose_untouched():
    text = ("Deployed mnemo-cortex v4.0.3 to artforge:50001. The sk-learn "
            "pipeline and the task-force notes are unaffected. Port 50060.")
    clean, counts = redact_text(text)
    assert clean == text
    assert counts == {}


def test_idempotent():
    sample = "sk-or-v1-" + "a1" * 32
    once, _ = redact_text(f"key {sample}")
    twice, counts = redact_text(once)
    assert twice == once
    assert counts == {}


def test_redact_obj_walks_nested_structures():
    obj = {
        "actions": [{"command": "export GH=ghp_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789", "n": 3}],
        "note": "fine",
    }
    clean, counts = redact_obj(obj)
    assert "ghp_" not in json.dumps(clean)
    assert clean["actions"][0]["n"] == 3
    assert clean["note"] == "fine"
    assert counts["github"] == 1


# ── Server wiring ──

def test_writeback_redacts_before_storage(client, tmp_path):
    key = "sk-or-v1-" + "b2" * 32
    r = client.post("/writeback", json={
        "session_id": "leak-test",
        "summary": f"Rotated the OpenRouter key, new value {key} saved to USB.",
        "key_facts": [f"old key {key} revoked"],
        "category": "decision",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["redactions"] == 2
    mem_path = tmp_path / "agents" / "default" / "memory" / f"{body['memory_id']}.json"
    stored = mem_path.read_text()
    assert key not in stored
    assert "[REDACTED:openrouter]" in stored


def test_ingest_redacts_prompt_response_metadata(client, tmp_path):
    key = "sk-ant-api03-" + "c3" * 24
    r = client.post("/ingest", json={
        "prompt": f"here is the key: {key}",
        "response": "saved it",
        "metadata": {"actions": [f"echo {key}"]},
    })
    assert r.status_code == 200
    assert r.json()["redactions"] == 2
    hot = list((tmp_path / "agents" / "default" / "sessions" / "hot").glob("*.jsonl"))
    assert hot, "expected a hot session file"
    content = hot[0].read_text()
    assert key not in content
    assert "[REDACTED:anthropic]" in content


# ── v4.25.3: inspection #1 / #2 (code-inspection-2026-09-24-cc3.md) ──

def test_inspection_1_json_key_credential_redacted():
    """A credential NAME as a JSON key with its secret as the value: redact_obj
    walked key and value as separate strings, and the name-then-[=:] patterns
    never matched raw JSON (the closing quote sits before the colon)."""
    secret = "Zx9qR4tLm2Vb7Kp1Wd"
    obj = {"password": secret, "GITHUB_TOKEN": secret, "apiKey": "short",
           "SHOPIFY_KEY": secret, "secret_key": secret,
           "nested": [{"client_secret": secret, "Authorization": "Basic " + secret}]}
    clean, counts = redact_obj(obj)
    assert secret not in json.dumps(clean)
    assert "short" not in json.dumps(clean)
    assert counts == {"credential-field": 7}
    # Ordinary fields that merely contain the words stay untouched.
    keep = {"max_tokens": 1500, "tokenizer": "cl100k", "author": "guy",
            "password_hint": "the dog", "flag_token": True, "api_key": "",
            # ordinary code names: *_key is redacted only in UPPERCASE form
            "sort_key": "created_at", "primary_key": "id", "public_key": "ssh-ed25519 AAAA"}
    assert redact_obj(keep) == (keep, {})

    for raw in ('{"password": "%s"}' % secret, '{"password":"pass"}',
                '{"x-api-key": "%s", "n": 1}' % secret):
        out, found = redact_text(raw)
        assert found == {"credential-field": 1}, raw
        assert json.loads(out)  # still valid JSON — only the value went
        assert secret not in out and '"pass"' not in out
    # Control: the name=value form still redacts as before, and it is idempotent.
    assert redact_text("password=" + secret) == (
        "password=[REDACTED:generic-assignment]", {"generic-assignment": 1})
    once, _ = redact_text('{"password": "%s"}' % secret)
    assert redact_text(once) == (once, {})


def test_inspection_2_partial_pem_redacted():
    """A private key with no END line (head of a key file, a clipped
    tool_result) was stored raw: the pattern needed BEGIN…END."""
    body = "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW"
    begin = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"   # split: push-guard
    out, found = redact_text(begin + "\n" + body + "\n" + body[:20])
    assert found == {"private-key": 1}
    assert body[:20] not in out and "BEGIN" not in out
    # Inside raw JSON (escaped newlines): the body goes, the JSON survives.
    line = json.dumps({"tool_result": begin + "\n" + body, "n": 1})
    out, found = redact_text(line)
    assert found == {"private-key": 1}
    assert json.loads(out) == {"tool_result": "[REDACTED:private-key]", "n": 1}
    # Prose after an unterminated key survives; only key-shaped runs go.
    out, _ = redact_text(begin + "\n" + body + "\nbmUAAAAE\n\nand then we asked about Tokyo.")
    assert out == "[REDACTED:private-key]\n\nand then we asked about Tokyo."
    # Control: a complete block still redacts to its END line only.
    full = begin + "\n" + body + "\n-----END " + "OPENSSH PRIVATE KEY-----\nafter."
    assert redact_text(full) == ("[REDACTED:private-key]\nafter.", {"private-key": 1})


# ── v4.26.1: short credential-named key=value + Cookie headers ──
# (snag-redactor-short-kv-secret-passes.md; batch 2 leftovers #4 + #3)

SHORT = "abc" + "123"   # six chars: under the 16-char generic floor


@pytest.mark.parametrize("text, secret", [
    ("password=" + SHORT, SHORT),
    ('password="' + SHORT + '"', SHORT),
    ("api_key=" + SHORT + "45", SHORT + "45"),
    ("PASSWORD=" + SHORT, SHORT),
    ("password = '" + SHORT + "'", SHORT),
    ("export DB_PASSWORD=hunt" + "er2 && run", "hunt" + "er2"),
    ("GITHUB_TOKEN=" + SHORT + "xyz\n", SHORT + "xyz"),
    ("https://x.test/cb?user=guy&token=" + SHORT + "&page=2", SHORT),
    ("mysql --password=" + SHORT + " -u root", SHORT),
    ("password=p@ss!" + "23", "p@ss!" + "23"),
    ("db.password=" + SHORT, SHORT),
    ("token=" + SHORT + "==", SHORT),            # base64 padding
])
def test_short_credential_named_assignment_redacted(text, secret):
    out, found = redact_text(text)
    assert secret not in out, text
    assert found == {"credential-assignment": 1}, (text, found)
    assert redact_text(out) == (out, {})   # idempotent


@pytest.mark.parametrize("text, kept", [
    ("Cookie: session=" + SHORT, "Cookie: "),
    ("Set-Cookie: sid=" + SHORT + "; Path=/; HttpOnly", "Set-Cookie: "),
    ('curl -H "Cookie: a=1; sid=' + SHORT + '" https://x.test', '" https://x.test'),
    ("> cookie: sid=" + SHORT + "\n< HTTP/1.1 200", "\n< HTTP/1.1 200"),
    ('Cookie: sid="' + SHORT + '"; b=2', "Cookie: "),         # RFC 6265 quoted
])
def test_cookie_header_redacted(text, kept):
    out, found = redact_text(text)
    assert SHORT not in out, text
    assert found == {"cookie": 1}, (text, found)
    assert kept in out
    assert redact_text(out) == (out, {})


def test_cookie_json_header_field_redacted():
    """A headers dict in a log line: the Cookie VALUE goes, JSON stays valid."""
    obj = {"headers": {"Cookie": "sid=" + SHORT, "Set-Cookie": "a=" + SHORT,
                       "Accept": "text/html"}}
    clean, counts = redact_obj(obj)
    assert SHORT not in json.dumps(clean)
    assert clean["headers"]["Accept"] == "text/html"
    out, found = redact_text(json.dumps(obj))
    assert SHORT not in out and json.loads(out)["headers"]["Accept"] == "text/html"
    # Node gives set-cookie as an array: every element goes.
    clean, counts = redact_obj({"set-cookie": ["sid=" + SHORT + "; Path=/", "b=" + SHORT],
                                "token": [None, True]})
    assert SHORT not in json.dumps(clean) and counts == {"credential-field": 2}
    assert clean["token"] == [None, True]


def test_short_secret_inside_raw_json_line():
    """Raw JSONL text: the quotes around the value arrive escaped."""
    line = json.dumps({"cmd": 'login password="' + SHORT + '" now', "n": 1})
    out, found = redact_text(line)
    assert SHORT not in out
    assert json.loads(out)["n"] == 1
    line = json.dumps({"cmd": "login password=" + SHORT + "\nnext"})
    out, _ = redact_text(line)
    assert SHORT not in out and json.loads(out)["cmd"].endswith("\nnext")


# The fails-closed pairing (doctrine-redaction-fails-closed): real-shaped lines
# that share the name=value shape and must come back byte-identical.
FALSE_POSITIVE_CORPUS = [
    "mode=ro", "sort_key=" + SHORT, "version=4.25.3", "branch=main",
    "immutable=1", "port=50001", "key=value", "timeout=5s", "tenant=cc",
    "model=claude-fable-5-1", "log_level=INFO", "GET /memories?page=2&sort=asc",
    "file:mnemo.db?mode=ro&immutable=1",
    # names that merely contain a credential word
    "max_tokens=4096", "num_tokens=123456", "password_hint=the_dog",
    "primary_key=user_id", "public_key=ssh-ed25519", "tokenizer=cl100k",
    "author=guy", "keyword=memory", "monkey=banana1",
    # code: the right-hand side is a variable, a call, or a comparison
    "if password==hashed_pw:", "token = self.access_token",
    "password = get_password()", "api_key=os.environ['API_KEY']",
    "token=tok.strip()", "password: str", "password: Optional[str] = None",
    "apiKey: string", "def f(password: str, token: str | None = None):",
    # placeholders, env references, too short to be a secret
    "password=${DB_PASSWORD}", "password=$DB_PASSWORD", "password=",
    'password=""', "password=abc", "api_key=<your-key>", "password=********",
    # prose about cookies (no name=value after the colon)
    "the cookie: chocolate chip", "Set-Cookie headers are not logged",
    "Cookie:", "cookies=enabled",
    # UPPERCASE *_KEY without a credential word (CC ruling I1, #3837)
    "SORT_KEY=created_at", "PRIMARY_KEY=user_id", "CACHE_KEY=memories",
    "PUBLIC_KEY=ssh-ed25519", "PARTITION_KEY=tenant", "FOREIGN_KEY=user_id",
    # a whole config block
    "[server]\nhost=0.0.0.0\nport=50001\nworkers=4\nlog_level=INFO\n",
]


@pytest.mark.parametrize("text", FALSE_POSITIVE_CORPUS)
def test_false_positive_corpus_byte_identical(text):
    assert redact_text(text) == (text, {})


def test_long_value_keeps_its_generic_kind():
    """The 16+ patterns still fire first: the kind a long secret reports is
    unchanged by 4.26.1."""
    long_secret = "Zx9qR4tLm2Vb7Kp1Wd"
    assert redact_text("password=" + long_secret) == (
        "password=[REDACTED:generic-assignment]", {"generic-assignment": 1})


def test_short_assignment_linear_on_long_name_runs():
    """No quadratic rescan: a 200k-char run of name characters is one pass."""
    import time
    for blob in ("a" * 200_000, "A_" * 100_000, "x.y-" * 50_000,
                 # rescans the review of the draft found (12 s / 8 s / 2 s)
                 "password=" * 20_000 + ",", "TOKEN=aaaaaaa|" * 14_000 + ",",
                 "cookie:" * 30_000, 'password="' * 20_000, "Cookie: a=" * 20_000):
        t0 = time.perf_counter()
        redact_text(blob)
        assert time.perf_counter() - t0 < 2.0, blob[:8]


# ── CC rulings #3837: *_KEY needs a credential word for the 6 floor (I1);
#    , and ) end a value instead of failing it open (D4) ──

@pytest.mark.parametrize("text, out", [
    ("API_KEY=" + SHORT, "API_KEY=[REDACTED:credential-assignment]"),
    ("SECRET_KEY=" + SHORT, "SECRET_KEY=[REDACTED:credential-assignment]"),
    ("PRIVATE_KEY=" + SHORT, "PRIVATE_KEY=[REDACTED:credential-assignment]"),
    ("session_key=" + SHORT, "session_key=[REDACTED:credential-assignment]"),
    ("MY_SERVICE_KEY=" + SHORT, "MY_SERVICE_KEY=[REDACTED:credential-assignment]"),
    ("Auth-Key=" + SHORT, "Auth-Key=[REDACTED:credential-assignment]"),
    # D4: a comma inside the value no longer fails the whole value open
    ("PASSWORD=abc," + "123", "PASSWORD=[REDACTED:credential-assignment]"),
    ("PASSWORD=abc," + "123,x9", "PASSWORD=[REDACTED:credential-assignment]"),
    ("PASSWORD=ab,," + "cd12", "PASSWORD=[REDACTED:credential-assignment]"),
    # D4: a kwarg / call argument ends at , or ) and is redacted (fail closed)
    ("f(password=" + SHORT + ", x=1)", "f(password=[REDACTED:credential-assignment], x=1)"),
    ("login(password=db_password)", "login(password=[REDACTED:credential-assignment])"),
    ("connect(host=h, password=pw_var1, port=5432)",
     "connect(host=h, password=[REDACTED:credential-assignment], port=5432)"),
    ("user=guy,token=" + SHORT + ",page=2", "user=guy,token=[REDACTED:credential-assignment],page=2"),
    # the next argument is a call / index / brace / comparison (light review)
    ("f(password=hunt" + "er22,g(x))", "f(password=[REDACTED:credential-assignment],g(x))"),
    ("f(token=" + SHORT + ",items[0])", "f(token=[REDACTED:credential-assignment],items[0])"),
    ("x(secret=" + SHORT + ",y{", "x(secret=[REDACTED:credential-assignment],y{"),
    ("token=" + SHORT + ",x==y", "token=[REDACTED:credential-assignment],x==y"),
])
def test_cc_rulings_3837_presence(text, out):
    assert redact_text(text) == (out, {"credential-assignment": 1})
    assert redact_text(out) == (out, {})


def test_bare_upper_key_keeps_the_16_floor():
    """I1: a bare *_KEY (no credential word) is not short-redacted, but a
    16+ value under it still goes (it did at f04e97d via the 6 floor)."""
    assert redact_text("SHOPIFY_KEY=abc123") == ("SHOPIFY_KEY=abc123", {})
    long_secret = "Zx9qR4tLm2Vb7Kp1Wd"
    out, found = redact_text("SHOPIFY_KEY=" + long_secret)
    assert long_secret not in out and sum(found.values()) == 1


def test_comma_values_stay_linear():
    import time
    for blob in ("password=a," * 20_000, "PASSWORD=" + "ab," * 60_000 + "(",
                 "token=" + "a" * 5 + "," * 100_000):
        t0 = time.perf_counter()
        redact_text(blob)
        assert time.perf_counter() - t0 < 2.0, blob[:12]


# ── v4.26.2: keys split by whitespace (snag-redactor-misses-whitespace-split-keys) ──
_G1, _G2 = "AIzaSyB1234567", "890abcdefghijklmnopqrstuv"   # 14 + 25 = 39, a Google shape once joined
assert len(_G1 + _G2) == 39


@pytest.mark.parametrize("text,out", [
    # the 09-24 leak: a file NAMED with the key, a space inside, echoed by ls
    (f"-rw-r--r-- 1 guy guy 290 Apr 14 13:43 {_G1} {_G2}.md\n",
     "-rw-r--r-- 1 guy guy 290 Apr 14 13:43 [REDACTED:google].md\n"),
    # a wrapped terminal line, and its JSON-escaped form in raw JSONL
    (f"key {_G1}\n{_G2} done", "key [REDACTED:google] done"),
    (f"key {_G1}\\n{_G2} done", "key [REDACTED:google] done"),
    ("token sk-ant-api03-" + "a1B" * 4 + "\n" + "c2D" * 7 + " next", "token [REDACTED:anthropic] next"),
    # prose after the key survives (a lowercase word ends the join)
    (f"{_G1} {_G2} and then some", "[REDACTED:google] and then some"),
    ("AIza" + "Q1w2e3r4t5" * 3 + "Zz9zz is my key", "[REDACTED:google] is my key"),
    # a LONG key wrapped mid-line: the first half is a key on its own, the
    # tail must go with it (review of the first draft)
    ("sk-ant-api03-" + "a1B" * 20 + "\n" + "c2D" * 16 + " next", "[REDACTED:anthropic] next"),
    # three fragments
    ("AIza" + "Q1w2e3r4t5" + " " + "Q1w2e3r4t5" + " " + "Q1w2e3r4t5Xy" + " ok", "[REDACTED:google] ok"),
    # a prefix in prose must not hide the key behind it
    (f"hf_ x {_G1} {_G2}", "hf_ x [REDACTED:google]"),
])
def test_split_vendor_key_redacted(text, out):
    clean, found = redact_text(text)
    assert clean == out
    assert sum(found.values()) == 1


@pytest.mark.parametrize("text", [
    "the AIza prefix marks a Google key",
    "hf_ models and npm_ tokens are prefixes",
    "sk-or- then nothing much",
    "[REDACTED-AIza-dYNs-20260925] marker text",   # CC2's marker shape
    # prose after a prefix (review of the first draft: words joined into a body)
    "sk-ant- keys are rotated automatically every quarter",
    "tskey- auth keys expire after ninety days",
    "xoxb- tokens are bot tokens here",
    "The sk-proj- prefix identifies project scoped credentials",
])
def test_split_scan_leaves_prose(text):
    assert redact_text(text) == (text, {})


# ── v4.26.3: a LEADING half of a key standing alone ──
@pytest.mark.parametrize("text,out", [
    ("ls: cannot access 'AIzaSyB1234567': No such file", "ls: cannot access '[REDACTED:google]': No such file"),
    ("half sk-ant-api03-a1B2 here", "half [REDACTED:anthropic] here"),
    (f"{_G1} short", "[REDACTED:google] short"),   # was a 4.26.2 negative: a lone half IS a fragment now
])
def test_leading_half_alone_redacted(text, out):
    clean, found = redact_text(text)
    assert clean == out and sum(found.values()) == 1


@pytest.mark.parametrize("text", [
    "keys start with AIzaSy and are 39 chars",     # the bare 6-char prefix is prose
    "sk-ant-api keys",                             # no digits-dash body
    "the AIzaSy- prefix",                          # 1 char after: below the floor of 6
])
def test_leading_half_floor_leaves_prose(text):
    assert redact_text(text) == (text, {})


def test_hostile_prefix_run_stays_linear():
    """snag-redactor-strict-patterns-quadratic: an 80k-char run of vendor
    prefixes took ~93 s because the generic-assignment name prefix was an
    unbounded `[a-z0-9_-]*` that backtracked from every word boundary.
    Bounded to {0,64}, the whole pass takes ~0.4 s; 5 s leaves CI headroom."""
    import time
    text = "-hf_" * 20000
    t0 = time.monotonic()
    clean, counts = redact_text(text)
    assert time.monotonic() - t0 < 5.0   # fixed code ~0.4 s; the bug took ~93 s
    assert clean == text and counts == {}


# A value left behind right after a redaction marker and a sign: a pattern can
# take the NAME of a NAME=value line for part of a key, or for a password. The
# name goes into the marker and "=value" stays, shown. The value must go too.
# ── Orphan values: marker, then = or :, then a value ──

def _OV_marker(kind):
    return "[REDACTED:" + kind + "]"


def _OV_build_rows():
    """The rows: (label, text, clean text, counts, limit)."""
    nl = "\n"
    val = "Zq9" * 10                          # 30 characters, the planted value
    val2 = "hunter2" * 3                      # 21 characters, a second one
    long_name = "SHOPIFY_ADMIN_" + "API_KEY"  # 21 characters, a credential NAME
    m = _OV_marker
    ga, ec, ov = m("generic-assignment"), m("env-credential"), m("orphan-value")
    vendor = [(k, s) for k, s in SECRET_SAMPLES if k != "jwt"]
    ant, ma = dict(vendor)["anthropic"], m("anthropic")
    ghp = [s for _, s in vendor if s.startswith("ghp_")][0]
    rows = []

    # limit=True: a planted piece is STILL VISIBLE in the clean text, a known limit pinned on purpose.
    def same(label, text, out, counts, limit=False):
        """The orphan-value rule has nothing to do here."""
        rows.append((label, text, out, counts, limit))

    def chg(label, text, out, counts, limit=False, n=1):
        """The orphan-value rule fires n times, on top of the other counts."""
        rows.append((label, text, out, {**counts, "orphan-value": n}, limit))

    # a: vendor key, newline, NAME=value (15 samples x 5 names). eaten: the
    # names the split-key scan takes into the key, per sample.
    names = [("DB_PASSWORD", ga), ("PASSWORD", ga), ("DB-PASSWORD", ga), ("TOKEN", ec), ("API_KEY", ga)]
    all5 = "DB_PASSWORD PASSWORD DB-PASSWORD TOKEN API_KEY"
    p3, p2 = "PASSWORD DB-PASSWORD TOKEN", "PASSWORD TOKEN"
    eaten = {0: p3, 1: p3, 2: all5, 3: all5, 5: p2, 6: "DB_PASSWORD PASSWORD TOKEN API_KEY",
             8: all5, 9: p3, 10: p2, 11: p3, 12: p2, 13: p2}
    for i, (kind, key) in enumerate(vendor):
        for name, mk in names:
            label, text = "a-%02d-%s-%s" % (i, kind, name), key + nl + name + "=" + val
            if name in eaten.get(i, "").split():
                chg(label, text, m(kind) + "=" + ov, {kind: 1})
            else:
                same(label, text, m(kind) + nl + name + "=" + mk, {kind: 1, mk[10:-1]: 1})

    # b: what sits between the key and the name
    a1 = {"anthropic": 1}
    for label, sep in [("lf", nl), ("crlf", "\r\n"), ("lf-2sp", nl + "  "), ("lf-tab", nl + "\t"),
                       ("blank", nl + nl), ("esc-n", "\\n"), ("space", " ")]:
        chg("b-" + label, ant + sep + "DB_PASSWORD=" + val, ma + "=" + ov, a1)
    chg("b-colon", ant + nl + "DB_PASSWORD: " + val, ma + ": " + ov, a1)
    chg("b-two-names", ant + nl + "DB_PASSWORD=" + val + nl + "API_TOKEN=" + val2,
        ma + "=" + ov + nl + "API_TOKEN=" + ec, {"anthropic": 1, "env-credential": 1})

    # c: guards on the split-key scan
    gh, gh1 = m("github"), {"github": 1}
    same("c-wrap-tail-eq", ghp[:20] + nl + ghp[20:] + "=", gh + "=", gh1)
    chg("c-wrap-tail-colon", ghp[:20] + nl + ghp[20:] + ": x", gh + ": " + ov, gh1)
    chg("c-wrap-namelike-tail", ghp[:20] + nl + ghp[20:28] + "KEY" + ghp[31:] + "x9KEY" + "=1", gh + "=" + ov, gh1)
    same("c-full-then-tail-eq", ant + nl + "Qq7Ww8Ee9Rr0=", ma + "=", a1)
    same("c-export", ant + nl + "export DB_PASSWORD=" + val, ma + nl + "export DB_PASSWORD=" + ga,
         {"anthropic": 1, "generic-assignment": 1})
    same("c-prose", ant + " keys are rotated", ma + " keys are rotated", a1)
    same("c-wrapped", ant[:40] + nl + ant[40:], ma, a1)

    # d: a credential name with nothing after it, then NAME=value: the NAME is
    # taken for the password. A name under 16 characters is not.
    g1 = {"generic-assignment": 1}
    for label, head in [("prompt-lf", "Enter password:" + nl), ("prompt-crlf", "password:\r\n"),
                        ("prompt-blank", "Enter password:" + nl + nl), ("empty-env", "PASSWORD=" + nl)]:
        chg("d-" + label, head + long_name + "=" + val, head + ga + "=" + ov, g1)
    same("d-empty-env-token", "API_TOKEN=" + nl + long_name + "=" + val, "API_TOKEN=" + nl + ec + "=" + ga,
         {"generic-assignment": 1, "env-credential": 1})
    chg("d-same-line", "PASSWORD= my_service_client_secret=" + val, "PASSWORD= " + ga + "=" + ov, g1)
    chg("d-name-colon", "password:" + nl + "my_long_service_api_secret: " + val, "password:" + nl + ga + ": " + ov, g1)
    chg("d-floor-16", "password:" + nl + "ABCDEFGHIJKL_KEY" + "=" + val, "password:" + nl + ga + "=" + ov, g1)
    same("d-floor-15", "password:" + nl + "ABCDEFGHIJK_KEY" + "=" + val,
         "password:" + nl + "ABCDEFGHIJK_KEY" + "=" + ec, {"env-credential": 1})
    for word in ["password", "passwd", "passphrase", "secret", "token", "credential", "credentials",
                 "authorization", "cookie", "key"]:
        chg("d-word-" + word, "password:" + nl + "my_long_service_" + word + "=" + val,
            "password:" + nl + ga + "=" + ov, g1)

    # e: guards on the assignment patterns
    same("e-next-line-value", "password:" + nl + val2, "password:" + nl + ga, g1)
    chg("e-value-then-colon", "password:" + nl + val2 + ": next", "password:" + nl + ga + ": " + ov, g1)
    same("e-value-then-line", "password:" + nl + val2 + nl + "PORT=8080", "password:" + nl + ga + nl + "PORT=8080", g1)
    same("e-name-as-value", "password: " + long_name, "password: " + ga, g1)
    same("e-empty-then-plain", "PASSWORD=" + nl + "PORT=8080", "PASSWORD=" + nl + "PORT=8080", {})
    same("e-api-key-next-line", "api_key:" + nl + val, "api_key:" + nl + ga, g1)

    # The groups below mostly go through k(): an anthropic key, a newline,
    # DB_PASSWORD, then rest. The marker takes the name; newrest is what must
    # follow it (left out: rest stays as it is).
    def k(label, rest, newrest=None, limit=False):
        text = ant + nl + "DB_PASSWORD" + rest
        if newrest is None:
            same(label, text, ma + rest, a1, limit)
        else:
            chg(label, text, ma + newrest, a1, limit)

    # q: quoted values run to the SAME quote, a backslash or the line end
    k("q-double", '="' + val + '"', '="' + ov + '"')
    k("q-single", "='" + val + "'", "='" + ov + "'")
    k("q-words", '="correct horse battery"', '="' + ov + '"')
    k("q-escaped-quotes", '=\\"' + val + '\\"', '=\\"' + ov + '\\"')
    k("q-unclosed", '="' + val + nl + "PORT=8080", '="' + ov + nl + "PORT=8080")
    k("q-unclosed-crlf", '="' + val + "\r\n" + "PORT=8080", '="' + ov + "\r\n" + "PORT=8080")
    k("q-apostrophe-inside", '="it\'s ' + val + '"', '="' + ov + '"')
    k("q-double-inside-single", "='say \"" + val + "\" now'", "='" + ov + "'")
    k("q-backslash-inside", '="Zq9Zq9\\Zq9Zq9Zq9"', '="' + ov + '\\Zq9Zq9Zq9"', limit=True)
    k("q-placeholder", '="${DB_PASS}"')
    k("q-empty", '=""')
    k("q-colon-single", ": '" + val + "'", ": '" + ov + "'")

    # w: the allowlist (placeholders and paths pass; a near miss does not)
    for label, value in [("env-braces", "${DB_PASS}"), ("env-plain", "$DB_PASS"),
                         ("placeholder", "<your-password-here>"), ("x8", "xxxxxxxx"), ("star4", "****"),
                         ("path2", "/run/secrets")]:
        k("w-" + label, "=" + value)
    for label, value in [("x7", "xxxxxxx"), ("star3", "***"), ("path1", "/secrets")]:
        k("w-" + label, "=" + value, "=" + ov)

    # j: a marker that is a JSON KEY is not a name: a quote sits before the sign
    same("j-marker-is-key", '{"' + ant + '": "' + val + '"}', '{"' + ma + '": "' + val + '"}', a1, limit=True)
    same("j-pair", '{"k": "' + ant + '", "DB_PASSWORD": "' + val + '"}',
         '{"k": "' + ma + '", "DB_PASSWORD": "' + m("credential-field") + '"}', {"anthropic": 1, "credential-field": 1})

    # p: the price. Text right after a marker and a sign goes even when it is
    # no secret. bearer-token must still see its own "Bearer" first.
    chg("p-port", ant + nl + "PORT=8080", ma + "=" + ov, a1)
    chg("p-prose-colon", ant + ": see below", ma + ": " + ov + " below", a1)
    chg("p-prose-eq", "the key " + ant + " = revoked today", "the key " + ma + " = " + ov + " today", a1)
    chg("p-bearer-after-sign", ant + ": Bearer " + "Qw8" * 10, ma + ": " + ov + " " + m("bearer-token"),
        {"anthropic": 1, "bearer-token": 1})

    # n: the edges of the rule
    k("n-space-eq-space", " = " + val, " = " + ov)
    k("n-tabs", "\t=\t" + val, "\t=\t" + ov)
    k("n-eq-eq", "==" + val, "=" + ov)
    k("n-value-holds-eq", "=" + val + "=" + val2, "=" + ov)
    k("n-value-holds-colon", "=" + val + ":" + val2, "=" + ov)
    same("n-underline-next-line", ant + nl + "=======" + nl + "notes", ma + nl + "=======" + nl + "notes", a1)
    same("n-sign-then-line-end", ghp[:20] + nl + ghp[20:] + "=" + nl + "PORT=8080", gh + "=" + nl + "PORT=8080", gh1)
    k("n-semicolon", ";" + val, limit=True)
    k("n-backslash", "=Zq9Zq9\\Zq9Zq9Zq9", "=" + ov + "\\Zq9Zq9Zq9", limit=True)
    k("n-quote-mid", '=Zq9Zq9"Zq9Zq9Zq9', "=" + ov + '"Zq9Zq9Zq9', limit=True)
    chg("n-second-value", ant + nl + "PASSWORD: " + val + ": " + val2, ma + ": " + ov + " " + val2, a1, limit=True)

    # s: markers already in the text (a second scrub of stored text), and the
    # rule's own marker, which does not set it off
    st = m("stripe")
    same("s-own-marker", ov + "=" + val, ov + "=" + val, {}, limit=True)
    same("s-own-marker-colon", ov + ": " + val, ov + ": " + val, {}, limit=True)
    chg("s-stored-marker", gh + "=" + val, gh + "=" + ov, {})
    chg("s-stored-marker-two", gh + "=" + val + nl + st + ": " + val2, gh + "=" + ov + nl + st + ": " + ov, {}, n=2)
    same("s-marker-then-marker", gh + "=" + st, gh + "=" + st, {})
    same("s-marker-then-own", gh + " = " + ov, gh + " = " + ov, {})
    same("s-marker-marker-tail", gh + "=" + st + val, gh + "=" + st + val, {}, limit=True)
    same("s-marker-quoted-marker", gh + '="' + st + " " + val + '"', gh + '="' + st + " " + val + '"', {}, limit=True)
    chg("s-kind-40", m("k" * 40) + "=" + val, m("k" * 40) + "=" + ov, {})
    same("s-kind-41", m("k" * 41) + "=" + val, m("k" * 41) + "=" + val, {}, limit=True)
    for label, text in [("no-kind", "[REDACTED]=" + val), ("space-in-kind", "[REDACTED: github]=" + val),
                        ("no-bracket", "REDACTED:github]=" + val), ("line-before-sign", gh + nl + "=" + val),
                        ("line-after-sign", gh + "=" + nl + val), ("crlf-after-sign", gh + "=\r\n" + val)]:
        same("s-" + label, text, text, {}, limit=True)
    return rows


_OV_ROWS = _OV_build_rows()


@pytest.mark.parametrize("text,out,counts", [
    pytest.param(text, out, counts, id=label) for label, text, out, counts, _limit in _OV_ROWS])
def test_orphan_value_row(text, out, counts):
    assert redact_text(text) == (out, counts)


@pytest.mark.parametrize("text", [
    pytest.param(text, id=label) for label, text, _out, _counts, _limit in _OV_ROWS])
def test_orphan_value_second_pass(text):
    out = redact_text(text)[0]
    assert redact_text(out) == (out, {})


# The whole rule: SECRET_PATTERNS run until they change nothing, THEN the
# orphan-value pattern, and both again. 8 changing passes of either are
# allowed; text still changing after them fails CLOSED: one marker replaces
# ALL of it. Most rows here are nests of connection URLs (each pass frees the
# next level), URLs with a key inside, and wrapped keys.
# ── Orphan values, part two: the cap, nests, URLs, wrapped keys ──

_OV2_CAP = _OV_marker("unsettled")


def _OV2_nest(n, core="s3cretpw", name="PASSWORD", q='"'):
    """n levels around one URL password; the patterns free one level per pass."""
    t = "db://u:\\" + core + "@"
    for _ in range(n):
        t = "db://u:\\" + name + "=" + q + t + " /h" + q + "@"
    return t


def _OV2_urls(q, j, key, mk, cred, v):
    """URLs that hold a key or a password: (name, text, clean, hidden, shown).
    q = the quote, j = what joins two values, mk = the marker of key, v = five
    planted values. Several names use neither q nor j: the same text under
    each label, kept so the grid is whole."""
    sch, at, path, end = "postgres://", "@dbhost", "/app", "@dbhost/app"
    u, ca, ov = _OV_marker("url-credential"), _OV_marker("credential-assignment"), _OV_marker("orphan-value")
    cut = "[REDACTED:" + u       # the URL pattern cut the key's marker in half: see test_ov2_broken_markers
    rows = [
        ("u1", sch + "user:" + v[0] + at + "/path", sch + "user:" + u + at + "/path", v[:1], []),
        ("u2", sch + key + "=" + q + v[0] + j + v[1] + q + end, sch + cut + end, v[:2], []),
    ]
    # u3: a value that ends at a stray quote or backslash. With a space in it
    # the second word stays: LIMIT, settled master shows both words.
    for name, stop in [("u3-quote", '"'), ("u3-bs", "\\")]:
        text = sch + key + "=" + v[0] + j + v[1] + stop + end
        if j == " ":
            rows.append((name, text, sch + mk + "=" + ov + " " + v[1] + stop + end, v[:1], v[1:2]))
        else:
            rows.append((name, text, sch + cut + end, v[:2], []))
    # LIMITS, settled master shows the same pieces: u7 "sig" is no credential
    # name; u8A and u8C the text after the closing quote; u8J what follows the
    # first @, where the URL's password ends.
    return rows + [
        ("u4", sch + "user:" + key + "=" + q + v[0] + j + v[1] + q + end, sch + "user:" + u + end, v[:2], []),
        ("u5", sch + key + "=" + v[0] + end, sch + cut + end, v[:1], []),
        ("u5-user", sch + "user:" + key + "=" + v[0] + end, sch + "user:" + u + end, v[:1], []),
        ("u6", cred + "=" + q + sch + "user:" + v[0] + end + q, cred + "=" + q + ca + q, v[:1], []),
        ("u7", sch + "dbhost/path?token=" + v[0] + "&sig=" + v[1],
         sch + "dbhost/path?token=" + ca + "&sig=" + v[1], v[:1], v[1:2]),
        ("u8A", cred + '="id ' + v[0] + " " + sch + "user:" + v[1] + "\\" + v[2] + at + " " + key + "='" + v[3]
         + '"' + v[4] + "'", cred + '="' + ca + '"' + v[4] + "'", v[:4], v[4:]),
        ("u8B", key + "=" + cred + '="id ' + v[0] + " " + sch + "user:" + v[1] + "\\" + v[2] + at + '"',
         mk + "=" + ov + '"' + ca + '"', v[:3], []),
        ("u8C-nourl", cred + "='id " + v[0] + ' {"token": "' + v[1] + "\\" + v[2] + '"} ' + key + '="' + v[3]
         + "'" + v[4] + '"', cred + "='" + ca + "'" + v[4] + '"', v[:4], v[4:]),
        ("u8D", sch + key + ":" + q + v[0] + j + v[1] + q + end, sch + cut + end, v[:2], []),
        ("u8E", sch + "user-" + key + "=" + q + v[0] + j + v[1] + q + end, sch + "user-" + cut + end, v[:2], []),
        ("u8F", sch + cred + "=" + v[0] + "=" + q + v[1] + j + v[2] + q + end,
         sch + cred + "=" + cut + end, v[:3], []),
        ("u8G", sch + key + "=" + q + v[0] + j + v[1] + q + "," + v[2] + end, sch + cut + end, v[:3], []),
        ("u8H", key + "\n" + "S3X://user:" + v[0] + end, mk + ":" + ov, v[:1], []),
        ("u8J", sch + key + "=" + q + v[0] + "@" + v[1] + "/" + v[2] + q + end,
         sch + cut + "@" + v[1] + "/" + v[2] + q + end, v[:1], v[1:3]),
    ]


def _OV2_build_rows():
    """The rows: (label, text, clean text, capped, hidden pieces, shown pieces)."""
    nl, m, nest = "\n", _OV_marker, _OV2_nest
    body = "aB3x" * 12
    key, ghp = "sk-" + "proj-" + body, "ghp_" + body[:36]
    ant = "sk-ant-" + "api03-" + ("Ab1_Cd2-" * 20)[:93] + "AA"
    pw = "s3cretpw"                           # the password in the middle of a nest
    vals = ["Zq9" * 10, "Kp7Lm2" * 4, "hunter2" * 3, "Mn2Bv3" * 4, "Tr5Yu6" * 4]   # none is a part of another
    p1, p3 = vals[0], vals[1]
    gh, st, sl = m("github"), m("stripe"), m("slack")
    ca, ov = m("credential-assignment"), m("orphan-value")
    settled = "db://u:" + m("url-credential") + "@"
    rows = []

    def row(label, text, clean, hidden=(), shown=()):
        rows.append((label, text, clean, False, list(hidden), list(shown)))

    def cap(label, text, hidden=()):
        rows.append((label, text, _OV2_CAP, True, list(hidden), []))

    # N, NO, PN: the nest alone, inside a quoted password with a second secret
    # behind it, and inside a quoted password. Master settles N-07, NO-06 and
    # PN-06 in exactly 8 passes: the deepest that are not capped.
    # NO shows its last value, after the closing quote: LIMIT, settled master too.
    for n in [*range(4, 12), 20, 70]:
        no_text = 'PASSWORD="id ' + p1 + " " + nest(n) + " " + key + "='x\"" + p3 + "'"
        pn_text = 'PASSWORD="id ' + p1 + " " + nest(n) + '"'
        if n <= 7:
            row("N-%02d" % n, nest(n), settled, [pw])
        else:
            cap("N-%02d" % n, nest(n), [pw])
        if n <= 6:
            row("NO-%02d" % n, no_text, 'PASSWORD="' + ca + '"' + p3 + "'", [p1, pw], [p3])
            row("PN-%02d" % n, pn_text, 'PASSWORD="' + ca + '"', [p1, pw])
        else:
            cap("NO-%02d" % n, no_text, [p1, pw, p3])
            cap("PN-%02d" % n, pn_text, [p1, pw])

    # chain: n orphans, each found only after the one before it is gone, so
    # one orphan step per link. 8 links are the most that are not capped.
    def chain(n):
        return ghp + ("=hf_x ab1 cd2 ef3 " + ghp[:20] + " " + ghp[20:]) * (n - 1) + "=" + p1

    for n in (1, 2, 6, 7, 8):
        row("chain-%02d" % n, chain(n), " ab1 cd2 ef3 ".join([gh + "=" + ov] * n), [p1])
    for n in (9, 10):
        cap("chain-%02d" % n, chain(n), [p1])

    # rounds: a nest with a key for a name. NOT capped at any depth: a quoted
    # value ends at a backslash, so the orphan step takes all levels at once.
    for n in (1, 3, 7, 8, 9, 12):
        row("rounds-%02d" % n, nest(n, name=ghp), settled + ' /h"@' * (n - 1), [pw])

    # cap: the marker that replaced a whole text. Alone it comes back as it is;
    # before a sign it is a marker like any other. One capped nest takes the
    # plain lines around it too.
    brief = "all fine today\n" * 20
    row("cap-lone", _OV2_CAP, _OV2_CAP)
    row("cap-eq-value", _OV2_CAP + "=" + p1, _OV2_CAP + "=" + ov, [p1])
    row("cap-colon-value", _OV2_CAP + ": " + p1, _OV2_CAP + ": " + ov, [p1])
    cap("cap-word-planted", nest(9, "unsettled"))
    cap("cap-in-brief", brief + nest(9), [pw])
    row("edge-in-brief", brief + nest(7), brief + settled, [pw])

    # url: three quotes x two joins, then once with another key and name
    for qn, q in [("dq", '"'), ("sq", "'"), ("eq", '\\"')]:
        for jn, j in [("slash", "/"), ("space", " ")]:
            for name, *rest in _OV2_urls(q, j, ghp, gh, "DB_PASSWORD", vals):
                row("url-%s-%s-%s" % (name, qn, jn), *rest)
    for name, *rest in _OV2_urls('"', "/", key, m("openai"), "my_service_client_secret", vals):
        row("url-%s-skproj" % name, *rest)

    # wk: a wrapped key (its halves are planted), alone and after another key,
    # whose own scan runs over it in the first pass
    sk = "sk_" + "live_" + "Qw8Er7Ty6Ui5Op4As3Df2Gh1"
    xo = "xoxb-" + "1234567890-" + "Zx1Cv2Bn3Mq4Wl5Kj6Hg7Fd8"
    g2 = "ghp_" + "Lk9Jh8Gf7Ds6Aq5Pw4Oe3Ir2Ut1Yz0Xc9Vb8"
    h, t = sk[:23], sk[23:]
    wk, xo12 = h + nl + t, xo[:12] + nl + xo[12:]
    row("wk-alone", wk, st, [h, t])
    row("wk-after-gh", g2 + nl + wk, gh + nl + st, [h, t])
    row("wk-after-gh-notes", g2 + nl + nl + "notes" + nl + wk, gh + nl + nl + "notes" + nl + st, [h, t])
    row("wk-after-wrapped-slack", xo12 + nl + wk, sl + nl + st, [h, t, xo[12:]])
    row("wk-after-ant-spaces", ant + " " + h + " " + t, m("anthropic"), [h, t])
    row("wk-assigned", "A=" + g2 + nl + "B=" + wk, "A=" + gh + "=" + st, [h, t])
    row("wk-after-gh-crlf", g2 + "\r\n" + h + "\r\n" + t, gh + "\r\n" + st, [h, t])
    row("wk-two-after-gh", g2 + nl + wk + nl + xo12, gh + nl + st + nl + sl, [h, t, xo[12:]])
    row("wk-slack-alone-cut20", xo[:20] + nl + xo[20:], sl, [xo[20:]])
    # wk-limit: a wrapped Slack token after a wrapped key. Its HEAD already
    # reads as a token and goes alone. That left its TAIL shown for good: a
    # LIMIT of v4.29.3. The tail's place is noted in the input now, so it goes too.
    for cut in (18, 20, 30):
        row("wk-limit-slack-tail-cut%d" % cut, wk + nl + xo[:cut] + nl + xo[cut:],
            st + nl + sl + nl + sl, [h, t, xo[cut:]])
    row("wk-limit-slack-tail-after-gh", g2 + nl + wk + nl + xo[:20] + nl + xo[20:],
        gh + nl + st + nl + sl + nl + sl, [h, t, xo[20:]])

    # al: values the allowlist knows (placeholders, paths) are LEFT, by ruling;
    # the near misses go. In al-key the name survives the key before it: there
    # the assignment patterns do the work, not the orphan step.
    for name, v, left in [("path2", "/run/secrets/db_password", True), ("env-braces", "${DB_PASS}", True),
                          ("placeholder", "<your-token-here>", True), ("x8", "xxxxxxxx", True),
                          ("path1", "/secrets", False), ("x7", "xxxxxxx", False),
                          ("tilde-path", "~/.ssh/id_ed25519", False), ("word", "changeme", False)]:
        pieces = ([], [v]) if left else ([v], [])
        row("al-" + name, gh + "=" + v, gh + "=" + (v if left else ov), *pieces)
        row("al-q-" + name, gh + '="' + v + '"', gh + '="' + (v if left else ov) + '"', *pieces)
        row("al-key-" + name, ghp + nl + "DB_PASSWORD=" + v, gh + nl + "DB_PASSWORD=" + (v if left else ca), *pieces)

    # bm: a key as the user of a URL, whose marker the URL pattern cuts in half
    cut = "[REDACTED:" + m("url-credential")
    row("bm-url", "db://" + key + "@h", "db://" + cut + "@h")
    row("bm-url-value", "db://" + key + '="' + p1 + "/" + p3 + '"@h', "db://" + cut + "@h", [p1, p3])
    row("bm-two", "db://" + key + "@h redis://" + ghp + "@h2", "db://" + cut + "@h redis://" + cut + "@h2")

    # x: the nest that opens late. A slash in the orphan value blocks the URL
    # pattern, so master settles in one pass and shows the value; the orphan
    # step takes it, and only then does step 1 need a pass per level.
    late = ghp + '="' + p1 + "/" + p3 + '"'
    row("x-late-nest-07", nest(7, late), settled, [p1, p3])
    cap("x-late-nest-08", nest(8, late), [p1, p3])
    cap("x-late-nest-10", nest(10, late), [p1, p3])
    # the budget is per text and per loop: side by side nothing adds up
    row("x-two-nests-07", nest(7) + nl + nest(7), settled + nl + settled, [pw])
    row("x-chain-08-nest-07", chain(8) + nl + nest(7),
        " ab1 cd2 ef3 ".join([gh + "=" + ov] * 8) + nl + settled, [p1, pw])
    # the nest's edge does not hang on the quote or on the name
    row("x-single-quote-nest-07", nest(7, q="'"), settled, [pw])
    cap("x-single-quote-nest-08", nest(8, q="'"), [pw])
    row("x-token-nest-07", nest(7, name="API_TOKEN"), settled, [pw])
    cap("x-token-nest-08", nest(8, name="API_TOKEN"), [pw])
    return rows


_OV2_ROWS = _OV2_build_rows()


@pytest.mark.parametrize("text,clean", [
    pytest.param(text, clean, id=label) for label, text, clean, _capped, _hidden, _shown in _OV2_ROWS])
def test_ov2_text(text, clean):
    assert redact_text(text)[0] == clean


# Only the 'unsettled' count is pinned in these rows. The other counts add up
# over the passes, and whether they should is open for the code order.
@pytest.mark.parametrize("text,capped", [
    pytest.param(text, capped, id=label) for label, text, _clean, capped, _hidden, _shown in _OV2_ROWS])
def test_ov2_cap(text, capped):
    out, counts = redact_text(text)
    # the lone marker as INPUT is the marker, but nothing was capped
    assert (out == _OV2_CAP) == (capped or text == _OV2_CAP)
    assert counts.get("unsettled", 0) == (1 if capped else 0)


def _OV2_calls_two_and_three(text):
    out = redact_text(text)[0]
    second = redact_text(out)
    assert second == (out, {})
    assert redact_text(second[0]) == (out, {})


@pytest.mark.parametrize("text", [pytest.param(r[1], id=r[0]) for r in _OV2_ROWS])
def test_ov2_calls_two_and_three(text):
    _OV2_calls_two_and_three(text)


@pytest.mark.parametrize("text", [pytest.param(r[1], id=r[0]) for r in _OV_ROWS])
def test_ov2_old_rows_calls_two_and_three(text):
    _OV2_calls_two_and_three(text)


@pytest.mark.parametrize("text,hidden,shown", [
    pytest.param(text, hidden, shown, id=label) for label, text, _clean, _capped, hidden, shown in _OV2_ROWS])
def test_ov2_pieces(text, hidden, shown):
    out = redact_text(text)[0]
    assert [p for p in hidden if p in out] == []
    assert [p for p in shown if p not in out] == []


def test_ov2_broken_markers():
    """The old code's own defect: the URL pattern cuts a marker in half. Nothing
    is shown by it. The number is pinned so that a change is seen."""
    broken = sum(redact_text(r[1])[0].count("[REDACTED:[REDACTED:") for r in _OV2_ROWS)
    assert broken == 61


# ── Wrapped keys, by PLACE. A key wrapped over lines that starts inside another
# key's loose match is never offered to the split-key step, so all or part of it
# stayed. redact_text now notes the place of every run of every wrapped key in
# the input, moves the places along with each replacement, and hides what still
# stands there when the loops have settled. It looks for wrapped keys in the
# settled text too. After a hide the loops run again. Made-up values only.
# No count is pinned in these rows.
_WK3_B1 = "Qw8Er7Ty6Ui5Op4As3Df2Gh1Jk0Lz9Xc8Vb7Nm6Qa5Ws4Ed3"
_WK3_B2 = "Zx1Cv2Bn3Mq4Wl5Kj6Hg7Fd8Sa9Po0Iu1Yt2Re3Wq4Mn5Bv6"
_WK3_B3 = "Lk9Jh8Gf7Ds6Aq5Pw4Oe3Ir2Ut1Yz0Xc9Vb8Nm7Qa6Ws5Ed4"
_WK3_B4 = "Tg5Yh6Uj7Ik8Ol9Pq0Az1Sx2Dc3Fv4Gb5Hn6Jm7Ku8Li9Mo0"
_WK3_B5 = "Rf4Tg3Yh2Uj1Ik0Ol9Pa8Zs7Xd6Cf5Vg4Bh3Nj2Mk1Ql0Wp9"


def _WK3_build_rows():
    """The rows: (label, text, clean text, hidden pieces, shown pieces)."""
    nl, m = "\n", _OV_marker
    b1, b2, b3, b4, b5 = _WK3_B1, _WK3_B2, _WK3_B3, _WK3_B4, _WK3_B5
    v1, v2, v3, pw = "Zq9" * 10, "Kp7Lm2" * 4, "hunter2" * 3, "s3cretpw"
    an, gh, hf, npm = m("anthropic"), m("github"), m("huggingface"), m("npm")
    oa, sl, st, ts = m("openai"), m("slack"), m("stripe"), m("tailscale")
    ca, env = m("credential-assignment"), m("env-credential")
    ga, ov = m("generic-assignment"), m("orphan-value")
    g2 = "ghp_" + b3[:36]
    ant = "sk-ant-" + "api03-" + ("Ab1_Cd2-" * 20)[:93] + "AA"
    rows = []

    def row(label, text, clean, hidden=(), shown=()):
        rows.append((label, text, clean, list(hidden), list(shown)))

    # pp: a vendor prefix in prose, short runs with a digit, then a wrapped key.
    # The loose match joins prefix + runs + the key's HEAD; the tail must go too.
    k = "hf_" + b4[:34]
    hh, ht = k[:14], k[14:]
    row("pp-4runs-wrapped", "sk-ant- a1 b2 c3 " + hh + nl + ht, an + nl + hf, [hh, ht])
    row("pp-4runs-wrapped-3pieces", "sk-ant- a1 b2 c3 " + hh + nl + ht[:9] + nl + ht[9:],
        an + nl + hf + nl + hf, [hh, ht[:9], ht[9:]])
    row("pp-3runs-wrapped", "sk-ant- a1 b2 " + hh + nl + ht, an, [hh, ht])
    row("pp-wrapped-alone", hh + nl + ht, hf, [hh, ht])

    # nm: a NAME=value line behind a wrapped key. A scan that makes a bigger join
    # takes the NAME, and the value is then out of reach of the patterns.
    xs, xt = "xoxb-" + "1234567890-" + b2[:12], b2[12:24]
    row("nm-slack-tail-then-password",
        "hf_" + b5[:34] + nl + xs + nl + "  " + xt + "\r\n" + "PASSWORD=" + nl + nl + v1,
        hf + nl + sl + nl + "  " + sl + "\r\n" + sl + "=" + nl + nl + ga, [xs, xt, v1])
    h1, t1 = "hf_" + b4[:10], b4[10:34]
    h2, t2 = "tskey-" + "auth-" + b1[:4], b1[4:14] + "SECRET"
    row("nm-tailscale-secret-name",
        "export" + nl + h1 + nl + "  " + t1 + nl + "\t" + h2 + " " + t2 + "=SHOPIFY_ADMIN_API_KEY = " + pw,
        "export" + nl + hf + nl + "\t" + ts + "=" + ca + " = " + ov, [h1, t1, t2, pw])
    a_h, a_t = "hf_" + b4[:8], b4[8:26] + "Password"
    b_h, b_t = "tskey-" + "auth-" + b1[:4], b1[4:17] + "key"
    c_h, c_t = "xoxb-" + "123", "4567890-" + b2[:21] + "KEY"
    gh_h, gh_t = "ghp_" + b3[:26], b3[26:36]
    row("nm-three-wrapped-then-api-key",
        a_h + nl + a_t + nl + b_h + nl + b_t + nl + c_h + nl + "  " + c_t + nl + "\t"
        + "API_KEY = " + v2 + "=x" + nl + gh_h + " " + gh_t,
        hf + nl + ts + nl + "\tAPI_KEY = " + ga + "=" + ov + nl + gh, [a_t, b_t, c_t, v2, gh_h, gh_t])
    d_h, d_t = "ghp_" + b3[:4], b3[4:30] + "cookie"
    e_h, e_t = "ghp_" + b5[:28], b5[28:31] + "Token"
    row("nm-password-empty-then-passphrase",
        d_h + " " + d_t + nl + "\t" + e_h + nl + "  " + e_t + nl + "\t" + "PASSWORD=" + nl + "\t"
        + "MASTER_PASSPHRASE_VALUE_X=" + v1 + nl + nl + "password = " + v2,
        gh + nl + "\t" + gh + "=" + nl + "\t" + ga + "=" + ov + nl + nl + "password = " + ga, [d_t, e_h, e_t, v1, v2])
    ak = ant[:-6] + "SECRET"
    an_h, an_t = ak[:89], ak[89:]
    f_h, f_t = "hf_" + b4[:20], b4[20:34]
    n_h, n_t = "npm_" + b1[:11], b1[11:36]
    row("nm-npm-tail-assigned",
        "xoxb-" + "1234567890-" + b2[:24] + nl + an_h + nl + "  " + an_t + "\r\n" + f_h + nl + "  " + f_t + nl + "\t"
        + n_h + " " + n_t + "=x" + nl + "SECRET: " + v3,
        sl + nl + an + nl + "  " + an + "\r\n" + hf + nl + "\t" + npm + "=" + ov + nl + "SECRET: " + env,
        [an_t, f_h, f_t, n_h, n_t, v3])

    # rp: a wrapped key behind a literal backslash-n. The n is a word character,
    # so the scan sees no key there. Shown = the release's own LIMIT. In the first
    # row the pieces stand twice; only the text test says which copy is shown.
    esc, r_h, r_t = "\\n", g2[:25], g2[25:]
    row("rp-limit-repeat-behind-escape", r_h + nl + r_t + nl + "notes: ok" + esc + r_h + esc + r_t,
        gh + nl + "notes: ok" + esc + r_h + esc + r_t, [], [r_h, r_t])
    row("rp-first-behind-escape", "notes: ok" + esc + r_h + esc + r_t,
        "notes: ok" + esc + r_h + esc + r_t, [], [r_h, r_t])

    # rr: a NAME right behind a key is a later run of that key, so its place is
    # hidden too. Its value is then bare: only the loops' second run hides it.
    sp = "sk-" + "proj-" + b1[:48]
    row("rr-name-swept-then-value", g2 + " " + sp + " SECRET: " + pw + nl + "  PASSWORD=",
        gh + " " + oa + " " + oa + ": " + ov + nl + "  PASSWORD=", [pw])
    row("rr-name-swept-then-value-ctl", sp + " SECRET: " + pw + nl + "  PASSWORD=",
        oa + ": " + ov + nl + "  PASSWORD=", [pw])

    # ch: PORT right behind the key counts as that key's later run and goes there.
    # The PORT= lines below stand behind no key: every one of them stays, as in
    # v4.29.3. The values are shown on purpose, in the ctl rows too (controls: no
    # key, another name).
    cv = [b4[i:i + 10] + "%02d" % i for i in range(9)]
    for n in (1, 2, 8, 9):
        row("ch-chain-%d" % n, g2 + " PORT=8080" + "".join(nl + "PORT=" + v for v in cv[:n]),
            gh + "=" + ov + "".join(nl + "PORT=" + v for v in cv[:n]), [], cv[:n])
    same = "x PORT=8080" + nl + "PORT=" + cv[0] + nl + "PORT=" + cv[1]
    row("ch-chain-ctl-no-key", same, same, [], cv[:2])
    row("ch-chain-ctl-other-name", g2 + " PORT=8080" + nl + "HOST=" + cv[0] + nl + "PORT=" + cv[1],
        gh + "=" + ov + nl + "HOST=" + cv[0] + nl + "PORT=" + cv[1], [], cv[:2])

    # lr: LIMIT. A run is read by its first 256 characters: those are hidden,
    # the rest of a longer run is shown.
    sk, xo = "sk_" + "live_" + b1[:24], "xoxb-" + "1234567890-" + b2[:24]
    long_tail = "".join("%03d" % i + b4[i:i + 7] for i in range(30))
    row("lr-limit-tail-run-300", sk[:23] + nl + sk[23:] + nl + xo[:20] + nl + long_tail,
        st + nl + sl + nl + sl + long_tail[256:], [sk[:23], sk[23:], long_tail[:256]], [long_tail[256:]])

    # x-wrapped: the bare prefix's loose match ends on the wrapped key's head and
    # joins to nothing, so the patterns never take the key. Trial p9 hid a run only
    # behind a marker and showed the whole key. Same text as bp-wrapped-behind-bare.
    w = "ghp_" + b5[:36]
    head, tail, bare = w[:20], w[20:], "hf_x ab1 cd2 ef3 "
    two = bare + gh + " " + gh
    row("x-wrapped-behind-bare-prefix", bare + head + " " + tail, two, [head, tail])
    # x-prose-ctl: a lowercase word behind a key is never a run of it.
    row("x-prose-ctl-lowercase",
        g2 + " then restart." + nl + "PASSWORD=" + v3 + nl + "then check the log.",
        gh + " then restart." + nl + "PASSWORD=" + ga + nl + "then check the log.", [v3], ["then check"])

    # bp: a bare prefix and three short runs in front of a wrapped key: the patterns
    # hide nothing of it. In the second row the tail ends in a NAME with a value.
    row("bp-wrapped-behind-bare", bare + head + " " + tail, two, [head, tail])
    row("bp-tail-ends-in-a-name", bare + head + " " + tail[:10] + "SECRET=" + pw,
        two + "=" + ca, [head, tail[:10], pw])

    # cy: a replacement in front of a noted place changes the length of the text, so
    # the place must move: one row per kind of replacement. The words behind the key
    # stay. A value's marker is LONGER than the value: there only the text test sees
    # a place that did not move.
    far, far_clean = " . " + bare + head + " " + tail + " . Then done", " . " + two + " . Then done"
    n16, n20 = "npm_" + b1[:16], b1[16:36]
    row("cy-after-split-key", n16 + nl + n20 + far, npm + far_clean, [head, tail], ["Then done"])
    row("cy-after-whole-key", g2 + far, gh + far_clean, [head, tail], ["Then done"])
    row("cy-after-value", "PASSWORD=" + v3 + far, "PASSWORD=" + ga + far_clean, [head, tail], ["Then done"])
    row("cy-after-nested-split-key", "x sk-ant- q " + n16 + " " + n20 + far,
        "x sk-ant- q " + npm + far_clean, [head, tail], ["Then done"])

    # cl: another key inside a run cuts it; what is left of the run goes too. First
    # row: the noted place is cut. Second row: the run is no key's run until the key
    # inside it is hidden, so it is found in the settled text.
    left, right = "xoxb-" + "1234567890-" + b3[:12], b1[:12]
    row("cl-tail-cut-head-gone", bare + left + nl + right + "-" + "AIza" + "Sy" + b5[:33],
        bare + sl + nl + sl + m("google"), [right])
    row("cl-run-cut-by-a-key", bare + "tskey-auth-" + nl + b1[:20] + "-" + g2,
        bare + ts + nl + ts + gh, [b1[:20]])

    # sf: the tail is glued to a PEM block, so it is a key's run only once the block
    # is hidden: found in the settled text.
    row("sf-freed-by-pem", bare + head + nl + tail + "-----BEGIN " + "PRIVATE KEY-----" + nl
        + "MIIEvQIBADANBgkqhkiG9w0B" + nl,
        bare + gh + nl + gh + m("private-key") + nl, [head, tail])

    # pr: a word, a date or a NAME right behind a key goes with the key THERE. The
    # same text where it stands behind no key stays. Trial p9 hid it by its text,
    # behind any marker, and in pr-call-two a second call changed the result.
    row("pr-word-behind-other-marker",
        g2 + " Then restart." + nl + "PASSWORD=" + v3 + nl + "Then check the log.",
        gh + " restart." + nl + "PASSWORD=" + ga + nl + "Then check the log.", [v3], ["Then check"])
    row("pr-date-behind-other-marker",
        "2026-12-26 10:01 key " + ant + nl + "2026-12-26 10:02 PASSWORD=" + v3 + nl + "2026-12-26 10:03 all fine",
        "2026-12-26 10:01 key " + an + ":" + ov + " PASSWORD=" + ga + nl + "2026-12-26 10:03 all fine",
        [ant, v3], [nl + "2026-12-26 10:03 all fine"])
    row("pr-call-two",
        g2 + " PORT=8080" + nl + "PORT=" + b4[:12] + nl + "PORT=" + b4[12:24] + nl + bare + head + " " + tail + " PORT",
        gh + "=" + ov + nl + "PORT=" + b4[:12] + nl + "PORT=" + b4[12:24] + nl + two + " " + gh,
        [head, tail], [b4[:12], b4[12:24]])

    # nc: links of a wrapped key behind a bare prefix, hung on a NAME behind a key.
    # All are noted in the input and go in one hide, so their number does not count
    # toward the cap. Trial p9 gave the cap marker for both rows.
    for n in (8, 9):
        row("nc-links-%d" % n, g2 + " " + sp + " SECRET" + ("=" + bare + head + " " + tail) * n + "=" + pw,
            gh + " " + oa + " " + oa + ("=" + ov + " ab1 cd2 ef3 " + gh + " " + gh) * n + "=" + ov,
            [head, tail, pw])
    return rows


_WK3_ROWS = _WK3_build_rows()


@pytest.mark.parametrize("text,clean", [
    pytest.param(text, clean, id=label) for label, text, clean, _hidden, _shown in _WK3_ROWS])
def test_wk3_text(text, clean):
    assert redact_text(text)[0] == clean


@pytest.mark.parametrize("text", [pytest.param(r[1], id=r[0]) for r in _WK3_ROWS])
def test_wk3_calls_two_and_three(text):
    out = redact_text(text)[0]
    second = redact_text(out)
    assert second == (out, {})
    assert redact_text(second[0]) == (out, {})


@pytest.mark.parametrize("text,hidden,shown", [
    pytest.param(text, hidden, shown, id=label) for label, text, _clean, hidden, shown in _WK3_ROWS])
def test_wk3_pieces(text, hidden, shown):
    out = redact_text(text)[0]
    assert [p for p in hidden if p in out] == []
    assert [p for p in shown if p not in out] == []


def test_wk3_not_capped():
    """No row comes back as the cap marker, however many lines or links it has."""
    assert [r[0] for r in _WK3_ROWS if redact_text(r[1])[0] == _OV_marker("unsettled")] == []


def test_wk3_blocks_stand_alone():
    """All rows in one text, a line with a dot between them, come out as they do
    one by one. A rule that hides by TEXT breaks this: a word noted in one row is
    then hidden in another."""
    dot = "\n.\n"
    alone = dot.join(redact_text(r[1])[0] for r in _WK3_ROWS)
    assert redact_text(dot.join(r[1] for r in _WK3_ROWS))[0] == alone


def test_wk3_hide_cap_fails_closed(monkeypatch):
    """A finder that never comes back empty: the hides are capped and the whole
    text goes, like the loops' own cap. The finder is faked here."""
    monkeypatch.setattr("agentb.redact._find_places", lambda text: [(0, 1, "github")])
    out, counts = redact_text("plain words")
    assert out == _OV_marker("unsettled")
    assert counts["unsettled"] == 1


def _WK3_distinct(n, before="", between=" "):
    """n DIFFERENT wrapped keys: identical ones hide a quadratic."""
    return between.join(before + "hf_" + "%06d" % i + _WK3_B1[:14] + "\n" + _WK3_B2[:14] + ("%06d" % i)[::-1]
                        for i in range(n))


@pytest.mark.parametrize("text", [
    # seconds, measured once, run alone: the by-place rule (trial p10) / v4.29.3
    pytest.param("sk-ant- " * 12000, id="time-bare-prefixes-12000"),   # 0.24 s / 0.09 s
    pytest.param(_WK3_distinct(12000), id="time-distinct-wrapped-12000"),   # 1.33 s / 0.98 s
    pytest.param("ghp_" + _WK3_B3[:36] + " PORT" * 20000, id="time-swept-run-20000"),   # 0.13 s / 0.13 s
    pytest.param(_WK3_distinct(6000, before="hf_x ab1 cd2 ef3 ", between=" . "), id="time-bare-wrapped-6000"),   # 1.04 s / 0.33 s
])
def test_wk3_time(text):
    import time
    t0 = time.monotonic()
    redact_text(text)
    assert time.monotonic() - t0 < 5.0
