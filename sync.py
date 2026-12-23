#!/usr/bin/env python3
"""Stateless sync of upstream Docker images to Huawei Cloud SWR.

Pure Python 3 standard library (no skopeo / docker / pip needed).

For each "<upstream:tag> <swr-name>" line in images.txt:
  1. Resolve upstream manifest digest (optionally for SYNC_ARCH, default amd64).
  2. Compare with SWR <org>/<name>:<tag> and immutable <tag>-sha<digest12>.
  3. If different, stream missing blobs and PUT the exact manifest bytes to SWR.
  4. Always ensure immutable tag "<tag>-sha<digest12>" points to the same manifest.

Env vars:
  SWR_REGISTRY   default swr.cn-east-3.myhuaweicloud.com
  SWR_ORG        default ymjake
  SWR_USERNAME   SWR long-term login username
  SWR_PASSWORD   SWR long-term login password
  UPSTREAM_MIRROR  optional Docker Hub mirror, e.g. https://proxy.vvvv.ee
  SYNC_ARCH      default amd64; set empty "" to copy all architectures
  DRY_RUN        1 = only print what would be done
"""
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

REGISTRY = os.environ.get("SWR_REGISTRY", "swr.cn-east-3.myhuaweicloud.com").rstrip("/")
ORG = os.environ.get("SWR_ORG", "ymjake")
USER = os.environ.get("SWR_USERNAME", "")
PASSWORD = os.environ.get("SWR_PASSWORD", "")
MIRROR = os.environ.get("UPSTREAM_MIRROR", "").rstrip("/")
SYNC_ARCH = os.environ.get("SYNC_ARCH", "amd64").strip()
DRY_RUN = os.environ.get("DRY_RUN", "") == "1"
ROOT = os.path.dirname(os.path.abspath(__file__))

UA = "Docker-Client/29.10.2 (windows)"
ACCEPT = ", ".join([
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.oci.image.manifest.v1+json",
])
TIMEOUT = 90
RETRIES = 3
# Bypass HTTP_PROXY/HTTPS_PROXY from the host: CI runners and local shells may
# have stale proxies that break registry connections.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log(msg):
    print(msg, flush=True)


