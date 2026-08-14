#!/usr/bin/env python3
"""grsai image generation client.

Handles SSE streaming and the Windows-shell UTF-8 pitfall by writing the JSON
payload to a tempfile and POSTing it as binary data — never inline.
"""
from __future__ import annotations

import argparse
import datetime as dt
import errno
import hashlib
import hmac
import json
import mimetypes
import os
import sys
import time
import urllib.request
import uuid
from pathlib import Path

CACHE_TTL_SECONDS = 50 * 60  # litterbox 1h, leave 10min buffer
LOCK_STALE_SECONDS = 180     # any lock older than this is considered abandoned


def upload_to_catbox(file_path: str, temp_hours: int = 1) -> str:
    """Upload a local file to litterbox.catbox.moe (anonymous, time-limited).

    Returns the public URL. No auth required. Default 1h expiry.
    """
    p = Path(file_path)
    if not p.exists():
        raise FileNotFoundError(f"Reference image not found: {file_path}")
    expires = {1: "1h", 12: "12h", 24: "24h", 72: "72h"}.get(temp_hours, "1h")
    ctype, _ = mimetypes.guess_type(p.name)
    ctype = ctype or "application/octet-stream"

    boundary = f"----grsai{uuid.uuid4().hex}"
    parts: list[bytes] = []

    def add_field(name: str, value: str) -> None:
        parts.append(f"--{boundary}\r\n".encode())
        parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        parts.append(value.encode())
        parts.append(b"\r\n")

    add_field("reqtype", "fileupload")
    add_field("time", expires)

    parts.append(f"--{boundary}\r\n".encode())
    parts.append(
        f'Content-Disposition: form-data; name="fileToUpload"; filename="{p.name}"\r\n'.encode()
    )
    parts.append(f"Content-Type: {ctype}\r\n\r\n".encode())
    parts.append(p.read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    body = b"".join(parts)

    req = urllib.request.Request(
        "https://litterbox.catbox.moe/resources/internals/api.php",
        data=body,
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        url = resp.read().decode("utf-8").strip()
    if not url.startswith("http"):
        raise RuntimeError(f"litterbox upload failed: {url!r}")
    return url


def _cache_paths() -> tuple[Path, Path]:
    base = Path(__file__).resolve().parent.parent
    return base / ".upload_cache.json", base / ".upload_lock"


def _file_key(file_path: str) -> str:
    """Hash file contents (first 1MB suffices for ref images) to dedupe across paths."""
    p = Path(file_path).resolve()
    st = p.stat()
    h = hashlib.sha256()
    h.update(str(st.st_size).encode())
    with p.open("rb") as f:
        h.update(f.read(1024 * 1024))
    return h.hexdigest()[:24]


def _read_cache() -> dict:
    cache_file, _ = _cache_paths()
    if not cache_file.exists():
        return {}
    try:
        return json.loads(cache_file.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_cache(cache: dict) -> None:
    cache_file, _ = _cache_paths()
    cache_file.write_text(json.dumps(cache, indent=2), encoding="utf-8")


def _fresh_url(cache: dict, key: str) -> str | None:
    entry = cache.get(key)
    if not entry:
        return None
    if time.time() - entry.get("ts", 0) > CACHE_TTL_SECONDS:
        return None
    return entry.get("url")


def upload_to_catbox_cached(file_path: str) -> str:
    """Cached upload: same file hash → reuse URL. Lock-based to handle parallel callers."""
    key = _file_key(file_path)
    cache = _read_cache()
    if url := _fresh_url(cache, key):
        sys.stderr.write(f"  cache hit for {Path(file_path).name} -> {url}\n")
        return url

    _, lock_file = _cache_paths()
    acquired = False
    deadline = time.time() + 150
    while time.time() < deadline:
        try:
            fd = os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(time.time()).encode())
            os.close(fd)
            acquired = True
            break
        except OSError as e:
            if e.errno != errno.EEXIST:
                raise
            # lock exists — check if stale
            try:
                lock_age = time.time() - lock_file.stat().st_mtime
                if lock_age > LOCK_STALE_SECONDS:
                    lock_file.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            # not stale — wait and recheck cache
            time.sleep(1.5)
            cache = _read_cache()
            if url := _fresh_url(cache, key):
                sys.stderr.write(f"  parallel upload finished -> {url}\n")
                return url

    try:
        # re-check cache inside the lock — another writer may have just finished
        cache = _read_cache()
        if url := _fresh_url(cache, key):
            sys.stderr.write(f"  cache hit inside lock -> {url}\n")
            return url
        sys.stderr.write(f"  uploading {Path(file_path).name} to litterbox...\n")
        url = upload_to_catbox(file_path)
        cache[key] = {"url": url, "ts": time.time(), "name": Path(file_path).name}
        _write_cache(cache)
        sys.stderr.write(f"  -> {url}\n")
        return url
    finally:
        if acquired:
            try:
                lock_file.unlink(missing_ok=True)
            except Exception:
                pass


def resolve_ref(ref: str) -> str:
    """Accept either a URL or a local file path. Local paths upload to COS if
    configured (reliable, OpenAI fetcher can reach it), else fall back to
    litterbox. NOTE: litterbox is often blocked by OpenAI's image fetcher ->
    the model renders a placeholder / hallucinates the product, so COS is
    strongly preferred for reference images."""
    if ref.startswith(("http://", "https://")):
        return ref
    env = load_env()
    if all(env.get(k) for k in ("COS_SECRET_ID", "COS_SECRET_KEY", "COS_REGION", "COS_BUCKET")):
        try:
            return upload_ref_to_cos(ref, env)
        except Exception as e:
            sys.stderr.write(f"  COS ref upload failed ({e}), falling back to litterbox\n")
    return upload_to_catbox_cached(ref)


def upload_ref_to_cos(file_path: str, env: dict) -> str:
    """Re-encode a local image to clean RGB JPEG and PUT it to COS /refs/.
    Returns a stable public URL. Strips weird PNG color profiles that break
    OpenAI's decoder."""
    from io import BytesIO
    try:
        from PIL import Image, ImageOps
        im = ImageOps.exif_transpose(Image.open(file_path)).convert("RGB")
        w, h = im.size
        if max(w, h) > 1536:
            s = 1536 / max(w, h)
            im = im.resize((int(w * s), int(h * s)))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=92)
        content = buf.getvalue()
        ctype = "image/jpeg"
        ext = ".jpg"
    except ImportError:
        content = Path(file_path).read_bytes()
        ctype = mimetypes.guess_type(file_path)[0] or "image/png"
        ext = Path(file_path).suffix or ".png"

    sid, skey = env["COS_SECRET_ID"], env["COS_SECRET_KEY"]
    region, bucket = env["COS_REGION"], env["COS_BUCKET"]
    domain = (env.get("COS_DOMAIN") or f"https://{bucket}.cos.{region}.myqcloud.com").rstrip("/")
    host = f"{bucket}.cos.{region}.myqcloud.com"
    key = f"/refs/{hashlib.sha256(content).hexdigest()[:16]}{ext}"
    auth = _cos_sign("put", key, sid, skey, host, {"host": host})
    req = urllib.request.Request(
        f"https://{host}{key}", data=content, method="PUT",
        headers={"Host": host, "Authorization": auth, "Content-Type": ctype,
                 "Content-Length": str(len(content))})
    with urllib.request.urlopen(req, timeout=120) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"COS ref PUT status {resp.status}")
    sys.stderr.write(f"  ref -> COS: {domain}{key}\n")
    return f"{domain}{key}"


