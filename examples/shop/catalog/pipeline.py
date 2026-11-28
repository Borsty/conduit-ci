"""Shop-Microservice catalog: Pipeline aus ../shop_service.py (Parameter target, version, gated)."""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shop_service import make  # noqa: E402

p = make("catalog", test_port=18081)
