"""Ersatz für die Apidog-CLI ohne Konto: echte HTTP-Prüfungen aus einer JSON-Datei, Ergebnis als JUnit-XML.

Aufruf: python fake_apidog.py cases.json http://app:8080 reports/apidog
cases.json: [{"name": "...", "method": "GET", "path": "/api/x", "body": {...}, "status": 200,
              "contains": "text", "json": {"feld": "wert"}}, ...]
Nur Standardbibliothek (läuft im python:alpine-Image).
"""
import json, os, sys, time, urllib.error, urllib.request
from xml.sax.saxutils import escape, quoteattr


def check(base, c):
    data = json.dumps(c["body"]).encode() if "body" in c else None
    req = urllib.request.Request(base.rstrip("/") + c["path"], data=data, method=c.get("method", "GET"),
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            status, text = r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode(errors="replace")
    if status != c.get("status", 200):
        return f"Status {status}, erwartet {c.get('status', 200)}: {text[:200]}"
    if "contains" in c and c["contains"] not in text:
        return f"Antwort enthält {c['contains']!r} nicht: {text[:200]}"
    if "json" in c:
        got = json.loads(text)
        for k, v in c["json"].items():
            if got.get(k) != v:
                return f"{k} = {got.get(k)!r}, erwartet {v!r}"
    return None


def main(cases_file, base, out):
    cases = json.load(open(cases_file, encoding="utf-8"))
    rows, failed = [], 0
    for c in cases:
        t0 = time.time()
        try:
            err = check(base, c)
        except Exception as e:  # Verbindung, JSON …
            err = f"{type(e).__name__}: {e}"
        dt = time.time() - t0
        failed += bool(err)
        print(("✗ " if err else "✓ ") + f"{c.get('method', 'GET')} {c['path']}  {c['name']}" + (f"\n    {err}" if err else ""))
        rows.append(f'  <testcase classname="apidog-fake" name={quoteattr(c["name"])} time="{dt:.3f}">'
                    + (f"<failure message={quoteattr(err[:200])}>{escape(err)}</failure>" if err else "") + "</testcase>")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "apidog-fake.xml"), "w", encoding="utf-8") as f:
        f.write(f'<?xml version="1.0"?>\n<testsuite name="apidog-fake" tests="{len(cases)}" failures="{failed}" errors="0">\n'
                + "\n".join(rows) + "\n</testsuite>\n")
    print(f"{len(cases) - failed}/{len(cases)} grün")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
