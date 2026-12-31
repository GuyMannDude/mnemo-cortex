"""v4.1 secret redaction — pattern coverage + server wiring.

The pattern tests use realistic FAKE key shapes (correct prefix + length,
random bodies). The sk-or-v1 case is the Session-73 regression: the old grep
mask `sk-or-[A-Za-z0-9]{20}` missed the hyphen in `v1-`, leaking two live keys
into a transcript. Every shape here must match the credential it claims to.
"""
from __future__ import annotations

import json
import random
import re
import time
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
    # Linear means: four times the input costs about four times the CPU; quadratic would cost
    # sixteen. The check is that ratio (limit 8), on CPU time, best of three, so a busy machine
    # cannot turn it red the way the old 2.0 s wall-clock limit did (2.03 s and 2.17 s seen).
    # A wide CPU ceiling stays beside it, so a large linear slowdown is still caught.
    # The larger size of each pair is the size the old test used.
    import time

    def cpu(blob):
        best = float("inf")
        for _ in range(3):
            t0 = time.process_time()
            redact_text(blob)
            best = min(best, time.process_time() - t0)
        return best

    for make in (lambda n: "password=a," * (5_000 * n),
                 lambda n: "PASSWORD=" + "ab," * (15_000 * n) + "(",
                 lambda n: "token=" + "a" * 5 + "," * (25_000 * n)):
        small, large = cpu(make(1)), cpu(make(4))
        assert large < 8 * max(small, 0.001), (make(1)[:12], small, large)
        assert large < 10.0, (make(1)[:12], large)   # CPU seconds; about 0.9 when this was written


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
    out, counts = redact_text("plain words password")   # a text with no trigger word returns early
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


# ── A value known only by the words BEFORE it: a flag that names a credential
# (--password X), an Authorization header that is not Bearer, the string before
# it in a list, the name in a name/value record. In text these patterns run last,
# on settled text, so they can only hide more. Made-up values only.
_FV_CA1 = {"credential-assignment": 1}
_FV_V = "Qm7v" + "R2xT" + "k9Lp" + "W4zN" + "b8Hc" + "J3dF"   # 24 characters


