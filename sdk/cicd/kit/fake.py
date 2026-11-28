"""FAKE mode: demos without a Snyk or Apidog account."""
from __future__ import annotations


def use_fake(ctx, fake, token_secret) -> bool:
    if fake == "auto":
        try:
            ctx.secret(token_secret)
            return False
        except Exception:
            ctx.log(f"⚠ Secret {token_secret} missing → FAKE mode")
            return True
    return bool(fake)
