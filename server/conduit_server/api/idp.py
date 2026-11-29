"""OIDC identity provider for pipeline steps (see ``conduit_server.idp``): public discovery + JWKS, token endpoint."""
from .. import audit, idp
from ..web import Reply, route

RUN = "/runs/(?P<rid>[a-f0-9]{12})"


@route("GET", "/idp/.well-known/openid-configuration", public=True)
def discovery(req):
    if not idp.ISSUER:
        return Reply(404, {"error": "OIDC issuer disabled (CONDUIT_PUBLIC_URL not set)"})
    return idp.discovery()


@route("GET", "/idp/jwks", public=True)
def jwks(req):
    if not idp.ISSUER:
        return Reply(404, {"error": "OIDC issuer disabled (CONDUIT_PUBLIC_URL not set)"})
    return idp.jwks()


@route("POST", RUN + "/id-token", by="token")
def id_token(req, rid):
    b = req.body()
    step, aud, env = str(b.get("step") or "")[:64], b.get("audience"), b.get("environment") or None
    try:
        t = idp.issue(rid, req.name, step, aud, env, b.get("ttl"))
    except idp.Denied as e:
        audit.log(req.name, "idtoken.denied", f"{rid}/{step}", str(e)[:200])
        return Reply(403, {"error": str(e)})
    audit.log(req.name, "idtoken.issued", f"{rid}/{step}", f"aud={aud} sub={t['sub']}")
    return t
