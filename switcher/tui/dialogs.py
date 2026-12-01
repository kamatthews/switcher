"""The popups the add, remove and group actions ask through. Plain on purpose: they only collect one answer."""
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from switcher.tui.look import keys_line, palette


def _hint(screen: ModalScreen, keys: str) -> Static:
    return Static(keys_line(keys, 70, palette(screen.app.current_theme.dark)), classes="popup-hint")


class AskScreen(ModalScreen[str | None]):
    """A one-line prompt. Enter answers, Esc cancels."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, label: str) -> None:
        super().__init__()
        self._label = label

    def compose(self) -> ComposeResult:
        with Vertical(classes="popup"):
            yield Label(self._label.strip(), classes="popup-title")
            yield Input()
            yield _hint(self, "⏎ ok  esc cancel")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()  # the list has its own filter line, and it must not see this answer
        self.dismiss(event.value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmScreen(ModalScreen[str | None]):
    """A (y/N) question, answered on one key: a text box with "⏎ ok" under it read as if Enter alone said yes.
    y says yes; n, Enter and Esc say no, so the safe answer stays the default the (y/N) promises."""

    BINDINGS = [Binding("y,Y", "answer('y')", show=False), Binding("n,N,enter,escape", "answer(None)", show=False)]

    def __init__(self, label: str) -> None:
        super().__init__()
        self._label = label

    def compose(self) -> ComposeResult:
        with Vertical(classes="popup"):
            yield Label(self._label.strip(), classes="popup-title")
            yield _hint(self, "y yes  n no  esc cancel")

    def action_answer(self, answer: str | None) -> None:
        self.dismiss(answer)


class PickScreen(ModalScreen[int | None]):
    """A list of choices that opens with the cursor on `initial`. Enter picks, Esc cancels."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, title: str, labels: list[str], initial: int = 0) -> None:
        super().__init__()
        self._title, self._labels, self._initial = title, labels, initial

    def compose(self) -> ComposeResult:
        # One line per choice: a long folder path ends in … rather than wrapping the list out of line.
        options = [Option(Text(label, no_wrap=True, overflow="ellipsis")) for label in self._labels]
        with Vertical(classes="popup"):
            yield Label(self._title, classes="popup-title")
            yield OptionList(*options)
            yield _hint(self, "↑↓ move  ⏎ pick  esc cancel")

    def on_mount(self) -> None:
        options = self.query_one(OptionList)
        if self._labels:
            options.highlighted = max(0, min(self._initial, len(self._labels) - 1))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option_index)

    def action_cancel(self) -> None:
        self.dismiss(None)
