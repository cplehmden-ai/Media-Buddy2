"""English diagnostic text with an optional localized presentation.

The string value is always English. Only the GUI boundary renders the
localized variant. File names, metadata and tool/OS messages are not translated.
"""
from gui_i18n import _


class LogText(str):
    def __new__(cls, english, display=None):
        value = super().__new__(cls, english)
        value.display = str(english) if display is None else str(display)
        return value

    def format(self, *args, **kwargs):
        english = str(self).format(*args, **kwargs)
        try:
            display = self.display.format(*(display_arg(a) for a in args),
                                          **{k: display_arg(v) for k, v in kwargs.items()})
        except (KeyError, IndexError, ValueError, TypeError, AttributeError):
            # A malformed optional GUI translation must not break processing.
            display = english
        return LogText(english, display)

    def __add__(self, other):
        if not isinstance(other, str):
            return NotImplemented
        return LogText(str(self) + str(other), self.display + display_message(other))

    def __radd__(self, other):
        if not isinstance(other, str):
            return NotImplemented
        return LogText(str(other) + str(self), display_message(other) + self.display)


def log_message(template):
    return LogText(template, _(template))


def exception_message(exc):
    if len(exc.args) == 1 and isinstance(exc.args[0], LogText):
        return exc.args[0]
    return str(exc)


def display_arg(value):
    if isinstance(value, BaseException):
        return display_message(exception_message(value))
    if isinstance(value, LogText):
        return value.display
    return value


def display_message(value):
    if isinstance(value, BaseException):
        value = exception_message(value)
    return value.display if isinstance(value, LogText) else str(value)
