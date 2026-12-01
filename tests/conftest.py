import os
import sys

# macOS caps a socket path at 104 bytes, and its per-user temp dir (/var/folders/...) eats most of that, so the wake
# socket under tmp_path would not bind. pytest makes its temp dirs under this root when it is set.
if sys.platform == "darwin":
    os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", "/tmp")
