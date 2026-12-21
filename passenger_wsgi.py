"""Passenger / cPanel entry point.

In cPanel's "Setup Python App" screen point the application startup file at this
file (or paste it as the WSGI entry). Passenger looks for the WSGI callable named
``application``.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from app import app as application  # noqa: E402  (import after sys.path tweak)
