"""Every test reads an empty Panoply settings file, so a user's own language rows never
change what the suite sees; a test that needs settings names its own file. Unittest
discovery imports this package before any test module, which is what makes this hold."""
import os
import tempfile
from pathlib import Path

# A path that never exists: no directory is made, so nothing is left behind.
os.environ["PANOPLY_CONFIG"] = str(Path(tempfile.gettempdir()) / "gage-tests-no-panoply-settings" / "config.json")
