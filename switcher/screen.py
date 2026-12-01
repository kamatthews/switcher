"""Reading a pane's screen text. Only used for a pane with no session file yet, such as a trust dialog."""
import re

_WAITING = re.compile(r"Do you want|trust this folder|Esc to cancel|Enter to select|Enter to confirm")


def looks_waiting(screen_text: str) -> bool:
    return bool(_WAITING.search(screen_text))
