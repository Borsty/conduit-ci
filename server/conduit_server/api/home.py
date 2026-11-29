"""Landing page: a few general numbers and the user's favourites (starred pipelines and folders)."""
import time

from ..store import db, rows, write
from ..web import route

KINDS = ("pipeline", "folder")


@route("GET", "/home")
def home(req):
    ws, now = req.q.get("ws") or "", time.time()
    w = "(?='' OR workspace=?)"
    one = lambda sql, *a: db().execute(sql, (*a, ws, ws)).fetchone()
    day = one(f"SELECT COUNT(*) n, SUM(status='success') ok, SUM(status IN ('failed','error')) bad FROM runs "
              f"WHERE created > ? AND {w}", now - 86400)
    week = one(f"SELECT COUNT(*) n, SUM(status='success') ok FROM runs WHERE finished > ? AND "
               f"status IN ('success','failed','error') AND {w}", now - 7 * 86400)
    durs = [r[0] for r in db().execute(f"SELECT finished - started FROM runs WHERE finished > ? AND started IS NOT NULL "
                                       f"AND status='success' AND {w} ORDER BY 1", (now - 7 * 86400, ws, ws))]
    active = dict(db().execute(f"SELECT status, COUNT(*) FROM runs WHERE status IN ('running','starting','waiting','queued') "
                               f"AND {w} GROUP BY status", (ws, ws)).fetchall())
    agents = db().execute("SELECT COUNT(*) FROM tokens WHERE last_used > ?", (now - 120,)).fetchone()[0]
    per_day = rows(f"SELECT CAST((? - created) / 86400 AS INTEGER) d, COUNT(*) n, SUM(status='success') ok, "
                   f"SUM(status IN ('failed','error')) bad FROM runs WHERE created > ? AND {w} GROUP BY d",
                   (now, now - 14 * 86400, ws, ws))
    return {"runs_24h": day["n"], "ok_24h": day["ok"] or 0, "failed_24h": day["bad"] or 0,
            "success_rate_7d": round(100 * (week["ok"] or 0) / week["n"], 1) if week["n"] else None,
            "median_7d": durs[len(durs) // 2] if durs else None,
            "running": sum(v for k, v in active.items() if k != "queued"), "queued": active.get("queued", 0),
            "agents_active": agents, "per_day": per_day}


@route("GET", "/favs")
def favs(req):
    return rows("SELECT kind, key FROM favs WHERE user=? ORDER BY created", (req.name,))


@route("PUT", "/favs", by="user")
def set_fav(req):
    b = req.body()
    kind, key = b.get("kind"), str(b.get("key") or "").strip()[:200]
    if kind not in KINDS or not key:
        raise ValueError(f"kind ({', '.join(KINDS)}) and key required")
    if b.get("on"):
        write("INSERT OR IGNORE INTO favs (user, kind, key, created) VALUES (?,?,?,?)", (req.name, kind, key, time.time()))
    else:
        write("DELETE FROM favs WHERE user=? AND kind=? AND key=?", (req.name, kind, key))
