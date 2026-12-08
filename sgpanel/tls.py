"""Certificado TLS autofirmado y huella SHA-256 (SPEC §3)."""

from __future__ import annotations

import datetime as dt
import ipaddress
import socket
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CERT_FILE = "cert.pem"
KEY_FILE = "key.pem"
FINGERPRINT_FILE = "cert-fingerprint.txt"

VALIDITY_DAYS = 825


@dataclass(frozen=True)
class CertInfo:
    cert_path: Path
    key_path: Path
    fingerprint: str  # "AA:BB:..." (hex SHA-256 del DER, como openssl -fingerprint)


def local_ips() -> list[str]:
    """IPs de la máquina + loopback, para las SAN del certificado."""
    found: set[str] = {"127.0.0.1", "::1"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            addr = str(info[4][0])
            if "%" in addr:  # IPv6 con scope (fe80::1%eth0)
                addr = addr.split("%", 1)[0]
            found.add(addr)
    except OSError:
        pass
    return sorted(found)


def _san_entries() -> list[x509.GeneralName]:
    entries: list[x509.GeneralName] = [x509.DNSName("localhost")]
    for addr in local_ips():
        try:
            entries.append(x509.IPAddress(ipaddress.ip_address(addr)))
        except ValueError:
            continue
    return entries


def format_fingerprint(digest: bytes) -> str:
    return ":".join(f"{byte:02X}" for byte in digest)


def generate_cert(cert_path: Path, key_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "SimpleGroup Panel"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "SimpleGroup Panel (self-signed)"),
        ]
    )
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=VALIDITY_DAYS))
        .add_extension(x509.SubjectAlternativeName(_san_entries()), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )

    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_bytes = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    key_path.write_bytes(key_bytes)
    try:
        key_path.chmod(0o600)
    except OSError:  # Windows sin permisos POSIX
        pass
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def cert_fingerprint(cert_path: str | Path) -> str:
    """Huella SHA-256 del certificado, formato openssl (`AA:BB:...`)."""
    cert = x509.load_pem_x509_certificate(Path(cert_path).read_bytes())
    return format_fingerprint(cert.fingerprint(hashes.SHA256()))


def ensure_cert(data_dir: str | Path) -> CertInfo:
    """Devuelve el certificado existente o genera uno nuevo y guarda la huella."""
    data = Path(data_dir)
    data.mkdir(parents=True, exist_ok=True)
    cert_path = data / CERT_FILE
    key_path = data / KEY_FILE
    if not cert_path.is_file() or not key_path.is_file():
        generate_cert(cert_path, key_path)
    fingerprint = cert_fingerprint(cert_path)
    (data / FINGERPRINT_FILE).write_text(fingerprint + "\n", encoding="utf-8")
    return CertInfo(cert_path=cert_path, key_path=key_path, fingerprint=fingerprint)


def fingerprint_matches(cert_path: str | Path, expected: str) -> bool:
    return cert_fingerprint(cert_path).upper() == expected.strip().upper()
