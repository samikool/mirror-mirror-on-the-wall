"""Names, paths and messages inside markup, shown as they are."""


def escape(text: object) -> str:
    """`text` with no tag in it. (Textual's own escape leaves `[$name]`, which
    a label then reads as a colour and swallows.) Not for a RichLog: that is
    Rich markup, where a backslash before what is no tag stays visible."""
    return str(text).replace("[", "\\[")
