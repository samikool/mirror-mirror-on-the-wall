"""How an exception is said to a person: no class names, error numbers or
validator names. The CLI and both TUIs."""


def words(e: BaseException) -> str:
    """`e` in words. A pydantic ValidationError: what is wrong with which
    field; an OSError: the file and the reason; anything else as it is."""
    from pydantic import ValidationError
    if isinstance(e, ValidationError):
        return _validation(e)
    if isinstance(e, OSError) and e.strerror:
        names = " → ".join(str(n) for n in (e.filename, e.filename2) if n is not None)
        return f"{names}: {_lower(e.strerror)}" if names else _lower(e.strerror)
    return str(e)


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:]


def _validation(e, limit: int = 3) -> str:
    said = []
    for err in e.errors():
        msg = err["msg"].removeprefix("Value error, ")
        # Our own checks name what they are about; pydantic's ("Field required") don't.
        if err["type"] not in ("value_error", "assertion_error"):
            at = ".".join(str(p) for p in err["loc"] if not (isinstance(p, str) and "[" in p))
            msg = f"{at}: {_lower(msg)}" if at else _lower(msg)
        if msg not in said:
            said.append(msg)
    more = len(said) - limit
    return "; ".join(said[:limit]) + (f"; and {more} more" if more > 0 else "")
