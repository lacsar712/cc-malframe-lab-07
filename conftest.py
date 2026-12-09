# -*- coding: utf-8 -*-
"""pytest 引导：把 backend/ 放到 sys.path，使 `from db import ...`、
`from services... import ...`、`from seed import ...` 在任意启动目录下可用。"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