_ENV_CACHE: dict | None = None


def load_env() -> dict:
    """Read .env once, merge with os.environ (env overrides file)."""
    global _ENV_CACHE
    if _ENV_CACHE is not None:
        return _ENV_CACHE
    env: dict[str, str] = {}
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    # process env overrides
    for k in list(env.keys()) + ["GRSAI_API_KEY", "GRSAI_API_KEY_2",
                                  "COS_SECRET_ID", "COS_SECRET_KEY", "COS_REGION",
                                  "COS_BUCKET", "COS_DOMAIN", "COS_PREFIX"]:
        if k in os.environ and os.environ[k]:
            env[k] = os.environ[k]
    _ENV_CACHE = env
    return env


def load_api_key() -> str:
    env = load_env()
    if env.get("GRSAI_API_KEY"):
        return env["GRSAI_API_KEY"]
    sys.stderr.write(
        "ERROR: GRSAI_API_KEY not found.\n"
        f"Create {Path(__file__).resolve().parent.parent / '.env'} with:\n  GRSAI_API_KEY=sk-...\n"
    )
    sys.exit(2)


# ---------- Tencent COS upload (manual sign, zero dep) ----------

def _cos_sign(method: str, key_path: str, secret_id: str, secret_key: str,
              host: str, headers_to_sign: dict[str, str]) -> str:
    """Generate COS V5 signed Authorization header. Signs only 'host' header."""
    now = int(time.time())
    expire = now + 600
    key_time = f"{now};{expire}"

    sign_key = hmac.new(secret_key.encode(), key_time.encode(), hashlib.sha1).hexdigest()

    sorted_headers = sorted((k.lower(), v) for k, v in headers_to_sign.items())
    header_list = ";".join(k for k, _ in sorted_headers)
    header_str = "&".join(f"{k}={urllib.request.quote(v, safe='')}" for k, v in sorted_headers)

    http_string = f"{method.lower()}\n{key_path}\n\n{header_str}\n"
    string_to_sign = f"sha1\n{key_time}\n{hashlib.sha1(http_string.encode()).hexdigest()}\n"
    signature = hmac.new(sign_key.encode(), string_to_sign.encode(), hashlib.sha1).hexdigest()

    return (
        f"q-sign-algorithm=sha1&q-ak={secret_id}&q-sign-time={key_time}"
        f"&q-key-time={key_time}&q-header-list={header_list}"
        f"&q-url-param-list=&q-signature={signature}"
    )


