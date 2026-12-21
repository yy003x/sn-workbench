import hashlib
import os
import plistlib
import ssl
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from requests.certs import where as public_tls_bundle

from apps.api.expert_store import ExpertError


SECURITY = "/usr/bin/security"
SSL_POLICY = bytes.fromhex("2a864886f763640103")  # CSSMOID_APPLE_TP_SSL
SSL_SERVER_POLICY = SSL_POLICY + b"\x01"


def permits_tls(entry):
    rules = entry.get("trustSettings", [])
    if not rules:
        return True  # Apple 的空设置表示无约束的 trustRoot。
    allowed = False
    for rule in rules:
        policy = rule.get("kSecTrustSettingsPolicy")
        if policy not in (None, SSL_POLICY, SSL_SERVER_POLICY):
            continue
        if rule.get("kSecTrustSettingsPolicyName") not in (None, "ssl", "sslServer"):
            continue
        if (rule.keys() - {"kSecTrustSettingsPolicy", "kSecTrustSettingsPolicyName", "kSecTrustSettingsResult"}
                or rule.get("kSecTrustSettingsResult", 1) not in (1, 2)):
            # PEM 无法表达按应用、主机或用途限制的授权，也不能覆盖显式拒绝。
            return False
        allowed = True
    return allowed


def trust_domain(directory, domain):
    path = directory / (domain + ".plist")
    flags = {"system": ["-s"], "admin": ["-d"], "user": []}[domain]
    result = subprocess.run([SECURITY, "trust-settings-export", *flags, str(path)], capture_output=True,
                            env={**os.environ, "LC_ALL": "C"}, timeout=10)
    if result.returncode and b"No Trust Settings were found" in result.stderr:
        return {}
    result.check_returncode()
    return plistlib.loads(path.read_bytes())["trustList"]


def system_ca_bundle(scratch):
    if sys.platform != "darwin":
        return None
    try:
        with TemporaryDirectory(dir=scratch) as temp:
            system = trust_domain(Path(temp), "system")
            admin = trust_domain(Path(temp), "admin")
            enabled = subprocess.run([SECURITY, "user-trust-settings-enable"], capture_output=True, timeout=10,
                                     env={**os.environ, "LC_ALL": "C"}, check=True).stdout.strip()
            if enabled not in (b"User-level Trust Settings are Enabled", b"User-level Trust Settings are Disabled"):
                raise ValueError("无法确定用户信任域状态")
            user = trust_domain(Path(temp), "user") if enabled.endswith(b"Enabled") else {}
        # 公共锚须同时属于 TLS CA 清单和 Apple 信任域。私有锚只来自本机的显式授权。
        public_store = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        public_store.load_verify_locations(cafile=public_tls_bundle())
        public = set(public_store.get_ca_certs(binary_form=True))
        lookup = subprocess.run([SECURITY, "find-certificate", "-a", "-p"], capture_output=True, timeout=10)
        local = []
        if lookup.returncode:
            if lookup.returncode != (-25300 & 255):  # errSecItemNotFound
                lookup.check_returncode()
        elif lookup.stdout.strip():
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_verify_locations(cadata=lookup.stdout.decode("ascii"))
            local = context.get_ca_certs(binary_form=True)
        accepted = []
        for der in sorted(public.union(local)):
            key = hashlib.sha1(der, usedforsecurity=False).hexdigest().upper()  # Apple 信任表的证书标识
            domains = [d[key] for d in (system, admin, user) if key in d]
            if domains and all(permits_tls(entry) for entry in domains) and (key in admin or key in user or der in public):
                accepted.append(ssl.DER_cert_to_PEM_cert(der))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, plistlib.InvalidFileException) as exc:
        raise ExpertError("无法核验 macOS TLS 信任设置，请检查钥匙串或配置 SSL_CERT_FILE", 503) from exc
    if not accepted:
        raise ExpertError("没有可导出的 TLS 信任锚，请核对 SSL_CERT_FILE", 503)
    target = scratch / "system-ca.pem"
    with target.open("x", encoding="ascii") as stream:
        target.chmod(0o600)
        stream.writelines(accepted)
    return target


def configure_tls(name, scratch, env):
    if configured := env.get("SSL_CERT_FILE"):
        ca = Path(configured).expanduser().resolve()
        if not ca.is_file():
            raise ExpertError("SSL_CERT_FILE 必须指向可读的 CA 文件", 503)
    else:
        ca = system_ca_bundle(scratch)
    if ca:
        env["SSL_CERT_FILE"] = str(ca)
        if name == "pi":
            env.update(NODE_OPTIONS="--use-openssl-ca", SSL_CERT_DIR=os.devnull)
    return ca
