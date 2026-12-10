"""HTTPS for the web page: certificate files, a self-signed certificate, and the TLS context."""
import os
import socket
import ssl
import subprocess


class Tls:
    def __init__(self, data_dir):
        self.dir = os.path.join(data_dir, "tls")
        self.cert = os.path.join(self.dir, "cert.pem")
        self.key = os.path.join(self.dir, "key.pem")

    def have(self):
        return os.path.isfile(self.cert) and os.path.isfile(self.key)

    def context(self, cert=None, key=None):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert or self.cert, key or self.key)
        return ctx

    @staticmethod
    def local_ips():
        ips = set()
        try:
            out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout
            ips.update(x for x in out.split() if ":" not in x or not x.startswith("fe80"))
        except Exception:
            pass
        ips.add("127.0.0.1")
        return sorted(ips)

    def generate(self):
        """A self-signed certificate for this machine's name and every address, valid 10 years."""
        host = socket.gethostname()
        names = ["DNS:" + host, "DNS:localhost"]
        try:
            fq = socket.getfqdn()
            if fq and fq != host and "." in fq:
                names.append("DNS:" + fq)
        except Exception:
            pass
        names += ["IP:" + ip for ip in self.local_ips()]
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        ck, kk = self.cert + ".new", self.key + ".new"
        r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "3650",
                            "-subj", "/CN=%s/O=TRex Traffic Tester" % host, "-addext", "subjectAltName=" + ",".join(names),
                            "-keyout", kk, "-out", ck], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise ValueError("Could not create a certificate: %s" % (r.stderr.strip().splitlines() or ["openssl failed"])[-1])
        self._install(ck, kk)
        return self.info()

    def upload(self, cert_pem, key_pem):
        cert_pem, key_pem = str(cert_pem or "").strip(), str(key_pem or "").strip()
        if "BEGIN CERTIFICATE" not in cert_pem:
            raise ValueError("Paste the certificate in PEM format (it starts with -----BEGIN CERTIFICATE-----)")
        if "PRIVATE KEY" not in key_pem:
            raise ValueError("Paste the private key in PEM format (-----BEGIN PRIVATE KEY-----), without a passphrase")
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        ck, kk = self.cert + ".new", self.key + ".new"
        for path, text in ((ck, cert_pem), (kk, key_pem)):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(text + "\n")
        try:
            self.context(ck, kk)
        except Exception as e:
            for p in (ck, kk):
                os.remove(p)
            why = getattr(e, "reason", None) or str(e)
            raise ValueError("The certificate and key cannot be used together (%s). Is the key encrypted, or from "
                             "another certificate?" % why)
        self._install(ck, kk)
        return self.info()

    def _install(self, ck, kk):
        os.chmod(kk, 0o600)
        os.chmod(ck, 0o644)
        os.replace(kk, self.key)
        os.replace(ck, self.cert)

    def info(self):
        if not self.have():
            return None
        try:
            d = ssl._ssl._test_decode_cert(self.cert)          # CPython helper; only for display
        except Exception:
            return {"error": "The certificate file cannot be read"}
        flat = lambda x: ", ".join("%s=%s" % kv for rdn in x for kv in rdn)
        names = [v for _, v in d.get("subjectAltName", ())]
        return {"subject": flat(d.get("subject", ())), "issuer": flat(d.get("issuer", ())),
                "self_signed": d.get("subject") == d.get("issuer"), "not_after": d.get("notAfter"),
                "expires": ssl.cert_time_to_seconds(d["notAfter"]) if d.get("notAfter") else None, "names": names}
