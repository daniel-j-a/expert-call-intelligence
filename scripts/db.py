"""Server-side Supabase access for Tier 1 (secret key from .env; never the publishable key)."""

import os
from functools import lru_cache

from supabase import create_client

from llm import load_env




@lru_cache(maxsize=1)
def admin():
    """Client with the secret key. Bypasses RLS, so only ever used server-side."""
    load_env()
    key = os.environ.get("SUPABASE_SECRET_KEY")
    if not key:
        raise RuntimeError("SUPABASE_SECRET_KEY missing: add it to .env (Supabase > Project Settings > API keys > Secret keys)")
    return create_client(os.environ["SUPABASE_URL"], key)


def chunks(rows, n=200):
    for i in range(0, len(rows), n):
        yield rows[i:i + n]
