"""FlashRSI trust extensions. Historical flat imports remain compatible."""
from pathlib import Path
__version__ = "0.5.0a1"
# Only historical imports search this directory; new code uses explicit packages.
__path__.append(str(Path(__file__).parent / "legacy"))
