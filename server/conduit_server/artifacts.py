"""Files a run keeps (build output, test reports): uploaded by the runner, stored content-addressed.

Target ``artifacts.store``: "" = ``$CONDUIT_DATA/artifacts``, ``file:///dir`` or ``s3://bucket/prefix`` (S3 settings
of ``retention.s3_*``). Objects are named by their SHA-256, so the same file in many runs (or a re-run that takes
over the files of the steps it skips) is stored once; an object goes when the last run referencing it is deleted.
"""
from __future__ import annotations

import os
import re
import tempfile
import time
import urllib.parse
from pathlib import Path

from . import s3
from .settings import DATA
from .store import one, rows, transaction

STORE = os.environ.get("CONDUIT_ARTIFACTS", "").strip()
MAX_MB = int(os.environ.get("CONDUIT_ARTIFACT_MAX_MB", 200) or 200)
NAME_RE = re.compile(r"^(?!/)(?!.*(?:^|/)\.\.(?:/|$))[A-Za-z0-9_.@+=,/ -]{1,300}$")


def _base() -> Path:
    u = urllib.parse.urlsplit(STORE)
    return Path(u.path) if u.scheme == "file" else DATA / "artifacts"


def _s3() -> bool:
    return STORE.startswith("s3://")


def _key(sha: str) -> str:
    return f"{sha[:2]}/{sha}"


def clean_name(name: str) -> str:
    name = str(name or "").strip().replace("\\", "/")
    if not NAME_RE.match(name):
        raise ValueError("artifact name: relative path, letters, digits and _.@+=,/ - only, no '..'")
    return name


def _put(tmp: Path, sha: str):
    if _s3():
        bucket, prefix = s3.split(STORE)
        s3.request("PUT", bucket, f"{prefix}/{_key(sha)}".lstrip("/"), tmp.read_bytes())
        tmp.unlink()
        return
    dest = _base() / _key(sha)
    if dest.exists():
        tmp.unlink()   # same content already stored
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tmp, dest)


def upload(req, rid: str, step: str, name: str) -> dict:
    r = one("SELECT id, pipeline, number, status FROM runs WHERE id=?", (rid,))
    if not r:
        raise KeyError(rid)
    if r["status"] in ("success", "failed", "cancelled"):   # not "running" yet is fine: events come in batches
        raise ValueError("artifacts can only be added to an unfinished run")
    name, step = clean_name(name), str(step or "")[:64]
    tmpdir = _base() / "tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=tmpdir)
    os.close(fd)
    tmp = Path(path)
    try:
        size, sha = req.save_body(tmp, MAX_MB * 1048576)
        _put(tmp, sha)
    finally:
        tmp.unlink(missing_ok=True)
    with transaction() as c:
        old = [x["sha"] for x in c.execute("SELECT sha FROM artifacts WHERE run=? AND kind='file' AND name=?",
                                           (rid, name))]
        c.execute("DELETE FROM artifacts WHERE run=? AND kind='file' AND name=?", (rid, name))
        cur = c.execute("INSERT INTO artifacts (run,pipeline,number,step,kind,name,digest,t,size,sha) "
                        "VALUES (?,?,?,?,'file',?,?,?,?,?)",
                        (rid, r["pipeline"], r["number"], step, name, "sha256:" + sha, time.time(), size, sha))
        aid = cur.lastrowid
    release(old)
    return {"id": aid, "name": name, "size": size, "sha256": sha}


def listing(rid: str) -> list[dict]:
    return rows("SELECT id, step, name, size, sha, t, copied FROM artifacts WHERE run=? AND kind='file' "
                "ORDER BY name", (rid,))


def find(rid: str, aid: int) -> dict:
    a = one("SELECT * FROM artifacts WHERE run=? AND id=? AND kind='file'", (rid, aid))
    if not a:
        raise KeyError(aid)
    return dict(a)


def local_path(a: dict) -> tuple[Path, bool]:
    """(path, temporary): a file on disk to send; from S3 a temporary download."""
    if not _s3():
        p = _base() / _key(a["sha"])
        if not p.exists():
            raise KeyError(f"{a['name']} (file missing in the store)")
        return p, False
    bucket, prefix = s3.split(STORE)
    data = s3.request("GET", bucket, f"{prefix}/{_key(a['sha'])}".lstrip("/"))
    tmpdir = _base() / "tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=tmpdir)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return Path(path), True


def copy(src: str, dst: str, steps: list[str]):
    """A re-run takes over the files of the steps it skips (rows only, the objects are shared)."""
    d = one("SELECT pipeline, number FROM runs WHERE id=?", (dst,))
    with transaction() as c:
        c.execute("INSERT INTO artifacts (run,pipeline,number,step,kind,name,digest,t,size,sha,copied) "
                  "SELECT ?,?,?,step,kind,name,digest,t,size,sha,COALESCE(copied,run) FROM artifacts "
                  f"WHERE run=? AND kind='file' AND step IN ({','.join('?' * len(steps))})",
                  (dst, d["pipeline"], d["number"], src, *steps))


def release(shas):
    """Removes stored objects no run references any more (after deleting runs or replacing a file)."""
    for sha in {s for s in shas if s}:
        if one("SELECT 1 FROM artifacts WHERE sha=? LIMIT 1", (sha,)):
            continue
        try:
            if _s3():
                bucket, prefix = s3.split(STORE)
                s3.request("DELETE", bucket, f"{prefix}/{_key(sha)}".lstrip("/"))
            else:
                (_base() / _key(sha)).unlink(missing_ok=True)
        except OSError as e:
            print(f"artifacts: could not remove {sha[:12]}: {e}", flush=True)
