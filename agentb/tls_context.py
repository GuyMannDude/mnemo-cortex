"""The one TLS context every httpx call in agentb passes as verify=.

No agentb imports, on purpose: watcher.py and refresher.py are run as plain
scripts (cli.py starts them by path; the watcher's systemd example uses
/usr/bin/python3), where the agentb package may not be installed, and they
import this file as a sibling. agentb.providers re-exports the helper.
"""
import functools
import ssl

import httpx


@functools.cache
def shared_ssl_context() -> ssl.SSLContext:
    """The one TLS context every httpx client and one-shot call in agentb
    passes as verify= (providers, server, Jev, CLI, doctor, health, watcher,
    refresher).

    httpx builds a fresh context for every client it constructs, a one-shot
    httpx.get/post included, loading the whole CA bundle synchronously: ~4 ms
    on Linux, ~200 ms on the Windows host (#7667), on every call. This is the
    exact call httpx makes for verify=True, so SSL_CERT_FILE / SSL_CERT_DIR /
    certifi still decide the CA source, read once per process instead.
    Built on first use; the server builds it at startup, before serving.
    """
    return httpx.create_ssl_context()
