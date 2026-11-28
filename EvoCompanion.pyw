# Double-click (or autostart) launcher: runs without a console window.
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from skullcandy_desktop.app import main  # noqa: E402

sys.exit(main())
