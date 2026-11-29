import os
import ssl
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class TlsCertificate:
    server_context: ssl.SSLContext
    client_context: ssl.SSLContext
    certificate_path: Path


@contextmanager
def tls_certificate(
    *, prefix: str = "relay-tls-", dns_names: tuple[str, ...] = (),
) -> Iterator[TlsCertificate]:
    with TemporaryDirectory(prefix=prefix) as directory:
        certificate = Path(directory) / "certificate.pem"
        key = Path(directory) / "key.pem"
        subject_alt_names = ",".join(("IP:127.0.0.1", *(f"DNS:{name}" for name in dns_names)))
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "ec",
                "-pkeyopt", "ec_paramgen_curve:prime256v1", "-noenc", "-batch",
                "-config", os.devnull, "-subj", f"/CN=relay-test-{uuid4().hex}", "-days", "1",
                "-addext", f"subjectAltName={subject_alt_names}",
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