def load_local_swr_cred():
    """On Windows, reuse credentials saved by `docker login` if env vars are unset."""
    global USER, PASSWORD
    if USER and PASSWORD or sys.platform != "win32":
        return
    try:
        import ctypes
        import ctypes.wintypes as w

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", w.DWORD), ("dwHighDateTime", w.DWORD)]

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [
                ("Flags", w.DWORD), ("Type", w.DWORD),
                ("TargetName", ctypes.c_wchar_p), ("Comment", ctypes.c_wchar_p),
                ("LastWritten", FILETIME), ("CredentialBlobSize", w.DWORD),
                ("CredentialBlob", ctypes.c_void_p), ("Persist", w.DWORD),
                ("AttributeCount", w.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", ctypes.c_wchar_p), ("UserName", ctypes.c_wchar_p),
            ]

        adv = ctypes.windll.advapi32
        adv.CredReadW.argtypes = [ctypes.c_wchar_p, w.DWORD, w.DWORD,
                                  ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
        adv.CredReadW.restype = w.BOOL
        p = ctypes.POINTER(CREDENTIAL)()
        target = "LegacyGeneric:target=" + REGISTRY
        if not adv.CredReadW(target, 1, 0, ctypes.byref(p)):
            return
        c = p.contents
        user = c.UserName
        blob = ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize)
        # Docker Desktop stores UTF-8; some tools store UTF-16LE.
        if len(blob) >= 2 and blob[1::2].count(0) > len(blob) // 4:
            passwd = blob.decode("utf-16-le")
        else:
            passwd = blob.decode("utf-8")
        adv.CredFree(ctypes.cast(p, ctypes.c_void_p))
        USER = USER or user
        PASSWORD = PASSWORD or passwd
        log("loaded SWR credentials from Windows Credential Manager")
    except Exception as e:
        log("local credential lookup skipped: %s" % e)


class Registry:
    def __init__(self, host, username="", password=""):
        self.host = host
        self.username = username
        self.password = password
        self.tokens = {}

    def base(self, path):
        return "https://%s/v2/%s" % (self.host, path.lstrip("/"))

    def token(self, challenge, scope):
        key = (challenge, scope)
        if key in self.tokens:
            return self.tokens[key]
        m = re.search(r'realm="([^"]+)"', challenge)
        if not m:
            raise RuntimeError("unsupported auth challenge: " + challenge)
        realm = m.group(1)
        svc = re.search(r'service="([^"]+)"', challenge)
        params = []
        if svc:
            params.append(("service", svc.group(1)))
        if scope:
            params.append(("scope", scope))
        url = realm + ("?" + urllib.parse.urlencode(params) if params else "")
        headers = {"User-Agent": UA}
        if self.username and self.password:
            raw = ("%s:%s" % (self.username, self.password)).encode("utf-8")
            import base64
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
        with OPENER.open(urllib.request.Request(url, headers=headers), timeout=TIMEOUT) as r:
            data = json.load(r)
        tok = data.get("token") or data.get("access_token")
        if not tok:
            raise RuntimeError("no token in auth response from " + realm)
        self.tokens[key] = tok
        return tok

    def request(self, path, method="GET", headers=None, data=None, scope=None, retry=True):
        url = self.base(path)
        hdr = {"User-Agent": UA, "Accept": ACCEPT}
        if headers:
            hdr.update(headers)
        if data is not None and "Content-Type" not in hdr:
            hdr["Content-Type"] = "application/octet-stream"
        req = urllib.request.Request(url, data=data, headers=hdr, method=method)
        try:
            with OPENER.open(req, timeout=TIMEOUT) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            if e.code == 401 and "Bearer" in e.headers.get("WWW-Authenticate", ""):
                chal = e.headers["WWW-Authenticate"]
                sc = scope or ("repository:%s:pull,push" % path.split("/manifests/")[0].split("/blobs/")[0]
                               if ("/manifests/" in path or "/blobs/" in path) else "")
                if "scope=" not in chal and sc:
                    chal += ',scope="%s"' % sc
                tok = self.token(chal, sc)
                hdr["Authorization"] = "Bearer " + tok
                return self.request(path, method, hdr, data, sc, retry)
            if retry and e.code in (429, 500, 502, 503, 504):
                time.sleep(2)
                return self.request(path, method, headers, data, scope, False)
            log("  HTTP %d on %s %s://%s/%s: %s" % (
                e.code, method, "https", self.host, path.lstrip("/"),
                e.read()[:300].decode("utf-8", "replace").strip()))
            raise
        except urllib.error.URLError as e:
            if retry:
                log("  network retry after %s (%s)" % (type(e).__name__, e.reason))
                time.sleep(3)
                return self.request(path, method, headers, data, scope, False)
            raise

    def head_ok(self, path, scope=None):
        try:
            st, _, _ = self.request(path, method="HEAD", scope=scope)
            return st == 200
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
            raise

    def manifest(self, repo, ref, scope=None):
        """Return (raw_bytes, media_type, digest)."""
        st, hdr, raw = self.request("%s/manifests/%s" % (repo, ref), scope=scope)
        mt = hdr.get("Content-Type", "").split(";")[0].strip()
        return raw, mt, "sha256:" + hashlib.sha256(raw).hexdigest()

    def blob_exists(self, repo, digest):
        return self.head_ok("%s/blobs/%s" % (repo, digest))

    def upload_blob_file(self, repo, digest, filepath, size):
        if self.blob_exists(repo, digest):
            return
        st, hdr, _ = self.request("%s/blobs/uploads/" % repo, method="POST")
        loc = hdr.get("Location", "")
        if not loc:
            raise RuntimeError("upload location missing (status %d)" % st)
        if loc.startswith("/"):
            loc = "https://%s%s" % (self.host, loc)
        elif not loc.startswith("https://"):
            loc = "https://%s/v2/%s" % (self.host, loc.lstrip("/"))
        sep = "&" if "?" in loc else "?"
        put_url = loc + sep + "digest=" + urllib.parse.quote(digest, safe=":")
        hdr = {"Content-Type": "application/octet-stream", "Content-Length": str(size)}
        # Bearer auth for the upload URL
        tok = self.tokens.get(("upload", repo))
        if not tok:
            chal = 'Bearer realm=""'  # placeholder; reuse token from blob_exists/manifest
            for key, value in self.tokens.items():
                tok = value
                break
        if tok:
            hdr["Authorization"] = "Bearer " + tok
        req = urllib.request.Request(put_url, data=open(filepath, "rb"), headers=hdr, method="PUT")
        with OPENER.open(req, timeout=300) as r:
            if r.status not in (200, 201, 202):
                raise RuntimeError("blob upload failed: %d" % r.status)

    def put_manifest(self, repo, tag, raw, media_type):
        hdr = {"Content-Type": media_type or "application/vnd.docker.distribution.manifest.v2+json"}
        self.request("%s/manifests/%s" % (repo, tag), method="PUT", headers=hdr, data=raw)


def is_dockerhub(src):
    first = src.split("/", 1)[0]
    return "." not in first and ":" not in first and first != "localhost"


def upstream_registry(src):
    repo = src.rsplit(":", 1)[0] if ":" in src.rsplit("/", 1)[-1] else src
    if MIRROR and is_dockerhub(src):
        m = MIRROR.split("://", 1)[-1]
        return Registry(m), repo
    return Registry("registry-1.docker.io" if is_dockerhub(src) else src.split("/", 1)[0]), repo


def select_manifest(up, repo, tag):
    """Return (raw_single_or_index_bytes, media_type, digest, referenced_descriptors)."""
    raw, mt, dig = up.manifest(repo, tag)
    doc = json.loads(raw)
    if "manifests" in doc and SYNC_ARCH:
        chosen = None
        for item in doc["manifests"]:
            plat = item.get("platform", {})
            if plat.get("architecture") == SYNC_ARCH and plat.get("os") == "linux":
                chosen = item["digest"]
                break
        if not chosen:
            raise RuntimeError("no %s/linux manifest in %s:%s" % (SYNC_ARCH, repo, tag))
        log("  index %s -> selecting %s" % (dig[:19], chosen[:19]))
        raw, mt, dig = up.manifest(repo, chosen)
        doc = json.loads(raw)
    return raw, mt, dig, doc


def descriptors(doc):
    out = []
    if "config" in doc:
        out.append(doc["config"])
    for layer in doc.get("layers", []):
        out.append(layer)
    return out


def download_blob(up, repo, desc, tmpdir, idx):
    digest, size = desc["digest"], int(desc.get("size", 0))
    path = os.path.join(tmpdir, "blob-%d" % idx)
    hdr = {"Accept": "*/*"}
    for attempt in range(RETRIES):
        try:
            _, _, data = up.request("%s/blobs/%s" % (repo, digest), headers=hdr)
            if hashlib.sha256(data).hexdigest() != digest.split(":", 1)[1]:
                raise RuntimeError("sha256 mismatch: " + digest)
            with open(path, "wb") as f:
                f.write(data)
            return path, len(data)
        except Exception as e:
            log("  blob %s attempt %d error: %s" % (digest[:19], attempt + 1, e))
            if attempt == RETRIES - 1:
                raise
            time.sleep(2)


def sync_one(src, name):
    tag = src.rsplit(":", 1)[1] if ":" in src.rsplit("/", 1)[-1] else "latest"
    up, up_repo = upstream_registry(src)
    swr_repo = "%s/%s" % (ORG, name)
    dst = "%s:%s" % (swr_repo, tag)
    log("== %s -> %s" % (src, dst))

    raw, mt, up_digest, doc = select_manifest(up, up_repo, tag)
    short = up_digest.split(":", 1)[1][:12]
    pin_tag = "%s-sha%s" % (tag, short)
    pinned = "%s:%s" % (swr_repo, pin_tag)
    swr = Registry(REGISTRY, USER, PASSWORD)

    try:
        _, _, dst_digest = swr.manifest(swr_repo, tag)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        dst_digest = None

    if dst_digest == up_digest:
        log("  SKIP unchanged (%s)" % short)
    elif DRY_RUN:
        log("  DRY  copy -> %s" % dst)
    else:
        log("  SYNC manifest %s (%d bytes)" % (up_digest[:19], len(raw)))
        # Collect child manifests for multi-arch (SYNC_ARCH empty)
        children = []
        if "manifests" in doc and not SYNC_ARCH:
            children = [(m["digest"], m.get("mediaType", mt)) for m in doc["manifests"]]
        with tempfile.TemporaryDirectory(prefix="swrsync-") as tmpdir:
            to_copy = [doc]
            for child_digest, _ in children:
                child_raw, _, _, child_doc = up.manifest(up_repo, child_digest)
                to_copy.append(child_doc)
            seen = set()
            blobs = []
            for d in to_copy:
                for desc in descriptors(d):
                    if desc["digest"] not in seen:
                        seen.add(desc["digest"])
                        blobs.append(desc)
            log("  blobs: %d (already on SWR skipped)" % len(blobs))
            for i, desc in enumerate(blobs):
                dg = desc["digest"]
                if swr.blob_exists(swr_repo, dg):
                    continue
                fp, sz = download_blob(up, up_repo, desc, tmpdir, i)
                log("  upload blob %d/%d %s %.1f MB" % (i + 1, len(blobs), dg[:19], sz / 1e6))
                swr.upload_blob_file(swr_repo, dg, fp, sz)
            for child_digest, child_mt in children:
                child_raw, _, _ = up.manifest(up_repo, child_digest)
                swr.put_manifest(swr_repo, child_digest, child_raw, child_mt)
            swr.put_manifest(swr_repo, tag, raw, mt)
        log("  DONE %s" % dst)

    if DRY_RUN:
        log("  DRY  pin -> %s" % pinned)
        return
    try:
        _, _, pin_digest = swr.manifest(swr_repo, pin_tag)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        pin_digest = None
    if pin_digest != up_digest:
        swr.put_manifest(swr_repo, pin_tag, raw, mt)
        log("  PIN  %s" % pinned)
    else:
        log("  PIN  unchanged (%s)" % short)


def main():
    load_local_swr_cred()
    log("sync.py start: py=%s REGISTRY=%s ORG=%s USER=%s PASS=%s MIRROR=%s ARCH=%s" % (
        sys.version.split()[0], REGISTRY, ORG, "set" if USER else "EMPTY",
        "set" if PASSWORD else "EMPTY", MIRROR or "(direct)", SYNC_ARCH or "all"))
    images_file = os.path.join(ROOT, "images.txt")
    failed = []
    with open(images_file, encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) != 2:
                log("SKIP line %d: expected '<upstream:tag> <name>'" % lineno)
                continue
            try:
                sync_one(parts[0], parts[1])
            except Exception as e:
                log("FAIL %s: %s: %s" % (parts[0], type(e).__name__, e))
                failed.append(parts[0])
    if failed:
        log("FAILED %d image(s): %s" % (len(failed), ", ".join(failed)))
        sys.exit(1)
    log("ALL DONE")


if __name__ == "__main__":
    main()