def _FV_build_rows():
    """The rows, by group: lists of pytest.param. LIMIT marks a value that stays
    readable: pinned so that a change is seen, not because it is wanted."""
    m = _OV_marker
    V = _FV_V
    W = "Zt5n" + "Y8wK" + "p2Rm" + "V6qX" + "c4Lb" + "G9hD" + "s1Tz8E"     # 30
    P = "Tr4n" + "Q8zW" + "2"                                              # 9
    S8 = "Kx4m" + "P9qT"
    S7, S6, S5, X16, X15 = S8[:7], S8[:6], S8[:5], V[:16], V[:15]
    L15 = "qwert" + "yuiop" + "asdfg"                                      # lowercase only
    L16 = L15 + "h"
    A15 = "AbCdE" + "fGhIj" + "KlMnO"                                      # letters only
    LONG = "a1" * 1050                                                     # 2100
    DQ, SQ, BS, TICK, NL, TAB = '"', "'", "\\", "`", "\n", "\t"
    CA, CF, BT = m("credential-assignment"), m("credential-field"), m("bearer-token")
    G, X, OV, PKM = m("github"), m("x"), m("orphan-value"), m("private-key")
    A, F, AB = "Authorization: ", "tool --db-password ", "tool --authorization Bearer "
    K1, K2 = "ghp_" + V[:14], W + "HOST"      # a wrapped key; its second line ends in a NAME
    PEM = "-----BEGIN " + "PRIVATE KEY-----" + NL + V + W + V + NL + "-----END " + "PRIVATE KEY-----"
    rows = {}

    def q(s, k=DQ):
        return k + s + k

    rows["flag"] = [
        pytest.param("tool " + flag + " " + V + " run", "tool " + flag + " " + CA + " run", id=flag)
        for flag in (
            "--password", "--api-key", "--api_key", "--apikey", "--token", "--auth-token",
            "--access-token", "--secret", "--client-secret", "--passphrase", "--db-password",
            "--PASSWORD", "-token", "-password")
    ]
    rows["flag_shapes"] = [
        pytest.param("mysql --password " + S8 + " -h db", "mysql --password " + CA + " -h db", id="then-flag"),
        pytest.param("mysql --password '" + V + "' -h db", "mysql --password '" + CA + "' -h db",
                     id="single-quoted"),
        pytest.param('mysql --password "' + V + '" -h db', 'mysql --password "' + CA + '" -h db',
                     id="double-quoted"),
        pytest.param("tool --token my-secret-thing run", "tool --token " + CA + " run", id="lowercase-dashes"),
        pytest.param("tool --password correcthorsebattery run", "tool --password " + CA + " run",
                     id="lowercase-19"),
        pytest.param("tool --token " + W, "tool --token " + CA, id="at-end"),
    ]
    rows["flag_spared"] = [
        pytest.param("tool --token-file /home/u/.config/tool/token", id="token-file-home"),
        pytest.param("tool --token-file ./secrets/tok.txt", id="token-file-relative"),
        pytest.param("tool --password-file /run/secrets/db", id="password-file"),
        pytest.param("docker login --password-stdin registry.test", id="password-stdin"),
        pytest.param("tool --password --verbose --output out.json", id="flag-then-flags"),
        pytest.param("tool --token --json", id="flag-then-flag"),
        pytest.param("tool --max-tokens 4096 --model big", id="max-tokens"),
        pytest.param("tool --tokenizer cl100k_base_tokenizer_v2", id="tokenizer"),
        pytest.param("tool --secret-name myapp-prod-database-url", id="secret-name"),
        pytest.param("tool --api-key $OPENAI_API_KEY run", id="env"),
        pytest.param("tool --api-key ${OPENAI_API_KEY} run", id="env-braces"),
        pytest.param("tool --token <your-token-here>", id="placeholder"),
        pytest.param('tool --token "$(cat ~/.config/tool/token)"', id="quoted-cat"),
        pytest.param("tool --token $(pass show tool/token)", id="dollar-paren"),
        pytest.param("tool --token `cat tok`", id="backtick"),
        pytest.param("tool --password /run/secrets/db_password", id="path"),
        pytest.param("gh auth token", id="gh-auth-token"),
        pytest.param("pytest -p no:cacheprovider tests/test_redact.py", id="short-p-plugin"),
        pytest.param("mkdir -p /home/u/projects/thing/build", id="short-p-mkdir"),
        pytest.param("ssh -p 2222 u@host.example.test", id="short-p-port"),
        pytest.param("the --password flag takes the database password as its value", id="prose-takes"),
        pytest.param("--token is required when running outside of CI pipelines", id="prose-required"),
        pytest.param("pass --password option to set it, or use --token instead of it", id="prose-option"),
        pytest.param("tool --cookie-jar /tmp/cookies-for-session.txt", id="cookie-jar"),
        pytest.param("tool --key-file ~/.ssh/id_ed25519 --cert-file ./client.pem", id="key-file"),
        pytest.param("aws s3 cp --sse-kms-key-id alias/my-very-long-key-alias s3://b/k", id="kms-key-id"),
        pytest.param("tool --password [REDACTED:credential-assignment] run", id="already-redacted"),
    ]
    # LIMIT: a short flag cannot be told from a port, a path or a plugin by shape,
    # and in text a short lowercase word after a flag reads as prose.
    rows["flag_limit"] = [
        pytest.param("mysql -u root -p " + V, id="short-p"),
        pytest.param("mysql -u root -p" + V, id="short-p-glued"),
        pytest.param("curl -u admin:" + V + " https://x.test", id="short-u"),
        pytest.param("mysql --password hunter -h db", id="lowercase-word"),
    ]
    rows["flag_quoted"] = [
        pytest.param("mysql --password " + DQ + P + " &3 horse" + DQ + " -h db",
                     "mysql --password " + DQ + CA + DQ + " -h db", id="f5a"),
        pytest.param("mysql --password " + SQ + P + " staple" + SQ + " -h db",
                     "mysql --password " + SQ + CA + SQ + " -h db", id="f5b"),
        pytest.param("mysql --password " + DQ + "correct horse " + P + DQ + " -h db",
                     "mysql --password " + DQ + CA + DQ + " -h db", id="f5c"),
        pytest.param("mysql --password " + BS + DQ + V + BS + DQ + " -h db",
                     "mysql --password " + BS + DQ + CA + BS + DQ + " -h db", id="f5d"),
        pytest.param("mysql --password " + BS + DQ + P + " two words" + BS + DQ + " -h db",
                     "mysql --password " + BS + DQ + CA + BS + DQ + " -h db", id="f5e"),
        pytest.param(json.dumps({"command": "mysql --password " + DQ + V + DQ + " -h db"}),
                     json.dumps({"command": "mysql --password " + DQ + CA + DQ + " -h db"}), id="f5f"),
        pytest.param("tool --token " + DQ + "ab cd1" + DQ + " run",
                     "tool --token " + DQ + CA + DQ + " run", id="f5g"),
        pytest.param("tool --password " + DQ + "it" + SQ + "s " + P + DQ + " run",
                     "tool --password " + DQ + CA + DQ + " run", id="f5h"),
        pytest.param("tool --password " + DQ + V, "tool --password " + DQ + CA, id="f5j"),
        pytest.param("tool --password " + SQ + "a" + DQ + "b " + P + SQ + " run",
                     "tool --password " + SQ + CA + SQ + " run", id="f5k"),
    ]
    rows["flag_quoted_spared"] = [
        pytest.param("tool --token " + DQ + "ab c1" + DQ + " run", id="f6a"),
        pytest.param("tool --password " + DQ + "$(pass show db/main)" + DQ + " --host db", id="f6b"),
        pytest.param("tool --token " + DQ + "$TOKEN" + DQ + " run", id="f6c"),
        pytest.param("tool --token " + DQ + "${API_TOKEN}" + DQ + " run", id="f6d"),
        pytest.param("tool --token " + DQ + "<your token here>" + DQ + " run", id="f6e"),
        pytest.param("tool --password " + DQ + DQ + " --verbose", id="f6f"),
        pytest.param("set --password " + DQ + "changeme" + DQ + " in the config", id="f6g"),
        pytest.param("tool --password " + DQ + CA + DQ + " run", id="f6h"),
        pytest.param("tool --password " + DQ + "ab cd", id="f6i"),
        pytest.param("tool --token " + BS + DQ + "ab c1" + BS + DQ + " run", id="f6j"),
        pytest.param("tool --token " + DQ + TICK + "cat tok file" + TICK + DQ + " run", id="f6k"),
        pytest.param("tool --token " + DQ + "--json --verbose" + DQ + " run", id="f6l"),
    ]
    # 6 characters is the floor for a value, 16 for a plain lowercase word, quoted
    # or not. None = unchanged.
    rows["flag_floors"] = [
        pytest.param("tool --token " + S6 + " run", "tool --token " + CA + " run", id="f7a"),
        pytest.param("tool --token " + S5 + " run", None, id="f7b"),
        pytest.param("tool --token " + DQ + S6 + DQ + " run",
                     "tool --token " + DQ + CA + DQ + " run", id="f7c"),
        pytest.param("tool --token " + DQ + S5 + DQ + " run", None, id="f7d"),
        pytest.param("tool --password " + L15 + " run", None, id="f7e"),
        pytest.param("tool --password " + L16 + " run", "tool --password " + CA + " run", id="f7f"),
        pytest.param("tool --password " + DQ + L15 + DQ + " run", None, id="c1"),
        pytest.param("tool --password " + DQ + L16 + DQ + " run",
                     "tool --password " + DQ + CA + DQ + " run", id="c2"),
    ]
    # LIMIT: a colon glued to the flag, and a value after a line continuation.
    rows["flag_shape_limit"] = [
        pytest.param("tool --token: " + V, id="f8a"),
        pytest.param("mysql --password " + BS + NL + "  " + V, id="f8b"),
    ]
    rows["argv_flag"] = [
        pytest.param(argv, argv[:2] + [CA], id=label) for label, argv in [
            ("password", ["mysql", "--password", V]),
            ("api-key", ["tool", "--api-key", W]),
            ("token", ["tool", "--token", W]),
            ("one-dash", ["tool", "-token", W]),
            ("three-characters", ["tool", "--password", "abc"]),
            ("lowercase-word", ["tool", "--password", "hunter"]),
        ]
    ]
    rows["argv_one_string"] = [
        pytest.param(["bash", "-lc", "tool --token " + W], ["bash", "-lc", "tool --token " + CA], id="bare"),
        pytest.param(["bash", "-lc", "mysql --password " + DQ + P + " staple" + DQ + " -h db"],
                     ["bash", "-lc", "mysql --password " + DQ + CA + DQ + " -h db"], id="quoted"),
    ]
    rows["argv_spared"] = [
        pytest.param(["tool", "--token", "--json"], id="flag-then-flag"),
        pytest.param(["tool", "--password", "$DB_PASS"], id="env"),
        pytest.param(["tool", "--password"], id="no-value"),
        pytest.param(["tool", "--token-file", "/home/u/.config/tool/token"], id="token-file"),
        pytest.param(["tool", "--max-tokens", "4096"], id="max-tokens"),
        pytest.param(["tool", "--token", "<your-token>"], id="placeholder"),
        pytest.param(["tool", "--password", ""], id="empty"),
        pytest.param(["tool", "--token", "/run/secrets/tok"], id="path"),
    ]
    rows["argv_pair"] = [
        pytest.param(["--password", V], (["--password", CA], {"credential-assignment": 1}),
                     id="flag-value-pair"),
        pytest.param(["--token", "--json"], (["--token", "--json"], {}), id="flag-then-flag"),
    ]
    rows["list_bearer"] = [
        pytest.param(["curl", "-H", "Authorization: Bearer", W], ["curl", "-H", "Authorization: Bearer", BT],
                     id="in-a-header"),
        pytest.param(["Bearer", W], ["Bearer", BT], id="alone"),
    ]
    rows["list_pair"] = [
        pytest.param(["Authorization", W], ["Authorization", CF], id="authorization"),
        pytest.param(["X-Api-Key", W], ["X-Api-Key", CF], id="x-api-key"),
        pytest.param(["password", S8], ["password", CF], id="password"),
        pytest.param([["X-Api-Key", W], ["Accept", "*/*"]], [["X-Api-Key", CF], ["Accept", "*/*"]],
                     id="pairs-in-a-list"),
    ]
    rows["list_spared"] = [
        pytest.param(["id", "token", "created_at"], id="three-names"),
        pytest.param(["username", "password", "email_address"], id="three-columns"),
        pytest.param(["password", "token"], id="two-names"),
        pytest.param(["token", "$TOKEN"], id="env"),
        pytest.param(["Bearer", "--json"], id="bearer-flag"),
        pytest.param(["Bearer", "<token>"], id="bearer-placeholder"),
        pytest.param(["Accept", "application/json"], id="accept"),
        pytest.param(["Bearer"], id="bearer-alone"),
        pytest.param(["the", "Bearer", "of", "bad", "news"], id="bearer-in-prose"),
        pytest.param(["password", ""], id="empty"),
    ]
    # LIMIT: a header split over argv items.
    rows["list_limit"] = [
        pytest.param(["curl", "-H", "Authorization:", V], V, id="n4a"),
        pytest.param(["curl", "-H", "Authorization: Basic", W], W, id="n4b"),
        pytest.param(["-H", "X-Api-Key", W], W, id="n4c"),
    ]
    rows["header"] = [
        pytest.param("curl -H 'Authorization: Basic " + W + "' https://x.test",
         "curl -H 'Authorization: Basic " + CA + "' https://x.test", id="basic-in-curl"),
        pytest.param("Authorization: Basic " + "dXNl" + "cjpw" + "YXNz", "Authorization: Basic " + CA,
                     id="basic-short"),
        pytest.param("Authorization: Token " + W, "Authorization: Token " + CA, id="token"),
        pytest.param("Authorization: Digest " + W, "Authorization: Digest " + CA, id="digest"),
        pytest.param("Authorization: " + W, "Authorization: " + CA, id="no-scheme"),
        pytest.param("authorization: Basic " + W, "authorization: Basic " + CA, id="lowercase-name"),
        pytest.param(A + V + " followed-by-text", A + CA + " followed-by-text", id="h1a"),
        pytest.param(A + V + " https://x.test/v1", A + CA + " https://x.test/v1", id="h1b"),
        pytest.param(A + V + " HTTP/1.1", A + CA + " HTTP/1.1", id="h1c"),
        pytest.param("authorization: " + W + " X-Request-Id: 12345678",
                     "authorization: " + CA + " X-Request-Id: 12345678", id="h1d"),
        pytest.param("curl -H " + DQ + A + V + " extra-words" + DQ + " https://x.test",
                     "curl -H " + DQ + A + CA + " extra-words" + DQ + " https://x.test", id="h1e"),
        pytest.param(A + X16 + " followed-by-text", A + CA + " followed-by-text", id="h1f"),
    ]
    rows["header_old_kinds"] = [
        pytest.param("Authorization: Bearer " + W, ("Authorization: Bearer " + BT, {"bearer-token": 1}),
                     id="bearer"),
        pytest.param(json.dumps({"Authorization": "Basic " + W}),
         ('{"Authorization": "' + CF + '"}', {"credential-field": 1}), id="json-field"),
    ]
    rows["header_spared"] = [
        pytest.param("Authorization: required for all endpoints", id="prose-required"),
        pytest.param("Authorization: Bearer <token>", id="bearer-placeholder"),
        pytest.param("Authorization: Bearer $TOKEN", id="bearer-env"),
        pytest.param("Authorization: Basic auth is not supported here", id="prose-basic"),
        pytest.param("Authorization: Negotiate", id="negotiate"),
        pytest.param("Authorization: None", id="none"),
        pytest.param("Authorization: Basic ${CREDS}", id="env-braces"),
        pytest.param("Authorization: see the section on tokens below", id="prose-see"),
        pytest.param("Authorization: Basic [REDACTED:credential-assignment]", id="already-redacted"),
    ]
    # None = unchanged.
    rows["header_floors"] = [
        pytest.param(A + "Basic " + S8, A + "Basic " + CA, id="h2a"),
        pytest.param(A + "Basic " + S7, None, id="h2b"),
        pytest.param(A + X16, A + CA, id="h2c"),
        pytest.param(A + X15, None, id="h2d"),
        pytest.param(A + "Basic authentication needed", None, id="h2e"),
        pytest.param(A + "Basic " + L15, None, id="h2f"),
        pytest.param(A + "Basic " + L16, A + "Basic " + CA, id="h2g"),
        pytest.param(A + "Basic " + V + " and more text", A + "Basic " + CA + " and more text", id="h2h"),
        pytest.param(A + A15 + " " + S8, A + A15 + " " + CA, id="h2i"),
        # LIMIT: a raw token under 16 characters reads as a scheme word.
        pytest.param(A + X15 + " followed-by-text", A + X15 + " " + CA, id="h2j"),
        pytest.param(A + "SCRAM-SHA-256 " + W, A + "SCRAM-SHA-256 " + CA, id="h2k"),
        pytest.param(A + V + " required", A + CA + " required", id="h2l"),
    ]
    rows["record"] = [
        pytest.param({"name": "API_KEY", "value": W}, {"name": "API_KEY", "value": CF}, id="api-key"),
        pytest.param([{"name": "password", "value": S8}], [{"name": "password", "value": CF}],
                     id="password-in-a-list"),
        pytest.param({"key": "token", "value": W}, {"key": "token", "value": CF}, id="key-for-name"),
        pytest.param({"name": "Authorization", "value": "Basic " + W}, {"name": "Authorization", "value": CF},
                     id="authorization"),
        pytest.param({"name": "Cookie", "value": "sid=" + W}, {"name": "Cookie", "value": CF}, id="cookie"),
        pytest.param({"Name": "DB_PASSWORD", "Value": S8}, {"Name": "DB_PASSWORD", "Value": CF},
                     id="capitalised"),
        pytest.param({"name": "X-Api-Key", "value": S8}, {"name": "X-Api-Key", "value": CF}, id="x-api-key"),
    ]
    rows["record_bearer"] = [pytest.param({"name": "Authorization", "value": "Bearer " + W}, W, id="bearer")]
    rows["record_spared"] = [
        pytest.param({"name": "username", "value": "alice-the-admin"}, id="username"),
        pytest.param({"name": "API_KEY", "value": "$API_KEY"}, id="env"),
        pytest.param({"name": "token", "type": "string"}, id="no-value"),
        pytest.param({"name": "password", "value": ""}, id="empty"),
        pytest.param({"name": "max_tokens", "value": 4096}, id="number"),
        pytest.param({"name": "password", "description": "the database password"}, id="description"),
        pytest.param({"name": "Accept", "value": "application/json"}, id="accept"),
        pytest.param({"name": "token", "value": None}, id="null"),
        pytest.param({"name": "TOKEN_FILE", "value": "/run/secrets/tok"}, id="token-file"),
    ]
    # LIMIT: a value that is itself a list or a dict.
    rows["record_limit"] = [
        pytest.param({"name": "API_KEY", "value": {"v": V}}, V, id="r4a"),
        pytest.param({"name": "API_KEY", "value": [V]}, V, id="r4b"),
    ]
    rows["time_quoted"] = [
        pytest.param(("tool --password " + DQ + "ab cd" + NL) * 20000, True, id="f9a"),
        pytest.param(("tool --password " + DQ + "ab cd ") * 20000, False, id="f9b"),
    ]
    # text -> clean text, None = unchanged.
    rows["text"] = [pytest.param(*pair, id=label) for label, pair in {
        # p1: a flag, then a marker with a sign and a value: the result, no part of the value shown
        "p1a": (F + K1 + NL + K2 + ": " + q(S8), F + CA + " " + q(OV)),
        "p1b": (F + K1 + NL + K2 + "=" + q(S8, SQ), F + CA + q(OV, SQ)),
        "p1c": (F + K1 + " " + K2 + "=" + S8, F + CA),
        "p1d": (F + K1 + " " + K2 + " = " + q("two words"), F + G + " = " + q(OV)),
        "p1e": (F + G + "=" + q(S8), F + CA + q(OV)),
        "p1f": (F + G + "= " + S8 + " run", F + CA + " " + OV + " run"),
        "p1g": (F + "abc" + G + "=" + q(S8), F + CA + q(OV)),
        "p1h": (F + G + "=" + BS + q(S8 + BS), F + CA + BS + q(OV + BS)),
        "p1i": (F + G + "=" + G + " run", F + CA + " run"),
        "p1j": (F + OV + "=" + S8 + " run", F + CA + " run"),
        "p1k": (F + q("a b " + G + ": " + S8 + " c") + " run", F + q(CA) + " run"),
        "p1l": (F + SQ + "a b " + G + "=" + q("x y") + SQ, F + SQ + CA + SQ),
        "p1m": (F + q("ab cd " + G + "=") + S8 + q(" z"), F + q(CA) + OV + q(" z")),
        # p2: the word Bearer, after a flag or before a NAME=value
        "p2a": (AB + V, "tool --authorization " + CA + " " + BT),
        "p2b": ("tool --auth-token Bearer " + V + " run", "tool --auth-token " + CA + " " + BT + " run"),
        "p2c": ("tool --authorization " + q("Bearer " + V), "tool --authorization " + q(CA)),
        "p2d": (AB + V[:20], "tool --authorization " + CA + " " + BT),
        "p2e": (AB + V[:19], "tool --authorization " + CA + " " + V[:19]),           # LIMIT
        "p2f": ("Bearer " + V + "PASSWORD=" + q(S8, SQ), "Bearer " + BT + q(CA, SQ)),
        # p3: Authorization, not Bearer
        "p3a": (A + "Basic " + K1 + NL + K2 + "=" + q(S8), A + "Basic " + CA + q(OV)),
        "p3b": (A + "Basic " + G + "=" + q(S8), A + "Basic " + CA + q(OV)),
        "p3c": (A + G + "=" + S8, A + CA),
        "p3d": (A + "Basic " + V + G + "=" + q(S8), A + "Basic " + CA + q(OV)),
        "p3e": (A + "Basic " + LONG + G + "=" + q(S8), A + "Basic " + CA + q(OV)),
        "p3f": (A + LONG + G + "=" + q(S8), A + CA + q(OV)),
        "p3g": (A + "Bearerx " + V, A + "Bearerx " + CA),
        "p3h": (A + "Bearer-Token " + V, A + "Bearer-Token " + CA),
        "p3i": ("Authorization : " + V, "Authorization : " + CA),
        "p3j": (A + "Basic ab[1]cd[2]", A + "Basic " + CA),
        "p3k": (A + "Bearer " + V[:19], None),                                       # LIMIT
        "p3l": ("X-Authorization: " + V, None),                                       # LIMIT
        "p3m": ("my_authorization: " + V, None),                                      # LIMIT
        "p3n": (A + NL + V, None),
        "p3o": (A + "a23456789012345 " + S8, A + "a23456789012345 " + CA),
        "p3q": (A + "Basic --password " + S8, A + "Basic " + CA + " " + CA),
        "p3p": (A + "a234567890123456 " + S8, A + CA + " " + S8),
        # p4: what an older pattern hides whole stays hidden whole, whatever stands before it
        "p4a": ("AUTH_TYPE=Bearer" + NL + "DB_PASSWORD=" + S8 + "!rest9", "AUTH_TYPE=Bearer" + NL + "DB_PASSWORD=" + CA),
        "p4b": ("Bearer MY_SERVICE_AUTH_TOKEN=ab!cdefgh", "Bearer " + BT + CA),
        "p4c": ("tool --token " + q("DB_PASSWORD") + ": " + q(S8), "tool --token " + q(CA) + ": " + q(CF)),
        "p4d": ("tool --token postgres://app:" + S8[:5] + SQ + S8 + "@db", "tool --token " + CA),
        "p4e": (F + "DB_PASSWORD=" + S8[:5] + TICK + S8, F + CA),
        "p4f": (A + "Token " + V + ":PORT = 4096" + G + "=" + q(S8), A + "Token " + CA + " = " + OV + q(OV)),
        "p4g": (F + V + " = 4096" + G + "=" + q(S8), F + CA + " = " + OV + q(OV)),
        # p5: flag shapes
        "p5a": ("tool --token" + NL + V, None),
        "p5b": ("tool --token" + TAB + V, "tool --token" + TAB + CA),
        "p5c": ("tool --password " + S8 + " --token " + V, "tool --password " + CA + " --token " + CA),
        "p5d": ("x--password " + S8, None),
        "p5e": ("tool --token -" + V, None),
        "p5f": ("tool --token $(" + V + ")", None),
        "p5g": ("tool --token " + q("--" + V), None),
        "p5h": ("tool --token " + q(TICK + "x " + V + TICK), None),
        "p5i": ("tool --token " + q("$(x " + V + ")"), None),
        "p5j": ("tool --token " + DQ + "-" + V, None),
        "p5k": ("tool --token " + DQ + "$(" + V, None),
        "p5l": ("tool --password " + DQ + L15 + " x", None),
        "p5m": ("tool --password " + DQ + L16 + " x", "tool --password " + DQ + CA + " x"),
        "p5n": ("tool --password " + BS + DQ + L15 + BS + DQ, None),
    }.items()]
    # object -> clean object, None = unchanged.
    rows["obj"] = [pytest.param(*pair, id=label) for label, pair in {
        "o1": (["--authorization", "Bearer", V], ["--authorization", CA, BT]),
        "o2": (["--authorization", "Bearer " + V], ["--authorization", CA]),
        "o3": (["--token", "$(cat x)"], ["--token", CA]),
        "o4": (["-H", "Authorization: Bearer ", V], ["-H", "Authorization: Bearer ", BT]),
        "o5": (["Bearer", V[:20]], ["Bearer", BT]),
        "o6": (["Bearer", V[:19]], None),
        "o7": (["xbearer", V], None), "o8": (["x-bearer", V], None),
        "o9": (["Bearer", V + "!"], None),
        "o10": (["--password", 7], None), "o11": ([7, V], None), "o12": (["token", V, "x"], None),
        "o13": (["--token-file", S8], None), "o14": (["token", " "], None),
        "o15": (["password", G + "=" + S8], ["password", CF]),
        "o16": (["--password", G + "=" + S8], ["--password", CA]),
        "o17": (["x--password", S8, "x"], None),
        "o18": (["--password", S8, S8], ["--password", CA, S8]),
        "o21": (["--client-key", PEM + NL + "more"], ["--client-key", CA]),
        "o22": (["password", "ghp_" + V + W[:12] + ".token"], ["password", CF]),
        "o23": ([PEM + "Bearer", V], [PKM + "Bearer", BT]),
        "o19": (["--password", "--" + V], None),
        "o20": (["token", 7], None),
        "r1": ({"name": "API_KEY", "value": V, "Value": W}, {"name": "API_KEY", "value": CF, "Value": CF}),
        "r2": ({"KEY": "token", "VALUE": V}, {"KEY": "token", "VALUE": CF}),
        "r3": ({"name": "x", "key": "token", "value": V}, {"name": "x", "key": "token", "value": CF}),
        "r4": ({"value": V, "name": "token"}, {"value": CF, "name": "token"}),
        "r5": ({"key": "token", "value": 7}, {"key": "token", "value": CF}),
        "r6": ({"name": "token", "value": True}, None),
        "r7": ({"name": ["token"], "value": V}, None),
        "r8": ({"label": "token", "value": V}, None),
        "r9": ({"name": "token", "values": V}, None),
        "r10": ({"name": "token name", "value": V}, None),
    }.items()]
    n = 16000
    rows["time"] = [pytest.param(text, id=label) for label, text in {
        "t1": "authorization:" * n + X + "=v", "t2": ("authorization:" + X + "=v") * n,
        "t3": "authorization:x," * (n * 3) + X + "=v",
        "t8": ("Authorization: Basic " + V + X + "=" + q("v") + " ") * (n // 2),
        "t4": "--password " * n,
        "t5": "--password-" * n + " x",
        "t6": ("--password " + DQ + "a b ") * n,
        "t7": "".join("--password %s%d " % (V, i) for i in range(n)),
        "t12": "authorization: " * n, "t13": "Authorization:" + " a" * (n * 4), "t14": "-" * (n * 6),
        "t9": ("--password " + X + "=v ") * n, "t10": ("--password " + DQ + "a b " + X + ": c ") * n,
        "t11": "--password " + X + " " * (n * 10) + "=v",
    }.items()]
    return rows


_FV_ROWS = _FV_build_rows()


def _FV_rows(*groups):
    return [row for group in groups for row in _FV_ROWS[group]]


def _FV_copy(obj):
    return json.loads(json.dumps(obj))


@pytest.mark.parametrize("text,clean", _FV_rows("flag", "flag_shapes", "flag_quoted"))
def test_fv_flag_value_is_redacted(text, clean):
    assert redact_text(text) == (clean, _FV_CA1)


@pytest.mark.parametrize("text", _FV_rows("flag_spared", "flag_quoted_spared"))
def test_fv_flag_without_a_secret_value_is_unchanged(text):
    assert redact_text(text) == (text, {})


@pytest.mark.parametrize("text", _FV_rows("flag_limit"))
def test_fv_limit_short_flag_or_lowercase_word_survives(text):
    assert redact_text(text) == (text, {})


@pytest.mark.parametrize("text", _FV_rows("flag_shape_limit"))
def test_fv_limit_colon_or_line_break_after_a_flag(text):
    assert _FV_V in redact_text(text)[0]


@pytest.mark.parametrize("text,clean", _FV_rows("flag_floors", "header_floors"))
def test_fv_length_floors(text, clean):
    assert redact_text(text) == ((text, {}) if clean is None else (clean, _FV_CA1))


@pytest.mark.parametrize("wrap", [False, True], ids=["bare", "in-a-dict"])
@pytest.mark.parametrize("argv,clean", _FV_rows("argv_flag"))
def test_fv_argv_flag_then_value_is_redacted(argv, clean, wrap):
    obj, want = ({"cmd": argv}, {"cmd": clean}) if wrap else (argv, clean)
    assert redact_obj(_FV_copy(obj)) == (want, _FV_CA1)


@pytest.mark.parametrize("argv,clean", _FV_rows("argv_one_string"))
def test_fv_flag_inside_one_argv_string_is_redacted(argv, clean):
    assert redact_obj(_FV_copy(argv)) == (clean, _FV_CA1)


@pytest.mark.parametrize("argv,want", _FV_rows("argv_pair"))
def test_fv_flag_rule_beats_the_pair_rule(argv, want):
    """A two-string list whose first string is a flag: the flag rule alone decides."""
    assert redact_obj(_FV_copy(argv)) == want


@pytest.mark.parametrize("obj,clean", _FV_rows("list_bearer"))
def test_fv_bearer_in_the_string_before(obj, clean):
    assert redact_obj(_FV_copy(obj)) == (clean, {"bearer-token": 1})


@pytest.mark.parametrize("obj,clean", _FV_rows("list_pair", "record"))
def test_fv_name_then_value_is_redacted(obj, clean):
    """A list of exactly two strings, or a name/value record."""
    assert redact_obj(_FV_copy(obj)) == (clean, {"credential-field": 1})


@pytest.mark.parametrize("obj", _FV_rows("argv_spared", "list_spared", "record_spared"))
def test_fv_object_without_a_secret_is_unchanged(obj):
    assert redact_obj(_FV_copy(obj)) == (obj, {})


@pytest.mark.parametrize("obj,planted", _FV_rows("list_limit", "record_limit"))
def test_fv_limit_split_header_or_nested_value(obj, planted):
    assert planted in json.dumps(redact_obj(_FV_copy(obj))[0])


@pytest.mark.parametrize("obj,secret", _FV_rows("record_bearer"))
def test_fv_record_with_a_bearer_value_is_redacted(obj, secret):
    """Which kind it goes as is not pinned."""
    clean, counts = redact_obj(_FV_copy(obj))
    assert secret not in json.dumps(clean)
    assert sum(counts.values()) == 1


@pytest.mark.parametrize("text,clean", _FV_rows("header"))
def test_fv_authorization_not_bearer_is_redacted(text, clean):
    assert redact_text(text) == (clean, _FV_CA1)


@pytest.mark.parametrize("text,want", _FV_rows("header_old_kinds"))
def test_fv_bearer_and_json_field_keep_their_kind(text, want):
    assert redact_text(text) == want


@pytest.mark.parametrize("text", _FV_rows("header_spared"))
def test_fv_authorization_without_a_secret_is_unchanged(text):
    assert redact_text(text) == (text, {})


@pytest.mark.parametrize("text,clean", _FV_rows("text"))
def test_fv_text_and_second_call(text, clean):
    out, counts = redact_text(text)
    assert out == (text if clean is None else clean)
    assert (counts == {}) == (clean is None)
    assert redact_text(out) == (out, {})


def test_fv_text_blocks_stand_alone():
    """All text rows in one text, a line with a dot between them, come out as they
    do one by one."""
    dot, pairs = "\n.\n", [row.values for row in _FV_ROWS["text"]]
    assert redact_text(dot.join(text for text, _ in pairs))[0] == dot.join(
        text if clean is None else clean for text, clean in pairs)


@pytest.mark.parametrize("obj,clean", _FV_rows("obj"))
def test_fv_object_and_second_call(obj, clean):
    out, counts = redact_obj(_FV_copy(obj))
    assert out == (obj if clean is None else clean)
    assert (counts == {}) == (clean is None)
    assert redact_obj(_FV_copy(out)) == (out, {})


def test_fv_record_with_a_number_as_key():
    obj = {1: "token", "value": _FV_V}
    assert redact_obj(dict(obj)) == (obj, {})


@pytest.mark.parametrize("text,same", _FV_rows("time_quoted"))
def test_fv_time_quoted_scan(text, same):
    import time
    t0 = time.monotonic()
    out = redact_text(text)
    assert time.monotonic() - t0 < 5.0
    if same:
        assert out == (text, {})


@pytest.mark.parametrize("text", _FV_rows("time"))
def test_fv_time(text):
    import time
    t0 = time.monotonic()
    redact_text(text)
    assert time.monotonic() - t0 < 5.0


# ── Key tails (END line, no BEGIN line). Synthetic keys only. ──
_KT = random.Random(7)
_KT_B = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
def _kt_line(n=64): return "".join(_KT.choice(_KT_B) for _ in range(n))
KT = [_kt_line(), _kt_line(), _kt_line(), _kt_line(20) + "=="]
KT_E = "-----END " + "OPENSSH PRIVATE KEY-----"
KT_M = "[REDACTED:private-key]"
def _j(sep, pre=""): return sep.join(pre + x for x in KT + [KT_E])
_T = _j("\n")
@pytest.mark.parametrize("name,text,want", [
    ("lf", _T, KT_M), ("crlf", _j("\r\n"), KT_M), ("spaces", _j(" "), KT_M), ("tabs", _j("\t"), KT_M),
    ("glued", "".join(KT) + KT_E, KT_M), ("blank_lines", _j("\n\n"), KT_M), ("trailing_blanks", _j("  \n"), KT_M),
    ("json_1", json.dumps(_T), f'"{KT_M}"'), ("json_2", json.dumps(json.dumps(_T)), f'"\\"{KT_M}\\""'),
    ("json_cr", json.dumps(_j("\r\n")), f'"{KT_M}"'),
    ("json_key", json.dumps({"k": _T}), f'{{"k": "{KT_M}"}}'),
    ("rsa", _T.replace("OPENSSH", "RSA"), KT_M), ("plain_kind", _T.replace("OPENSSH ", ""), KT_M),
    ("one_line", KT[0] + "\n" + KT_E, KT_M), ("indent", _j("\n", "    "), "    " + KT_M),
    ("quoted", _j("\n", "> "), "> " + KT_M), ("quoted_json", json.dumps(_j("\n", "> ")), f'"> {KT_M}"'),
    ("piped", _j("\n", "| "), "| " + KT_M), ("diff_minus", _j("\n", "-"), "-" + KT_M),
    ("numbered", "\n".join(f"  {i}\t{x}" for i, x in enumerate(KT + [KT_E], 9)), "  " + KT_M),
    ("prose_around", "the end of it:\n" + _T + "\nthen we go on", f"the end of it:\n{KT_M}\nthen we go on"),
    ("two_tails", _T + "\n" + _T, f"{KT_M}\n{KT_M}"),
    ("marker_inside", KT[0][:30] + "[REDACTED:github]" + KT[0][40:] + "\n" + KT_E, KT_M),
    ("short_beside_marker", KT[0] + "\nabcde[REDACTED:github]xyzab\n" + KT_E, KT_M),
    ("marker_line_inside", KT[0] + "\n[REDACTED:github]\n" + KT[1] + "\n" + KT_E, KT_M),
    ("last_line_plain", KT[0] + "\nQq\n" + KT_E, KT_M), ("last_line_digit", KT[0] + "\nab9\n" + KT_E, KT_M),
    ("run_16", "word: " + KT[0][:16].lower().replace("+", "a").replace("/", "b") + KT_E, "word: " + KT_M),
    ("last_line_over_16", "ab " + "c" * 16 + "\nqq\n" + KT_E, "ab " + KT_M),
    ("gt_mid_line", KT[0] + " > " + "c" * 20 + "\n" + KT_E, KT[0] + " > " + KT_M),
    ("dash_starts_text", "-ab9\n" + KT_E, "-" + KT_M), ("short_capital", "abCd\n" + KT_E, KT_M), ("short_digit", "ab9\n" + KT_E, KT_M),
    ("plain_word_inside", KT[0] + "\nthen\n" + KT[1] + "\n" + KT_E, KT[0] + "\nthen\n" + KT_M),
    pytest.param("run_at_limit", "c" * 32768 + KT_E, KT_M, id="run_at_limit"),
    # stay as they are
    pytest.param("run_over_limit", "c" * 32769 + KT_E, None, id="run_over_limit"), ("word_then_marker", "abcde [REDACTED:github]\n" + KT_E, None),
    ("short_glued", "_ab9\n" + KT_E, None), ("bracket_first", "[ab" + "\n" + KT_E, None), ("bracket_glued", "[ab" + KT_E, None),
    ("run_15", "word: " + "c" * 15 + "\n" + KT_E, None), ("last_line_over_15", "ab " + "c" * 15 + "\nqq\n" + KT_E, None),
    ("end_alone", KT_E, None), ("end_after_prose", "Then we saw the end of it\n" + KT_E, None),
    ("end_after_list", "- the list\n- of words\n" + KT_E, None), ("end_after_marker", "[REDACTED:github]\n" + KT_E, None),
    ("certificate", "\n".join(KT) + "\n-----END " + "CERTIFICATE-----", None), ("no_end", "\n".join(KT), None),
    ("dash_mid_line", "a - " + "b" * 4 + "\n" + KT_E, None),
])
def test_kt_rows(name, text, want):
    want = text if want is None else want
    assert redact_text(text)[0] == want
    assert redact_text(want) == (want, {})
def test_kt_counts_and_obj():
    assert redact_text(_T) == (KT_M, {"private-key": 1})
    assert redact_obj({"a": [_T, "x"]}) == ({"a": [KT_M, "x"]}, {"private-key": 1})
def test_kt_whole_key_is_still_one_marker():
    assert redact_text("-----BEGIN " + "OPENSSH PRIVATE KEY-----\n" + _T) == (KT_M, {"private-key": 1})
def test_kt_stops_at_the_previous_end_line():
    t = _T + "\nplain words here\n" + KT_E
    assert redact_text(t)[0] == f"{KT_M}\nplain words here\n{KT_E}"
def test_kt_older_rules_finish_first():
    t = 'Authorization: Basic -G1XJdZWSTpOsukxArHCEc7UoBnB6Clj = "' + KT[0] + KT_E + "=OS5Vp+UqDLpLkjjEENmV"
    assert redact_text(t)[0] == 'Authorization: Basic [REDACTED:credential-assignment] = "[REDACTED:orphan-value]'
def test_kt_limit():
    head, tail = "Ab3/" * 16, "Ab3/" * 16 + "\n"
    n = 32768 // 65 + 3
    out, found = redact_text(tail * n + KT_E)
    assert found == {"private-key": 1} and out.endswith(KT_M)
    assert 0 < len(out) - len(KT_M) <= 65 * 4
def test_kt_time_is_linear():
    for f in (lambda n: ("Ab3/" * 16 + "\n") * (n // 65), lambda n: (KT_E + "\n") * (n // 34), lambda n: " " * n + KT_E,
              lambda n: ("Qq" + " " * 500) * (n // 502) + KT_E, lambda n: ("-" + " " * 50) * (n // 51) + KT_E, lambda n: "\\" * n + KT_E):
        a = time.process_time(); redact_text(f(20000)); b = time.process_time(); redact_text(f(160000)); c = time.process_time()
        assert c - b < 25 * (b - a) + 0.3
def _num(sep, pad=""): return "\n".join(f"{pad}{i}{sep}{x}" for i, x in enumerate(KT + [KT_E], 9))
def _js(t): return json.dumps(t, ensure_ascii=False)
@pytest.mark.parametrize("name,text,want", [
    ("number_arrow", _num("\u2192", "  "), "  " + KT_M), ("grep_n", _num(":"), KT_M), ("grep_c", _num("-"), KT_M),
    ("number_colon_blank", _num(": "), KT_M), ("grep_n_crlf", _num(":").replace("\n", "\r\n"), KT_M),
    ("number_7_digits", f"1234567:{KT[0]}\n1234568:{KT_E}", KT_M),
    ("number_tab_json", _js(_num("\t")), f'"9\\t{KT_M}"'), ("number_tab_json_2", _js(_js(_num("\t", "  "))), f'"\\"  {KT_M}\\""'),
    ("number_arrow_json", _js(_num("\u2192")), f'"9\u2192{KT_M}"'), ("grep_n_json", _js(_num(":")), f'"9:{KT_M}"'),
    ("grep_c_json_2", _js(_js(_num("-"))), f'"\\"9-{KT_M}\\""'),
    ("tab_indent_json", _js(_j("\n", "\t")), f'"\\t{KT_M}"'), ("tab_quoted_json", _js(_j("\n", "\t> ")), f'"\\t> {KT_M}"'),
    ("tab_quoted_json_2", _js(_js(_j("\n", "\t> "))), f'"\\"\\\\t> {KT_M}\\""'),
    ("short_right_after_an_end_line", KT_E + "ab9\n" + KT_E, KT_E + KT_M),
    ("name_before_number", "a 12:" + KT[0] + "\n" + KT_E, "a 12:" + KT_M),
    # stay as they are
    ("number_8_digits", f"12345678:{KT_E}", None), ("step_colon", "Step 12:\n" + KT_E, None),
    ("file_name_number", "f.py:12:" + KT_E, None), ("clock", "at 10:30-" + KT_E, None),
    ("run_15_after_json_newline", "ab \\n" + "c" * 15 + "\\nqq\\n" + KT_E, None),
    ("tab_word_json", "\\tab words\\n" + KT_E, None),
])
def test_kt_line_prefixes(name, text, want):
    want = text if want is None else want
    assert redact_text(text)[0] == want
    assert redact_text(want) == (want, {})
_KT_HELD = f"<hunter2 pw\n{KT[0]}\n> {KT[1]}\n{KT_E}>"
_KT_A, _KT_F = "[REDACTED:credential-assignment]", "[REDACTED:credential-field]"
@pytest.mark.parametrize("obj,want", [
    (["--token", _KT_HELD], ["--token", _KT_A]), (["X-Api-Key", _KT_HELD], ["X-Api-Key", _KT_F]),
    (["go", "--token", _KT_HELD, "x"], ["go", "--token", _KT_A, "x"]),
    ({"password": _KT_HELD}, {"password": _KT_F}), ({"password": [_KT_HELD, "<your password>"]}, {"password": [_KT_F, "<your password>"]}),
    ({"name": "API_KEY", "value": _KT_HELD}, {"name": "API_KEY", "value": _KT_F}),
    # spared as given, no longer a placeholder once a part of it is hidden
    ({"password": f"<hunter2 pw\n{KT[0]}\n{KT_E}>"}, {"password": _KT_F}),
    (["--token", f"<hunter2 pw\n{KT[0]}\n{KT_E}>"], ["--token", _KT_A]),
    ({"password": "<hunter2 pw [REDACTED:github]>"}, {"password": _KT_F}),
    # stay as they are
    (["--token", "<your token>"], None), ({"password": "<your password>"}, None), ({"password": "$DB_PASS"}, None),
    (["--token", "[REDACTED:github]"], None), ({"password": "[REDACTED:github]"}, None), ({"password": ""}, None),
    ({"password": {"note": "<a b>"}}, None), ({"note": "<hunter2 pw [REDACTED:github]>"}, None), ({"password": None}, None),
])
def test_kt_placeholder_that_held_a_secret(obj, want):
    want = obj if want is None else want
    assert redact_obj(obj)[0] == want
    assert redact_obj(want) == (want, {})
def test_kt_credential_field_counts():
    assert redact_obj({"password": ["<your password>", "abc", 7]})[1] == {"credential-field": 2}
    assert redact_obj({"password": f"{KT[0]}\n{KT_E}"}) == ({"password": _KT_F}, {"credential-field": 1})
    assert redact_obj({"password": f"<a\n{KT[0]}\n{KT_E}>"})[1] == {"private-key": 1, "credential-field": 1}
_KT_V = "abcdefghijklmnopqrstuvwxyz"
_KT_BEARER = "[REDACTED:bearer-token]"
@pytest.mark.parametrize("prev,clean", [
    (f"{KT[0]}\n{KT_E}: Bearer", KT_M + ": [REDACTED:orphan-value]"), (f"{KT[0]}\n{KT_E}=Bearer", KT_M + "=[REDACTED:orphan-value]"),
    (f"{KT[0]}\n{KT_E} Bearer", KT_M + " Bearer"),
    # only after the tail step does the word stand alone
    (f"{KT[0]}\n{KT_E}Bearer", KT_M + "Bearer"),
    # only before the tail step does the word stand alone
    (f"{KT[0]}\n{KT_E}:x-----BEGIN " + f"PRIVATE KEY-----\n{KT[1]}\n-----END " + "PRIVATE KEY-----Bearer", KT_M + ":[REDACTED:orphan-value]"),
    # a whole key: the word is gone before the tail step, it stands in the string as given
    ("-----BEGIN " + f"OPENSSH PRIVATE KEY-----\n{KT[0]}\n{KT_E}: Bearer", KT_M + ": [REDACTED:orphan-value]"),
])
def test_kt_bearer_before_the_value_is_read_before_the_tail_step(prev, clean):
    for obj, want in (([prev, _KT_V], [clean, _KT_BEARER]), (["x", prev, _KT_V, _KT_V], ["x", clean, _KT_BEARER, _KT_V])):
        assert redact_obj(obj)[0] == want
        assert redact_obj(want) == (want, {})
    assert redact_obj([prev, 7, _KT_V])[0] == [clean, 7, _KT_V]
def test_kt_each_change_opens_one_more_and_the_cap():
    row = lambda n: KT[0] + "\n" + (KT_E + "abcd") * n + KT_E
    assert redact_text(row(7)) == (KT_M, {"private-key": 8})
    assert redact_text(row(8)) == ("[REDACTED:unsettled]", {"private-key": 9, "unsettled": 1})
    assert redact_obj([row(8) + ": Bearer", _KT_V])[0] == ["[REDACTED:unsettled]", _KT_BEARER]
def test_kt_counts_in_a_list():
    assert redact_obj([f"{KT[0]}\n{KT_E}: Bearer", _KT_V])[1] == {"private-key": 1, "orphan-value": 1, "bearer-token": 1}
    assert redact_text(f"[REDACTED:x]=abcdefgh\n{KT[0]}\n{KT_E}=ijklmnop")[1] == {"private-key": 1, "orphan-value": 2}
    three = ["go", "X-Api-Key", "abc123"]
    assert redact_obj(three) == (three, {})



# -------------------------------------------------------------------------
#  REDACTION_VERSION 8: embedded JSON in string leaves, escaped fields
#  (snag-mnemo-redaction-misses-secret-two-json-levels-deep). Every secret
#  here is invented and matches no vendor shape.
# -------------------------------------------------------------------------

_NESTED_SECRET = "Qm7vTz" + "Lp4wXk" + "9Rb2N"          # 17 chars, no prefix
_BS = chr(92)


def _embed(obj, levels: int):
    """obj as a string leaf `levels` strings deep: level 1 is json.dumps(obj),
    each further level wraps the previous string in {"out": ...}."""
    s = json.dumps(obj)
    for _ in range(levels - 1):
        s = json.dumps({"out": s})
    return s


def _escaped(snippet: str, levels: int) -> str:
    """snippet as it reads inside `levels` JSON string encodings."""
    for _ in range(levels):
        snippet = json.dumps(snippet)[1:-1]
    return snippet


@pytest.mark.parametrize("levels", [1, 2, 3])
@pytest.mark.parametrize("value,n", [
    (_NESTED_SECRET, 1),
    (48213977, 1),
    ([_NESTED_SECRET, 48213977], 2),
])
def test_m1_embedded_json_credential_key_redacted(levels, value, n):
    leaf = _embed({"password": value}, levels)
    clean, counts = redact_obj({"type": "tool_result", "content": leaf})
    blob = json.dumps(clean)
    assert _NESTED_SECRET not in blob and "48213977" not in blob
    assert counts == {"credential-field": n}
    assert "[REDACTED:credential-field]" in blob


@pytest.mark.parametrize("levels", [4, 5, 6])
def test_m1_deeper_levels_and_past_the_cap(levels):
    """Up to the cap the walk finds it; past it, see the next test."""
    clean, counts = redact_obj({"content": _embed({"password": _NESTED_SECRET}, levels)})
    assert _NESTED_SECRET not in json.dumps(clean)
    assert counts == {"credential-field": 1}


@pytest.mark.parametrize("levels", [7, 9])
def test_m1_past_the_cap_goes_whole(levels):
    """Past the cap what still is JSON becomes the marker whole."""
    clean, counts = redact_obj({"content": _embed({"password": _NESTED_SECRET}, levels)})
    assert _NESTED_SECRET not in json.dumps(clean)
    assert "[REDACTED:unsettled]" in json.dumps(clean)
    assert "unsettled" in counts


def test_m1_embedded_array_leaf():
    leaf = json.dumps([{"name": "db", "secret": _NESTED_SECRET}])
    clean, counts = redact_obj({"content": _embed({"rows": leaf}, 1)})
    assert _NESTED_SECRET not in json.dumps(clean)
    assert counts == {"credential-field": 1}


@pytest.mark.parametrize("levels", [1, 2, 3])
def test_m2_secret_as_key_and_text_pattern_inside_embedded_json(levels):
    inner = {"DEMO_TOKEN=" + _NESTED_SECRET: 1, "cmd": "export DEMO_TOKEN=" + _NESTED_SECRET}
    _, top_counts = redact_obj(inner)
    clean, counts = redact_obj({"content": _embed(inner, levels)})
    assert _NESTED_SECRET not in json.dumps(clean)
    assert top_counts and counts == top_counts     # same kinds, same count as at top level


@pytest.mark.parametrize("levels", [1, 2, 3])
def test_m3_redact_text_escaped_field_in_prose(levels):
    snippet = _escaped(json.dumps({"user": "ops", "password": _NESTED_SECRET}), levels)
    text = "the tool printed " + snippet + " and exited 0"
    clean, counts = redact_text(text)
    assert _NESTED_SECRET not in clean
    assert counts == {"credential-field": 1}
    assert clean == text.replace(_NESTED_SECRET, "[REDACTED:credential-field]")


def test_m3_redact_text_escaped_field_as_one_line_among_output_lines():
    line = _escaped(json.dumps({"stage": "auth", "api_key": _NESTED_SECRET}), 2)
    text = "step 1 ok\n" + line + "\nstep 3 ok"
    clean, counts = redact_text(text)
    assert _NESTED_SECRET not in clean and counts == {"credential-field": 1}
    assert clean.startswith("step 1 ok\n") and clean.endswith("\nstep 3 ok")


def test_m3_escaped_value_holding_an_escaped_quote_goes_whole():
    snippet = _escaped(json.dumps({"password": 'ab"' + _NESTED_SECRET}), 2)
    clean, counts = redact_text("x " + snippet)
    assert _NESTED_SECRET not in clean and counts == {"credential-field": 1}


def test_m3_escaped_quoted_assignment_two_levels_down():
    snippet = _escaped('password = "' + "Hq4mZ1" + '"', 2)    # 6-char floor
    clean, counts = redact_text("code: " + snippet)
    assert "Hq4mZ1" not in clean and counts == {"credential-assignment": 1}


@pytest.mark.parametrize("leaf", [
    '{"a":1,  "b" : [true, null],"z":"' + _BS + 'u00e9' + _BS + '/x"}',
    '{\n  "zeta": "last",\n  "alpha": {"note": "the token count is 5"}\n}\n',
    _embed({"out": "clean", "list": [1, 2.50, "y"]}, 2),
    '[{"password": ""}, {"secret": null}]',
])
def test_m5_clean_embedded_json_leaf_byte_identical(leaf):
    obj = {"content": leaf, "nested": [leaf, {"k": leaf}]}
    clean, counts = redact_obj(obj)
    assert counts == {}
    assert clean == obj
    assert json.dumps(clean) == json.dumps(obj)


def test_m5_only_a_redacted_leaf_is_rewritten():
    dirty = _embed({"password": _NESTED_SECRET, "keep": "é"}, 2)
    clean_leaf = '{"a":  1}'
    clean, counts = redact_obj({"d": dirty, "c": clean_leaf})
    assert clean["c"] == clean_leaf
    inner = json.loads(json.loads(clean["d"])["out"])
    assert inner == {"password": "[REDACTED:credential-field]", "keep": "é"}


def test_m6_one_secret_at_level_2_counts_once():
    clean, counts = redact_obj({"content": _embed({"password": _NESTED_SECRET}, 2)})
    assert counts == {"credential-field": 1}


def test_m7_big_brace_leaf_that_is_not_json():
    leaf = "{" + "a" * (5 * 1024 * 1024) + " not json }"
    clean, counts = redact_obj({"content": leaf})
    assert clean["content"] == leaf and counts == {}


def test_m7_strings_far_past_the_cap_fall_back_to_text():
    """60 levels of strings inside strings cannot be built (each level
    doubles the backslashes: 2**59 before a quote), so 16 stands in for
    "far past the cap": 65535 backslashes before each quote."""
    clean, counts = redact_obj({"content": _embed({"password": _NESTED_SECRET}, 16)})
    assert _NESTED_SECRET not in json.dumps(clean)
    assert "[REDACTED:unsettled]" in json.dumps(clean)
    assert "unsettled" in counts


def test_m7_deep_containers_inside_a_leaf():
    deep60 = "[" * 60 + json.dumps({"password": _NESTED_SECRET}) + "]" * 60
    clean, counts = redact_obj({"content": deep60})
    assert _NESTED_SECRET not in json.dumps(clean) and counts == {"credential-field": 1}
    for depth in (900, 5000, 200000):          # walk limit, parse limit, far past
        leaf = "[" * depth + '"x"' + "]" * depth
        clean, counts = redact_obj({"content": leaf})
        if depth == 900:
            assert clean["content"] == leaf and counts == {}
        else:                                  # cannot be read: goes whole
            assert clean["content"] == "[REDACTED:unsettled]" and counts == {"unsettled": 1}
        leaf = "[" * depth + json.dumps({"password": _NESTED_SECRET}) + "]" * depth
        clean, counts = redact_obj({"content": leaf})
        assert _NESTED_SECRET not in json.dumps(clean)


def test_m7_duplicated_key_in_embedded_json():
    """json.loads keeps the last copy of a duplicated key. The dropped copy
    is walked under its own key: a secret in it counts, and the rewrite
    leaves it out. With nothing found the leaf stays as it was."""
    leaf = '{"password": "' + _NESTED_SECRET + '", "password": "Zz9xYy8w"}'
    clean, counts = redact_obj({"content": leaf})
    assert _NESTED_SECRET not in json.dumps(clean) and "Zz9xYy8w" not in json.dumps(clean)
    assert counts == {"credential-field": 2}
    leaf = json.dumps({"out": json.dumps({"password": _NESTED_SECRET})})[:-1] + ', "out": "calm"}'
    clean, counts = redact_obj({"content": leaf})
    assert _NESTED_SECRET not in json.dumps(clean) and counts == {"credential-field": 1}
    assert json.loads(clean["content"]) == {"out": "calm"}
    harmless = '{"a": "one", "a": "two"}'
    assert redact_obj({"content": harmless}) == ({"content": harmless}, {})


def test_m7_escaped_field_scan_stays_linear():
    import time
    for text in (_BS * 200000 + '"',
                 (_BS + '"password' + _BS + '": ' + _BS + '"') * 20000,
                 _BS * 3 + '"password' + _BS * 3 + '": ' + _BS * 3 + '"' + ("a" + _BS * 2) * 100000):
        t0 = time.monotonic()
        redact_text(text)
        assert time.monotonic() - t0 < 5.0


@pytest.mark.parametrize("levels", [1, 2, 3])
@pytest.mark.parametrize("tail", ["", "\nexit 0", _BS + "nexit 0"])
def test_m3_escaped_value_ending_in_a_backslash(levels, tail):
    """Review of the v8 diff: a value ending in a backslash puts escaped
    backslashes before the closing quote; it must still close there."""
    snippet = _escaped(json.dumps({"user": "ops", "password": _NESTED_SECRET + _BS}), levels)
    clean, counts = redact_text("out: " + snippet + tail)
    assert _NESTED_SECRET not in clean and counts == {"credential-field": 1}
    assert clean.endswith(tail)


def test_m7_escaped_field_growing_runs_stays_fast():
    """Review of the v8 diff: openings whose backslash runs grow by one,
    then a long tail with no quote, took 22 s before the parity rule."""
    import time
    text = "".join(_BS * k + '"password' + _BS * k + '": ' + _BS * k + '"'
                   for k in range(1, 401)) + "a" * 1_000_000
    t0 = time.monotonic()
    redact_text(text)
    assert time.monotonic() - t0 < 5.0


# Embedded-JSON descent (REDACTION_VERSION 8): two pins owed from the
# review of 1f87ddf, each red under its mutant. The third, the depth cap, is
# pinned by value in test_embedded_rulings_row.

def test_embedded_rewrite_runs_text_patterns_over_the_rewrite():
    # The walk keeps a path-shaped value under a credential name (the
    # allowlist's word class is Unicode); the ASCII re-encode escapes its
    # letters, and only the text patterns over the rewrite see the field.
    from agentb.redact import redact_obj
    leaf = json.dumps({"password": "hunter2-orchard", "passphrase": "/Gr\u00fc\u00dfe/Fenster42"},
                      ensure_ascii=False)
    clean, counts = redact_obj({"o": leaf})
    assert "Fenster42" not in clean["o"] and "hunter2-orchard" not in clean["o"]
    assert json.loads(clean["o"]) == {"password": "[REDACTED:credential-field]",
                                      "passphrase": "[REDACTED:credential-field]"}
    assert set(counts) == {"credential-field"} and counts["credential-field"] >= 2


def test_embedded_rewrite_keeps_ascii_escapes_for_lone_surrogates():
    from agentb.redact import redact_obj
    leaf = '{"password": "hunter2-lone", "note": "\\ud800"}'
    clean, _ = redact_obj({"o": leaf})
    clean["o"].encode("utf-8")           # no lone surrogate in the output
    assert json.loads(clean["o"]) == {"password": "[REDACTED:credential-field]",
                                      "note": "\ud800"}


# The rulings on embedded JSON (REDACTION_VERSION 12): the depth cap, JSON that
# cannot be read, duplicated keys, a JSON string read both ways. Each row: an
# input, what must NOT be readable in the result, what must STAY readable, and
# whether the result must equal the input. Readable is read hard: every string
# as it stands, decoded as JSON again, and with its escapes undone.

def _embedded_rulings():
    S = "Zq7Lm2Vt9Xp4Wb8"; S2 = "otherPw99xQ"; N = 48151623
    K = "Kx7Qm2Vt9Lp4Wz8Rb3Nc6Hd1"; KEEP = "harmless-sibling-71"; MARK = "[REDACTED:unsettled]"
    PEM = "-----BEGIN " + "PRIVATE KEY-----\n" + K + "\nJf5Gs8Ty2Uv7Xa4Eb9Mk3Pq6\nZr6Wn1Cd8Fh3Jl5Ot7Sv2Yb"
    def nest(o, n, keep=False):
        for i in range(n):
            o = {"out": json.dumps(o)}
            if keep and i == n - 1: o["note"] = KEEP
        return o
    def _unesc(s):
        for _ in range(8):
            t = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s).replace("\\\\", "\\")
            if t == s: break
            s = t
        return s
    def views(y):
        out = []
        def walk(v, d=0):
            if isinstance(v, str):
                out.append(v); out.append(_unesc(v)); out.append(_unesc(v).replace("\\", ""))
                if d < 40 and v.lstrip()[:1] in "{[":
                    try: walk(json.loads(v), d + 1)
                    except Exception: pass
            elif isinstance(v, dict):
                for k, x in v.items(): walk(k, d); walk(x, d)
            elif isinstance(v, list):
                for x in v: walk(x, d)
            elif v is not None and not isinstance(v, bool): out.append(str(v))
        walk(y); return "\n".join(out)
    ROWS = []
    def row(name, x, hide, keep=(), same=False): ROWS.append((name, x, [str(h) for h in hide], list(keep), same))
    # R-CAP: at the cap (6) a string that still is a JSON object or array becomes the marker whole.
    for n in (6, 7):
        row("cap number level %d" % n, nest({"password": N}, n, True), [N], [KEEP] + [MARK] * (n == 7))
        row("cap numlist level %d" % n, nest({"password": [N, N + 1]}, n, True), [N, N + 1], [KEEP] + [MARK] * (n == 7))
        row("cap string level %d" % n, nest({"password": S}, n, True), [S], [KEEP] + [MARK] * (n == 7))
    row("cap harmless level 6 stays", nest({"colour": "teal-" + KEEP}, 6), [], [KEEP])
    row("cap bigint+number level 7", nest(json.loads('{"o":"x"}') | {"o": '{"n":%s,"password":%d}' % ("7" * 5000, N)}, 6, True), [N], [KEEP, MARK])
    # R-EXIT: JSON that cannot be read (a number too long, too deep) becomes the marker; text that is no JSON stands.
    row("bigint + number pw", {"o": '{"n":%s,"password":%d}' % ("7" * 5000, N), "note": KEEP}, [N], [KEEP, MARK])
    row("3000 arrays deep + number pw", {"o": "[" * 3000 + '{"password":%d}' % N + "]" * 3000, "note": KEEP}, [N], [KEEP, MARK])
    row("not JSON stands", {"o": "{not json at all " + KEEP + "}"}, [], [KEEP])
    # R-DUP: a duplicated key's dropped value is read as its key's value in its own object.
    row("dup A name,value(secret),value(null)", {"o": '{"name":"password","value":"%s","value":null,"note":"%s"}' % (S, KEEP)}, [S], [])
    row("dup B name(password),name(x),value", {"o": '{"name":"password","name":"x","value":"%s"}' % S}, [S], [])
    row("dup C password(secret),password(null)", {"o": '{"password":"%s","password":null}' % S}, [S], [])
    row("dup D number,null", {"o": '{"password":%d,"password":null}' % N}, [N], [])
    row("dup E + other hit", {"o": '[{"name":"password","value":"%s","value":null},{"password":"%s"},{"note":"%s"}]' % (S, S2, KEEP)}, [S, S2], [KEEP])
    row("dup F harmless dup stands", {"o": '{"a":"%s","a":"second"}' % KEEP}, [], [KEEP])
    row("dup G value(secret),value(null), name AFTER", {"o": '{"value":"%s","value":null,"key":"API_TOKEN"}' % S}, [S], [])
    # R-BOTH: what either reading hides is hidden.
    for n in (2, 3):
        row("clipped key nested %d" % n, nest({"out": PEM, "note": KEEP}, n), [K] + PEM.split("\n")[2:], [KEEP])
    row("Cookie..Bearer list in a leaf", {"c": json.dumps(["Cookie: a=b Bearer", K, KEEP])}, [K], [KEEP])
    row("Cookie..Bearer list two levels", nest({"c": json.dumps(["Cookie: a=b Bearer", K]), "note": KEEP}, 1), [K], [KEEP])
    row("flag list in a leaf after a text hit", {"c": json.dumps([{"password": S2}, ["--token", S], KEEP])}, [S, S2], [KEEP])
    # both readings change ONE string, each hides a part the other shows: the string goes (M11)
    U = "Qw3"; UESC = "".join("\\u%04x" % ord(ch) for ch in U)
    row("one string, two readings, each hides a part", nest({"out": "see http://u:" + UESC + "@h.example then " + PEM, "note": KEEP}, 2), [K, "u:" + U + "@"] + PEM.split("\n")[2:], [KEEP])
    # S697, reduced from pool case 9698: reading 1 hides the token (its value ends at the backslash of \/), reading 2 does not
    # (decoded, the value runs on into ${API_KEY}); both change the string because of the second hit. GREEN on the base: a guard.
    row("slash-escape token + second hit in one string (M11)", {"o": '{"name": ["--token=%s\\/x${API_KEY} and password=%s end"], "note": "%s"}' % (S, S2, KEEP)}, [S, S2], [KEEP])
    row("cap harmless level 7 goes whole",nest({"colour": "teal-inner-83"}, 7, True), ["teal-inner-83"], [KEEP, MARK])
    # leak B kinds (the walk must not write decoded text back over what the raw text hid)
    row("leak B slash path", {"o": '{"password":"\\/x\\/y%s","token":"%s","note":"%s"}' % ("Qw3", S, KEEP)}, [S], [KEEP])
    # controls: must pass on every tree that has the embedded fix
    row("control level 2 string", nest({"password": S}, 2, True), [S], [KEEP])
    row("control level 5 number", nest({"password": N}, 5, True), [N], [KEEP])
    # R-EXIT: harmless JSON that cannot be read goes whole too
    row("r3 harmless bigint goes whole", {"o": '{"n":%s,"colour":"teal-inner-83"}' % ("7" * 5000), "note": KEEP}, ["teal-inner-83"], [KEEP, MARK])
    # R-EXIT, the border: cut-off JSON and JSON lines are no JSON: they stand, with the text patterns
    row("r3 cut-off JSON, string pw", {"o": '{"note":"%s","password":"%s"' % (KEEP, S)}, [S], [KEEP])
    row("r3 cut-off JSON harmless stands", {"o": '{"note":"%s","colour":"teal"' % KEEP}, [], [KEEP], True)
    row("r3 JSON lines, string pw", {"o": '{"password":"%s"}\n{"note":"%s"}' % (S, KEEP)}, [S], [KEEP])
    # R-EXIT: objects nested deep; where the walk gives up is open, so the marker is not pinned
    for n in (200, 900, 990, 1100, 2000):
        row("r3 %d objects deep + number pw" % n, {"o": '{"a":' * n + '{"password":%d}' % N + "}" * n, "note": KEEP}, [N], [KEEP])
        row("r3 %d objects deep + string pw" % n, {"o": '{"a":' * n + '{"password":"%s"}' % S + "}" * n, "note": KEEP}, [S], [KEEP])
    # R-DUP: more shapes
    # (an object under a credential name is not a credential leaf, at any level: {"password": {"x": S}} shows. Known limit, no row.)
    row("dup H dropped object holds its own credential key", {"o": '{"cfg":{"password":%d},"cfg":null,"note":"%s"}' % (N, KEEP)}, [N], [KEEP])
    row("dup I dropped value is a list", {"o": '{"password":["%s",%d],"password":null,"note":"%s"}' % (S, N, KEEP)}, [S, N], [KEEP])
    row("dup J dropped value is embedded JSON", {"o": '{"out":%s,"out":null,"note":"%s"}' % (json.dumps(json.dumps({"password": N})), KEEP)}, [N], [KEEP])
    row("dup K key three times", {"o": '{"password":"%s","password":%d,"password":null,"note":"%s"}' % (S, N, KEEP)}, [S, N], [KEEP])
    row("dup L duplicate two levels down", {"o": json.dumps({"a": {"b": "@@"}, "note": KEEP}).replace('"@@"', '{"password":%d,"password":null}' % N)}, [N], [KEEP])
    row("dup M dropped NUMBER in a name/value record", {"o": '{"name":"password","value":%d,"value":null,"note":"%s"}' % (N, KEEP)}, [N], [KEEP])
    row("dup N harmless dup is not rewritten", {"o": '{"a" :  "%s","a":"second"}' % KEEP}, [], [KEEP], True)
    # R-CAP: an array at the top of a level; levels 8 and 9
    def nestv(inner, n):
        o = inner
        for i in range(n): o = {"out": json.dumps(o)}
        o["note"] = KEEP; return o
    row("cap array top level 7", nestv([{"password": N}], 7), [N], [KEEP, MARK])
    row("cap array top level 6", nestv([{"password": N}], 6), [N], [KEEP])
    for n in (8, 9): row("cap number level %d" % n, nest({"password": N}, n, True), [N], [KEEP, MARK])
    # a secret in a dictionary KEY inside a leaf
    row("key: password=<secret> as a key", {"o": json.dumps({"password=" + S: 1, "note": KEEP})}, [S], [KEEP])
    row("key: Bearer <secret> as a key", {"o": json.dumps({"Authorization: Bearer " + S + S2: 1, "note": KEEP})}, [S, S2], [KEEP])
    row("key: nested leaf, secret key", nest({"password=" + S: 1}, 2, True), [S], [KEEP])
    # R9: no rewrite without a hide. But a text that was hidden in and still carries a pair the parser drops
    # (here an OBJECT under a credential name) is rewritten, so the dropped value is not in the result.
    DUP = '{"MY_PASSPHRASE":{"a":"%s"},"MY_PASSPHRASE":"ok"}' % S
    row("r9 dropped object beside a text hit, one level", {"o": DUP}, [S], [])
    row("r9 dropped object beside a text hit, two levels", {"o": json.dumps({"n": DUP}, separators=(",", ":"))}, [S], [])
    row("r9 dropped object beside a text hit, in a list", {"o": json.dumps([DUP, 1], separators=(",", ":"))}, [S], [])
    # Such a leaf is rewritten, never turned whole into a marker: the kept pair's name and a harmless sibling stay.
    NAME = "MY_PASSPHRASE"; c = lambda v: json.dumps(v, separators=(",", ":"))
    DUPK = '{"MY_PASSPHRASE":{"a":"%s"},"MY_PASSPHRASE":"ok","note":"%s"}' % (S, KEEP)
    row("r9 dropped object: kept pair's name and its sibling stay, one level", {"o": DUPK}, [S], [NAME, KEEP])
    row("r9 dropped object: kept pair's name and its sibling stay, two levels", {"o": c({"n": DUPK})}, [S], [NAME, KEEP])
    row("r9 dropped object: kept pair's name and its sibling stay, in a list", {"o": c([DUPK, 1])}, [S], [NAME, KEEP])
    return ROWS, views


_EMB_ROWS, _emb_views = _embedded_rulings()


@pytest.mark.parametrize("x, hide, keep, same", [
    pytest.param(x, hide, keep, same, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, hide, keep, same in _EMB_ROWS])
def test_embedded_rulings_row(x, hide, keep, same):
    y, first = redact_obj(x)
    z, second = redact_obj(y)
    shown = _emb_views(y)
    assert [h for h in hide if h in shown] == []
    assert [k for k in keep if k not in shown] == []
    assert z == y and not second
    if same:
        assert y == x and not first


# R9: where the second reading hides nothing more than the first, the leaf comes back as the first
# reading's text, spacing as given, and a hit is counted once.

def _embedded_text_rows():
    S = "Zq7Lm2Vt9Xp4Wb8"; M = "[REDACTED:credential-field]"
    c = lambda v: json.dumps(v, separators=(",", ":"))
    ODD = '{ "password" :"%s",\t"n":1 }'
    OUT = '{ "n" : %s ,\t"k":[1, 2] }'
    return [
        # name, input, exact result, exact counts
        ("r9 reading 1's text stands, compact", {"o": '{"password":"%s","n":1}' % S}, {"o": '{"password":"%s","n":1}' % M}, {"credential-field": 1}),
        ("r9 reading 1's text stands, odd spacing", {"o": '{ "password" :"%s",\t"n":1 }' % S}, {"o": '{ "password" :"%s",\t"n":1 }' % M}, {"credential-field": 1}),
        ("r9 reading 1's text stands, two levels", {"o": json.dumps({"n": '{"password":"%s","k":[1,2]}' % S}, separators=(",", ":"))},
         {"o": json.dumps({"n": '{"password":"%s","k":[1,2]}' % M}, separators=(",", ":"))}, {"credential-field": 1}),
    ] + [(name, {"o": f(S)}, {"o": f(M)}, {"credential-field": 1}) for name, f in [
        # the first reading's text stands at every level of embedding, each JSON string judged where it stands
        ("r9 reading 1's text stands, odd spacing inside a compact leaf", lambda v: c({"n": ODD % v})),
        ("r9 reading 1's text stands, odd spacing outside a compact leaf", lambda v: OUT % json.dumps('{"password":"%s","k":[1,2]}' % v)),
        ("r9 reading 1's text stands, odd spacing at both levels", lambda v: OUT % json.dumps(ODD % v)),
        ("r9 reading 1's text stands, odd spacing in a list", lambda v: "[ %s ,  1 ]" % json.dumps(ODD % v)),
        ("r9 reading 1's text stands, odd spacing three levels", lambda v: c({"a": c({"b": ODD % v})})),
    ]]


@pytest.mark.parametrize("x, exact, counts", [
    pytest.param(x, exact, counts, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, exact, counts in _embedded_text_rows()])
def test_embedded_reading_one_text_stands(x, exact, counts):
    y, first = redact_obj(x)
    assert y == exact
    assert dict(first) == counts
    z, second = redact_obj(y)
    assert z == y and dict(second) == {}


# R10: every [REDACTED:unsettled] marker a call adds is counted under `unsettled`. On these rows it is counted
# exactly as often as the result holds more markers than the input, and with no gain there is no such key.

def _embedded_count_rows():
    S = "Zq7Lm2Vt9Xp4Wb8"; S2 = "otherPw99xQ"; N = 48151623; KEEP = "harmless-sibling-71"; MARK = "[REDACTED:unsettled]"
    K = "Kx7Qm2Vt9Lp4Wz8Rb3Nc6Hd1"; K2 = "Jf5Gs8Ty2Uv7Xa4Eb9Mk3Pq6"; K3 = "Zr6Wn1Cd8Fh3Jl5Ot7Sv2Yb9"
    c = lambda v: json.dumps(v, separators=(",", ":"))
    TWO = c({"password=" + S: 1, "password=" + S2: 2, "note": KEEP})                 # two different secret keys in one object
    CLIP = lambda k: "-----BEGIN " + "PRIVATE KEY-----\\n" + k                       # a clipped key behind a literal backslash-n
    ONE = c({"stdout": CLIP(K)})
    def nestn(inner, n):
        o = inner
        for i in range(n): o = {"out": json.dumps(o)}
        o["note"] = KEEP; return o
    CAP = json.loads(nestn({"password": N}, 7)["out"])        # an object whose "out" string runs past the cap
    rows = [   # name, input, hide
     ("r10 two secret keys in one object, one level", {"o": TWO}, [S, S2]),
     ("r10 two secret keys in one object, two levels", {"o": c({"n": TWO})}, [S, S2]),
     ("r10 clipped key, one level", {"o": ONE}, [K]),
     ("r10 clipped key, two levels", {"o": c({"n": ONE})}, [K]),
     ("r10 clipped key, in a list", {"o": c([ONE, 1])}, [K]),
     ("r10 two markers in one leaf", {"o": c({"a": CLIP(K), "b": CLIP(K2)})}, [K, K2]),
     ("r10 three markers in one leaf", {"o": c({"a": CLIP(K), "b": CLIP(K2), "n": c({"d": CLIP(K3)})})}, [K, K2, K3]),
     ("r10 a marker in the input beside a new one", {"o": c({"note": "seen " + MARK, "stdout": CLIP(K)})}, [K]),
     ("r10 a marker in the input beside two new ones", {"o": c({"note": "seen " + MARK, "a": CLIP(K), "b": CLIP(K2)})}, [K, K2]),
     ("r10 three leaves, one marker each", {"a": ONE, "b": c({"stderr": CLIP(K2)}), "c": [c({"d": CLIP(K3)})]}, [K, K2, K3]),
     ("r10 two leaves, one marker each", {"a": ONE, "b": c({"stderr": CLIP(K2)})}, [K, K2]),
     ("r10 a leaf with a marker beside a leaf with a plain hit", {"a": ONE, "b": c({"password": S})}, [K, S]),
     ("r10 the leaf is the top of a list", [ONE, KEEP], [K]),
     ("r10 the input is the leaf", ONE, [K]),
     ("r10 a marker past the cap beside a new one, one string", {"o": c(dict(CAP, stdout=CLIP(K)))}, [N, K]),
     ("r10 a marker past the cap beside two new ones, one string", {"o": c(dict(CAP, a=CLIP(K), b=CLIP(K2)))}, [N, K, K2]),
     # guards: counted on the base already, or nothing to count
     ("r10 guard: past the cap, counted once", nestn({"password": N}, 7), [N]),
     ("r10 guard: a number too long to read, counted once", {"o": '{"password":%d,"n":%s}' % (N, "9" * 5000)}, [N]),
     ("r10 guard: a plain hit writes no marker and no unsettled", {"o": c({"password": S, "note": KEEP})}, [S]),
     ("r10 guard: a marker in the input alone is not counted", {"o": c({"note": "seen " + MARK, "password": S})}, [S]),
     ("r10 guard: nothing hidden, nothing counted", {"o": c({"note": "seen " + MARK, "n": 1})}, []),
    ]
    return [(name, x, [str(h) for h in hide]) for name, x, hide in rows]


@pytest.mark.parametrize("x, hide", [
    pytest.param(x, hide, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, hide in _embedded_count_rows()])
def test_embedded_unsettled_is_counted(x, hide):
    def marks(o):
        if isinstance(o, dict): return sum(marks(k) + marks(v) for k, v in o.items())
        if isinstance(o, list): return sum(marks(v) for v in o)
        return o.count("[REDACTED:unsettled]") if isinstance(o, str) else 0
    y, first = redact_obj(x)
    z, second = redact_obj(y)
    shown = _emb_views(y)
    assert [h for h in hide if h in shown] == []
    gain = marks(y) - marks(x)
    assert first.get("unsettled", 0) == gain
    assert ("unsettled" in first) == (gain > 0)
    assert z == y and not second


# R11: where the two readings of a JSON string each turned one node whole into a marker, of two different kinds,
# reading 1's marker stands and the node is not [REDACTED:unsettled]. In the guard whose want is None no node's
# marker is pinned: only that nothing is readable, the count of `unsettled` and the second call.

def _embedded_whole_marker_rows():
    S = "Zq7Lm2Vt9Xp4Wb8"; S2 = "otherPw99xQ"; KEEP = "harmless-sibling-71"; MARK = "[REDACTED:unsettled]"
    K = "Kx7Qm2Vt9Lp4Wz8Rb3Nc6Hd1"
    c = lambda v: json.dumps(v, separators=(",", ":"))
    CLIP = lambda k: "-----BEGIN " + "PRIVATE KEY-----\\n" + k                       # a clipped key behind a literal backslash-n
    M = lambda kind: "[REDACTED:%s]" % kind
    OR = "sk-or-" + "v1-" + "jOilG13EJmiZn5KVUOy"; GO = "AIza" + "SytRfiUduQ7"; AN = "sk-ant-" + "ajMZbOI7YulBeWabgHED"
    ANU = "sk-ant-" + "a\\u006aMZ\\u0062OI7YulBeWabgHED"          # AN with two letters as JSON unicode escapes
    PB = "57R4NDKwx0q1Tw5NPdMFmIDqFp7hHVC24Zva8Z"; PT = "ydRV+tAEaSnEgOou"
    PEM = "-----BEGIN " + "PRIVATE KEY-----\n" + PB + "/1dP3Yxuc+wcg5PKBFssshpNkg\n" + PT
    rows = [   # name, input, hide, want, counts
     ("r11 vendor key under a credential name", {"o": c({"api_key": GO, "n": 1, "note": KEEP})}, [GO[4:]],
      {"o": c({"api_key": M("google"), "n": 1, "note": KEEP})}, {"google": 1}),
     ("r11 the input is the string, a list on top", c([{"Authorization": OR}]), [OR[9:]],
      c([{"Authorization": M("openrouter")}]), {"openrouter": 1}),
     ("r11 two levels", {"o": c({"n": c({"secret": OR}), "note": KEEP})}, [OR[9:]],
      {"o": c({"n": c({"secret": M("openrouter")}), "note": KEEP})}, {"openrouter": 1}),
     ("r11 in a list inside", {"o": c([{"api_key": OR}, 1])}, [OR[9:]],
      {"o": c([{"api_key": M("openrouter")}, 1])}, {"openrouter": 1}),
     ("r11 the string is a dict key", {c({"token": OR}): 1}, [OR[9:]],
      {c({"token": M("openrouter")}): 1}, {"openrouter": 1}),
     ("r11 a list under a credential name", {"o": c({"set-cookie": [OR, "a=b"]})}, [OR[9:]],
      {"o": json.dumps({"set-cookie": [M("openrouter"), M("credential-field")]})}, {"openrouter": 1, "credential-field": 1}),
     ("r11 two such nodes in one string", {"o": c({"api_key": OR, "token": GO, "note": KEEP})}, [OR[9:], GO[4:]],
      {"o": c({"api_key": M("openrouter"), "token": M("google"), "note": KEEP})}, {"openrouter": 1, "google": 1}),
     ("r11 two strings, one node each", {"a": c({"api_key": OR}), "b": c({"password": AN})}, [OR[9:], AN[7:]],
      {"a": c({"api_key": M("openrouter")}), "b": c({"password": M("anthropic")})}, {"openrouter": 1, "anthropic": 1}),
     ("r11 default separators in the given string", {"o": json.dumps({"api_key": AN, "n": 1})}, [AN[7:]],
      {"o": json.dumps({"api_key": M("anthropic"), "n": 1})}, {"anthropic": 1}),
     ("r11 beside a marker the input held", {"o": c({"note": "seen " + MARK, "api_key": OR})}, [OR[9:]],
      {"o": c({"note": "seen " + MARK, "api_key": M("openrouter")})}, {"openrouter": 1}),
     ("r11 beside a plain hit", {"o": c({"api_key": OR, "db": "password=" + S})}, [OR[9:], S],
      {"o": c({"api_key": M("openrouter"), "db": "password=" + M("credential-assignment")})}, {"openrouter": 1, "credential-assignment": 1}),
     ("r11 private key under a credential name", {"o": c({"cookie": PEM, "n": 1})}, [PB, PT],
      {"o": c({"cookie": M("private-key"), "n": 1})}, {"private-key": 1}),
     ("r11 vendor key and a word under a credential name", {"o": c({"Authorization": OR + " " + S2})}, [OR[9:], S2],
      {"o": c({"Authorization": M("openrouter")})}, {"openrouter": 1}),
     ("r11 escaped vendor key two strings deep, both orders", {"o": c({"n": c({"token": "ZZ"})}).replace("ZZ", ANU)}, ["YulBeWabgHED"],
      {"o": c({"n": c({"token": M("credential-field")})})}, {"credential-field": 1}),
     ("r11 guard: beside a node the readings still disagree on", {"o": c({"api_key": OR, "stdout": CLIP(K)})}, [OR[9:], K],
      None, None),
     ("r11 guard: a word and a vendor key under a credential name", {"o": c({"api_key": S2 + " " + OR})}, [OR[9:], S2],
      {"o": c({"api_key": M("credential-field")})}, {"openrouter": 1, "credential-field": 1}),
     ("r11 guard: no credential name", {"o": c({"note": OR, "n": 1})}, [OR[9:]],
      {"o": c({"note": M("openrouter"), "n": 1})}, {"openrouter": 1}),
    ]
    return [(name, x, [str(h) for h in hide], want, counts) for name, x, hide, want, counts in rows]


@pytest.mark.parametrize("x, hide, want, counts", [
    pytest.param(x, hide, want, counts, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, hide, want, counts in _embedded_whole_marker_rows()])
def test_embedded_whole_markers_reading_one_stands(x, hide, want, counts):
    def marks(o):
        if isinstance(o, dict): return sum(marks(k) + marks(v) for k, v in o.items())
        if isinstance(o, list): return sum(marks(v) for v in o)
        return o.count("[REDACTED:unsettled]") if isinstance(o, str) else 0
    y, first = redact_obj(x)
    z, second = redact_obj(y)
    shown = _emb_views(y)
    assert [h for h in hide if h in shown] == []
    if want is not None:
        assert y == want
        assert dict(first) == counts
    gain = marks(y) - marks(x)
    assert first.get("unsettled", 0) == gain
    assert ("unsettled" in first) == (gain > 0)
    assert z == y and not second


# R11 again, one gap per row: at an inner level, in a name and value record, for a pair of markers without
# credential-field, with the spacing of the given string kept; and per node, beside a node the readings still
# disagree on. What that other node (stdout) reads is not pinned.

def _embedded_whole_marker_rows_more():
    K = "Kx7Qm2Vt9Lp4Wz8Rb3Nc6Hd1"
    c = lambda v: json.dumps(v, separators=(",", ":"))
    CLIP = lambda k: "-----BEGIN " + "PRIVATE KEY-----\\n" + k                       # a clipped key behind a literal backslash-n
    M = lambda kind: "[REDACTED:%s]" % kind
    OR = "sk-or-" + "v1-" + "jOilG13EJmiZn5KVUOy"
    U = lambda s: "".join("\\u%04x" % ord(ch) for ch in s)            # every character as a JSON unicode escape
    TAIL = "gNDGkzbaEhYHfoeM8Irb2/OtbWX2mZWzjAuJ7Zkygx9OhG9UGZ3nc3bj73ZRSfhdqq1LPpBuB/5pqktKo"
    PEMTAIL = TAIL + "\n9:\\n-----END " + "PRIVATE KEY-----"          # the end of a private key, no BEGIN line
    rows = [   # name, input, hide, want, counts
     ("r11 at an inner level: the inner string escaped outside", {"o": '{"n":"' + U(c({"api_key": OR})) + '"}'}, [OR[9:]],
      {"o": json.dumps({"n": c({"api_key": M("openrouter")})})}, {"openrouter": 1}),
     ("r11 a name and value record", {"o": c({"name": "api_key", "value": OR})}, [OR[9:]],
      {"o": c({"name": "api_key", "value": M("openrouter")})}, {"openrouter": 1}),
     ("r11 a name and value record in a list", {"o": c([{"name": "Authorization", "value": OR}, {"name": "x", "value": "y"}])}, [OR[9:]],
      {"o": c([{"name": "Authorization", "value": M("openrouter")}, {"name": "x", "value": "y"}])}, {"openrouter": 1}),
     ("r11 a private key tail behind a flag: no credential-field in the pair", {"o": c(["--token", PEMTAIL])}, [TAIL[:24], TAIL[40:]],
      {"o": c(["--token", M("private-key")])}, {"private-key": 1}),
     ("r11 odd spacing in the given string", {"o": '{ "api_key" :  "' + OR + '" ,\n  "n":1 }'}, [OR[9:]],
      {"o": '{ "api_key" :  "' + M("openrouter") + '" ,\n  "n":1 }'}, {"openrouter": 1}),
     ("r11 a pretty printed string", {"o": json.dumps({"api_key": OR, "n": [1, 2]}, indent=2)}, [OR[9:]],
      {"o": json.dumps({"api_key": M("openrouter"), "n": [1, 2]}, indent=2)}, {"openrouter": 1}),
    ]
    nodes = [   # name, input, key, marker
     ("r11 per node: beside a node the readings still disagree on", {"o": c({"api_key": OR, "stdout": CLIP(K)})}, "api_key", M("openrouter")),
    ]
    return [(name, x, [str(h) for h in hide], want, counts) for name, x, hide, want, counts in rows], nodes


@pytest.mark.parametrize("x, hide, want, counts", [
    pytest.param(x, hide, want, counts, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, hide, want, counts in _embedded_whole_marker_rows_more()[0]])
def test_embedded_whole_markers_more_rows(x, hide, want, counts):
    test_embedded_whole_markers_reading_one_stands(x, hide, want, counts)


@pytest.mark.parametrize("x, key, marker", [
    pytest.param(x, key, marker, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, key, marker in _embedded_whole_marker_rows_more()[1]])
def test_embedded_whole_markers_per_node(x, key, marker):
    y, first = redact_obj(x)
    assert json.loads(y["o"])[key] == marker


# R11 a third time: a pair of markers with neither credential-field nor private-key; per node, with the node that
# stays unsettled first, and at an inner level; and the count of the vendor key in a string that is not reading 1's.
# What that other node (stdout) reads, and which other kinds are counted beside the vendor key, is not pinned.

def _embedded_whole_marker_rows_third():
    K = "Kx7Qm2Vt9Lp4Wz8Rb3Nc6Hd1"
    c = lambda v: json.dumps(v, separators=(",", ":"))
    CLIP = lambda k: "-----BEGIN " + "PRIVATE KEY-----\\n" + k                       # a clipped key behind a literal backslash-n
    M = lambda kind: "[REDACTED:%s]" % kind
    OR = "sk-or-" + "v1-" + "jOilG13EJmiZn5KVUOy"
    U = lambda s: "".join("\\u%04x" % ord(ch) for ch in s)            # every character as a JSON unicode escape
    HOOKID = "TQ83n1kCY9"
    HOOK = "https://hooks.slack.com/" + "services/" + HOOKID[0] + "\\u0051" + HOOKID[2:]   # a webhook address, its second letter as a JSON unicode escape
    MIXED = {"api_key": OR, "stdout": CLIP(K)}
    FLIP = {"stdout": CLIP(K), "api_key": OR}
    rows = [   # name, input, hide, want, counts
     ("r11 a webhook address behind a flag: neither credential-field nor private-key in the pair", {"o": '["--token","' + HOOK + '"]'}, [HOOKID[2:]],
      {"o": json.dumps(["--token", M("credential-assignment")])}, {"slack-webhook": 1, "credential-assignment": 1}),
    ]
    nodes = [   # name, input, hide, path, marker
     ("r11 per node, the other order: the node that stays unsettled comes first", {"o": c(FLIP)}, [OR[9:], K], ["api_key"], M("openrouter")),
     ("r11 per node at an inner level", {"o": c({"n": c(MIXED)})}, [OR[9:], K], ["n", "api_key"], M("openrouter")),
     ("r11 per node at an inner level: the inner string escaped outside", {"o": '{"n":"' + U(c(MIXED)) + '"}'}, [OR[9:], K], ["n", "api_key"], M("openrouter")),
    ]
    counts = [   # name, input, kind, n
     ("r11 the vendor key is counted in the mixed string", {"o": c(MIXED)}, "openrouter", 1),
    ]
    return ([(name, x, [str(h) for h in hide], want, counts) for name, x, hide, want, counts in rows],
            [(name, x, [str(h) for h in hide], path, marker) for name, x, hide, path, marker in nodes], counts)


@pytest.mark.parametrize("x, hide, want, counts", [
    pytest.param(x, hide, want, counts, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, hide, want, counts in _embedded_whole_marker_rows_third()[0]])
def test_embedded_whole_markers_third_rows(x, hide, want, counts):
    test_embedded_whole_markers_reading_one_stands(x, hide, want, counts)


@pytest.mark.parametrize("x, hide, path, marker", [
    pytest.param(x, hide, path, marker, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, hide, path, marker in _embedded_whole_marker_rows_third()[1]])
def test_embedded_whole_markers_per_node_path(x, hide, path, marker):
    y, first = redact_obj(x)
    shown = _emb_views(y)
    assert [h for h in hide if h in shown] == []
    node = y["o"]
    for key in path:
        node = json.loads(node)[key]
    assert node == marker


@pytest.mark.parametrize("x, kind, n", [
    pytest.param(x, kind, n, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, kind, n in _embedded_whole_marker_rows_third()[2]])
def test_embedded_whole_markers_count(x, kind, n):
    y, first = redact_obj(x)
    assert first.get(kind) == n


# R11 a fourth time: a pair in which reading 2 holds the unsettled marker; three strings deep; per node in a list
# beside a node that stays unsettled; and the count of the vendor key in the mixed string at an inner level and in the
# other order. What that other node (stdout) reads, and which other kinds are counted there, is not pinned.

def _embedded_whole_marker_rows_fourth():
    K = "Kx7Qm2Vt9Lp4Wz8Rb3Nc6Hd1"
    c = lambda v: json.dumps(v, separators=(",", ":"))
    CLIP = lambda k: "-----BEGIN " + "PRIVATE KEY-----\\n" + k                       # a clipped key behind a literal backslash-n
    M = lambda kind: "[REDACTED:%s]" % kind
    OR = "sk-or-" + "v1-" + "jOilG13EJmiZn5KVUOy"
    U = lambda s: "".join("\\u%04x" % ord(ch) for ch in s)            # every character as a JSON unicode escape
    MIXED = {"api_key": OR, "stdout": CLIP(K)}
    FLIP = {"stdout": CLIP(K), "api_key": OR}
    END = "7bQz\\u0079Lm3Tw9Rk-----END " + "PRIVATE KEY-----"       # a private key's last line, one letter as a JSON unicode escape
    rows = [   # name, input, hide, want, counts
     ("r11 a key end behind a marker, one string deeper: reading 2 holds the unsettled marker", {"o": c({"n": '["","[REDACTED:x]=' + END + '",""]'})},
      ["7bQz", "Lm3Tw9Rk"], {"o": json.dumps({"n": json.dumps(["", M("private-key"), ""])})}, {"orphan-value": 1, "private-key": 1}),
     ("r11 three strings deep", {"o": c({"n": c({"m": c({"api_key": OR})})})}, [OR[9:]],
      {"o": c({"n": c({"m": c({"api_key": M("openrouter")})})})}, {"openrouter": 1}),
     ("r11 three strings deep, the innermost string escaped", {"o": c({"n": '{"m":"' + U(c({"api_key": OR})) + '"}'})}, [OR[9:]],
      {"o": json.dumps({"n": json.dumps({"m": c({"api_key": M("openrouter")})})})}, {"openrouter": 1}),
    ]
    nodes = [   # name, input, hide, path, marker
     ("r11 per node in a list: the unsettled node comes after", {"o": c([{"api_key": OR}, {"stdout": CLIP(K)}])}, [OR[9:], K], [0, "api_key"], M("openrouter")),
     ("r11 per node in a list: the unsettled node comes first", {"o": c([{"stdout": CLIP(K)}, {"api_key": OR}])}, [OR[9:], K], [1, "api_key"], M("openrouter")),
     ("r11 per node in a list under a name", {"o": c({"items": [{"api_key": OR}, {"stdout": CLIP(K)}]})}, [OR[9:], K], ["items", 0, "api_key"], M("openrouter")),
    ]
    counts = [   # name, input, kind, n
     ("r11 the vendor key is counted once in the mixed string at an inner level", {"o": c({"n": c(MIXED)})}, "openrouter", 1),
     ("r11 the vendor key is counted once in the mixed string, the other order", {"o": c(FLIP)}, "openrouter", 1),
    ]
    return ([(name, x, [str(h) for h in hide], want, counts) for name, x, hide, want, counts in rows],
            [(name, x, [str(h) for h in hide], path, marker) for name, x, hide, path, marker in nodes], counts)


@pytest.mark.parametrize("x, hide, want, counts", [
    pytest.param(x, hide, want, counts, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, hide, want, counts in _embedded_whole_marker_rows_fourth()[0]])
def test_embedded_whole_markers_fourth_rows(x, hide, want, counts):
    test_embedded_whole_markers_reading_one_stands(x, hide, want, counts)


@pytest.mark.parametrize("x, hide, path, marker", [
    pytest.param(x, hide, path, marker, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, hide, path, marker in _embedded_whole_marker_rows_fourth()[1]])
def test_embedded_whole_markers_per_node_steps(x, hide, path, marker):
    y, first = redact_obj(x)
    shown = _emb_views(y)
    assert [h for h in hide if h in shown] == []
    node = y["o"]
    for step in path:
        node = (json.loads(node) if isinstance(node, str) else node)[step]
    assert node == marker


@pytest.mark.parametrize("x, kind, n", [
    pytest.param(x, kind, n, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, kind, n in _embedded_whole_marker_rows_fourth()[2]])
def test_embedded_whole_markers_count_more(x, kind, n):
    test_embedded_whole_markers_count(x, kind, n)


# R12 and R13: when an embedded string is read both ways, what reading 2 may put in, and a rewrite that is no JSON any
# more. The first list is (name, input, hide), the second (name, input, want). Made-up values only.

def _embedded_shifted_rows():
    Z = "Zq7Kd93Lmx"; KEY = "MIIEvQIBADANBgkqhkiG" + "9w0BAQEFAASC"; U = "[REDACTED:unsettled]"
    A, B, E = "password\\u003d'aaaaaa", "' ", "' done"
    LIST = '["%s",["%s","xx://u:pa","%s@h","%s"],"x","%s"]' % (A, B, Z, A, B)
    DICT = '{"a":"%s","i":{"q":"%s","u":"xx://u:pa","k":"%s@h","z":"%s"},"x":"x","y":"%s"}' % (A, B, Z, A, B)
    PEM = ["export password='abc", [E, "-----BEGIN PRIVATE " + "KEY-----", KEY, "-----END PRIVATE " + "KEY-----", "export password='abc"], "c", "x", E]
    SHIFT = [
     ("r12 a list flattened into its neighbour", {"o": LIST}, [Z]),
     ("r12 the same as a bare string", LIST, [Z]),
     ("r12 the node reading 1 left is a number", {"o": LIST.replace('"x"', "7")}, [Z]),
     ("r12 the node reading 1 left is a list", {"o": LIST.replace('"x"', "[7]")}, [Z]),
     ("r12 an object flattened into its neighbour", {"o": DICT}, [Z]),
     ("r12 an object, the node reading 1 left is a number", {"o": DICT.replace('"x":"x"', '"x":3')}, [Z]),
     ("r12 one string deeper", {"o": json.dumps({"r": LIST})}, [Z]),
     ("r12 the quotes are escapes too", {"o": LIST.replace("'", "\\u0027")}, [Z]),
     ("r12 a pretty printed private key as a list of lines", {"o": json.dumps(PEM, indent=1)}, [KEY]),
     ("r12 the neighbour that moves in holds a marker of its own", {"o": '["%s",["%s","xx://u:pa","%s@h token=abcdef12 ","%s"],"x","%s"]' % (A, B, Z, A, B)}, [Z]),
     ("r12 a name in an object that moves in", {"o": '{"a":"%s","i":{"q":"%s","xx://u:pa":"v","%s@h":"w","z":"%s"},"x":"x","y":"%s"}' % (A, B, Z, A, B)}, [Z]),
    ]
    COUNTS = {"password=": 12, "token=": 3}
    WHOLE = [
     ("r13 the smallest", {"o": '["token=",10,"x",{"token":1}]'}, {"o": U}),
     ("r13 search counts beside a number under a credential name, pretty printed", {"o": json.dumps({"counts": COUNTS, "config": {"password": 8812345}}, indent=2)}, {"o": U}),
     ("r13 one string deeper", {"o": json.dumps({"r": '["token=",10,"x",{"token":1}]'})}, {"o": json.dumps({"r": U})}),
     ("r13 a rewrite that parses stands", {"o": json.dumps({"n": 1, "config": {"password": 8812345}}, indent=2)},
      {"o": json.dumps({"n": 1, "config": {"password": "[REDACTED:credential-field]"}})}),
     ("r13 a rewrite the text patterns hide in and that parses stands", {"o": json.dumps([{"password": 7}, "password='aaaaaa", "' "], indent=1)},
      {"o": json.dumps([{"password": "[REDACTED:credential-field]"}, "password='[REDACTED:credential-assignment]' "])}),
    ]
    return SHIFT, WHOLE


# R12: reading 2's node is taken only when it is the given node with pieces hidden and nothing added; else that node
# becomes the unsettled marker. Pinned here: a value the text patterns moved to another place is not shown.
@pytest.mark.parametrize("x, hide", [
    pytest.param(x, hide, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, hide in _embedded_shifted_rows()[0]])
def test_embedded_reading_two_is_the_given_node(x, hide):
    y, _ = redact_obj(x)
    s = json.dumps(y)
    assert [h for h in hide if h in s] == []
    assert redact_obj(y)[0] == y


# R13: where the text patterns hide something in the rewrite of a walked string and the result is no JSON any more, the
# string becomes the unsettled marker. A rewrite that still parses stands.
@pytest.mark.parametrize("x, want", [
    pytest.param(x, want, id=re.sub("[^A-Za-z0-9]+", "-", name).strip("-"))
    for name, x, want in _embedded_shifted_rows()[1]])
def test_embedded_rewrite_must_parse(x, want):
    y, _ = redact_obj(x)
    assert y == want
    assert redact_obj(y)[0] == y
