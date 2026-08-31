# ssl_bootstrap.py
#
# On a network with a TLS-interception proxy (e.g. a corporate network),
# outbound HTTPS calls fail certificate verification unless the app trusts
# the proxy's root CA. truststore.inject_into_ssl() (called separately,
# see app.py/webapp/main.py) fixes this for anything going through
# Python's ssl module (requests/urllib3 - covers rag/consensus_client.py).
# It does NOT cover libraries with their own independent TLS stack -
# yfinance uses curl_cffi (real libcurl bindings, bypassing Python's ssl
# module entirely), which needs its CA bundle supplied a different way:
# via the SSL_CERT_FILE/CURL_CA_BUNDLE env var, checked once at import
# time. This module exports the OS-trusted certificate stores to a PEM
# bundle and points curl_cffi at it, before anything imports it.
#
# Windows-only (ssl.enum_certificates is a Windows-specific stdlib API);
# a no-op elsewhere, where curl_cffi's own certifi/OS-default fallback is
# typically sufficient.

import atexit
import os
import platform
import ssl
import tempfile


def ensure_ca_bundle_for_curl_cffi() -> None:
    if platform.system() != "Windows":
        return

    if os.environ.get("SSL_CERT_FILE") or os.environ.get("CURL_CA_BUNDLE"):
        return  # already configured (e.g. by the user's environment)

    der_certs = []
    for store in ("ROOT", "CA"):
        try:
            der_certs.extend(cert for cert, encoding, _ in ssl.enum_certificates(store) if encoding == "x509_asn")
        except OSError:
            continue

    if not der_certs:
        return

    fd, path = tempfile.mkstemp(prefix="moddoc_ca_bundle_", suffix=".pem")

    with os.fdopen(fd, "wb") as f:
        for der in der_certs:
            f.write(ssl.DER_cert_to_PEM_cert(der).encode("ascii"))

    os.environ["SSL_CERT_FILE"] = path
    os.environ["CURL_CA_BUNDLE"] = path

    atexit.register(lambda: os.path.exists(path) and os.remove(path))
