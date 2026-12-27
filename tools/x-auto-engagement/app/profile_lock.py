from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from shared.profile_lock import ProfileBusyError, acquire_profile_lock

__all__ = ["ProfileBusyError", "acquire_profile_lock"]
