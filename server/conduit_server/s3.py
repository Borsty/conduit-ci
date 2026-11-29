"""Minimal S3 client (AWS Signature V4, path-style): works with AWS, MinIO, Garage, Hetzner, R2.
Endpoint, region and the names of the Conduit secrets holding the keys come from ``retention.s3_*``."""
from __future__ import annotations

import datetime
import hashlib
import hmac
import os
import urllib.error
import urllib.parse
import urllib.request

from . import vault

ENDPOINT = os.environ.get("CONDUIT_S3_ENDPOINT", "").rstrip("/")   # "" = AWS
REGION = os.environ.get("CONDUIT_S3_REGION", "us-east-1")
KEY_SECRET = os.environ.get("CONDUIT_S3_KEY_SECRET", "S3_ACCESS_KEY_ID")        # names of Conduit secrets
SECRET_SECRET = os.environ.get("CONDUIT_S3_SECRET_SECRET", "S3_SECRET_ACCESS_KEY")


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def request(method: str, bucket: str, key: str, data: bytes = b"", ctype: str = "application/octet-stream",
            timeout: float = 120) -> bytes:
    """One signed request; returns the response body. Raises OSError on any non-2xx (404 included)."""
    ak, sk = vault.secret_value(KEY_SECRET, None), vault.secret_value(SECRET_SECRET, None)
    endpoint = ENDPOINT or f"https://s3.{REGION}.amazonaws.com"
    u = urllib.parse.urlsplit(endpoint)
    path = "/" + urllib.parse.quote(f"{bucket}/{key}", safe="/-_.~")
    t = datetime.datetime.now(datetime.timezone.utc)
    amz, day = t.strftime("%Y%m%dT%H%M%SZ"), t.strftime("%Y%m%d")
    sha = hashlib.sha256(data).hexdigest()
    headers = {"host": u.netloc, "x-amz-content-sha256": sha, "x-amz-date": amz}
    signed = ";".join(sorted(headers))
    canon = "\n".join([method, path, "", *(f"{k}:{headers[k]}" for k in sorted(headers)), "", signed, sha])
    scope = f"{day}/{REGION}/s3/aws4_request"
    sts = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(canon.encode()).hexdigest()])
    k = _sign(_sign(_sign(_sign(("AWS4" + sk).encode(), day), REGION), "s3"), "aws4_request")
    sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    extra = {"Content-Type": ctype} if method == "PUT" else {}
    req = urllib.request.Request(endpoint + path, data=data if method == "PUT" else None, method=method, headers={
        **{k: v for k, v in headers.items() if k != "host"}, **extra,
        "Authorization": f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders={signed}, Signature={sig}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise OSError(f"S3 {method} {key}: HTTP {e.code}") from None


def split(url: str) -> tuple[str, str]:
    """s3://bucket/prefix -> (bucket, prefix without slashes)."""
    u = urllib.parse.urlsplit(url)
    return u.netloc, u.path.strip("/")
