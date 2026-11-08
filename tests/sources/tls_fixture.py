import os
import ssl
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory


@dataclass(frozen=True, slots=True)
class TlsCertificate:
    server_context: ssl.SSLContext
    client_context: ssl.SSLContext
    certificate_path: Path


@contextmanager
def tls_certificate(*, prefix: str = "relay-tls-") -> Iterator[TlsCertificate]:
    with TemporaryDirectory(prefix=prefix) as directory:
        certificate = Path(directory) / "certificate.pem"
        key = Path(directory) / "key.pem"
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "ec",
                "-pkeyopt", "ec_paramgen_curve:prime256v1", "-noenc", "-batch",
                "-config", os.devnull, "-subj", "/CN=relay-test-loopback", "-days", "1",
                "-addext", "subjectAltName=IP:127.0.0.1",
                "-addext", "basicConstraints=critical,CA:TRUE",
                "-addext", "keyUsage=critical,digitalSignature,keyCertSign",
                "-addext", "extendedKeyUsage=serverAuth",
                "-addext", "subjectKeyIdentifier=hash",
                "-keyout", str(key), "-out", str(certificate),
            ],
            check=True, capture_output=True, timeout=10,
        )
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(certificate, key)
        client_context = ssl.create_default_context(cafile=str(certificate))
        yield TlsCertificate(server_context, client_context, certificate)
