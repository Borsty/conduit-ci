"""Shop microservice cart: pipeline from ../shop_service.py (parameters target, version, gated)."""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shop_service import make  # noqa: E402

p = make("cart", test_port=18082)