def upload_to_cos(image_url: str, env: dict) -> str | None:
    """Download image from URL, upload to Tencent COS, return permanent URL.
    Returns None if COS not configured. Raises on failure if configured but errors."""
    sid = env.get("COS_SECRET_ID")
    skey = env.get("COS_SECRET_KEY")
    region = env.get("COS_REGION")
    bucket = env.get("COS_BUCKET")
    if not all([sid, skey, region, bucket]):
        return None

    domain = env.get("COS_DOMAIN") or f"https://{bucket}.cos.{region}.myqcloud.com"
    domain = domain.rstrip("/")
    prefix = (env.get("COS_PREFIX") or "grsai").strip("/")

    # download from source URL
    sys.stderr.write(f"  downloading from {image_url[:60]}...\n")
    with urllib.request.urlopen(image_url, timeout=120) as resp:
        content = resp.read()
        ctype = resp.headers.get("Content-Type", "image/png")
    ext = ".png" if "png" in ctype else (".jpg" if "jpeg" in ctype or "jpg" in ctype else ".png")

    # build object key with date partition + content hash
    now = dt.datetime.now()
    name = hashlib.sha256(content).hexdigest()[:16] + ext
    key_path = f"/{prefix}/{now:%Y/%m/%d}/{name}"

    host = f"{bucket}.cos.{region}.myqcloud.com"
    auth = _cos_sign("put", key_path, sid, skey, host, {"host": host})

    req = urllib.request.Request(
        f"https://{host}{key_path}",
        data=content,
        method="PUT",
        headers={
            "Host": host,
            "Authorization": auth,
            "Content-Type": ctype,
            "Content-Length": str(len(content)),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            if resp.status not in (200, 204):
                raise RuntimeError(f"COS PUT returned status {resp.status}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"COS PUT failed: HTTP {e.code} {e.reason}\n{body}")

    return f"{domain}{key_path}"


def main() -> int:
    p = argparse.ArgumentParser(description="grsai image generator")
    p.add_argument("--prompt", required=True)
    p.add_argument("--aspect", default="3:4")
    p.add_argument("--model", default="gpt-image-2")
    p.add_argument("--variants", type=int, default=1)
    p.add_argument("--ref", action="append", default=[], help="reference image URL (repeatable)")
    p.add_argument("--host", default="https://grsai.dakka.com.cn")
    p.add_argument("--timeout", type=int, default=300)
    args = p.parse_args()

    resolved_refs = [resolve_ref(r) for r in args.ref]
    payload = {
        "model": args.model,
        "prompt": args.prompt,
        "aspectRatio": args.aspect,
        "urls": resolved_refs,
        "variants": args.variants,
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(
        f"{args.host}/v1/draw/completions",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {load_api_key()}",
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "text/event-stream",
        },
    )

    final_urls: list[str] = []
    last_progress = -1
    saw_any_event = False
    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            raw_buf = b""
            for raw in resp:
                raw_buf += raw
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                saw_any_event = True
                try:
                    evt = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
                prog = evt.get("progress", 0)
                status = evt.get("status", "")
                if prog != last_progress:
                    sys.stderr.write(f"  progress={prog} status={status}\n")
                    sys.stderr.flush()
                    last_progress = prog
                if status == "succeeded":
                    for r in (evt.get("results") or []):
                        if r.get("url"):
                            final_urls.append(r["url"])
                elif status == "failed":
                    sys.stderr.write(f"FAILED: {evt.get('error') or evt.get('failure_reason')}\n")
                    return 1
            # if no SSE events, try to parse body as plain JSON error
            if not saw_any_event:
                try:
                    err = json.loads(raw_buf.decode("utf-8", errors="replace"))
                    sys.stderr.write(f"FAILED: code={err.get('code')} msg={err.get('msg')}\n")
                except Exception:
                    sys.stderr.write(f"FAILED: empty response (raw bytes: {raw_buf[:200]!r})\n")
                return 1
    except Exception as e:
        sys.stderr.write(f"Request error: {e}\n")
        return 1

    if not final_urls:
        sys.stderr.write("No image URL returned.\n")
        return 1

    env = load_env()
    for u in final_urls:
        cos_url: str | None = None
        try:
            cos_url = upload_to_cos(u, env)
        except Exception as e:
            sys.stderr.write(f"  COS upload failed (keeping grsai URL): {e}\n")
        if cos_url:
            sys.stderr.write(f"  -> COS: {cos_url}\n")
            print(cos_url)
            print(f"  grsai (temporary): {u}", file=sys.stderr)
        else:
            print(u)
    return 0


if __name__ == "__main__":
    sys.exit(main())
