"""Tests run against their own sample config, so editing yours never breaks them."""
import os
from pathlib import Path

os.environ["AUTO_APPLIER_CONFIG_DIR"] = str(Path(__file__).parent / "fixtures" / "config")
