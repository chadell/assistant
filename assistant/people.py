"""Owner names. Each TODO has one primary owner, or none. The user is stored as "Me"."""

import re

ME = "Me"


def split_list(value: str) -> list[str]:
    """Split comma-separated input, dropping blanks and case-insensitive duplicates."""
    items = {}
    for item in value.split(","):
        if item := " ".join(item.split()):
            items.setdefault(item.lower(), item)
    return list(items.values())


def is_me(name: str, user_name: str) -> bool:
    """True for "me", the user's full name, or their first name alone."""
    full = " ".join(user_name.lower().split())
    return " ".join(name.lower().split()) in {ME.lower(), full, full.split(" ")[0]} - {""}


def clean_owner(value: str, user_name: str) -> str | None:
    """Reduce input to one primary owner: the user if they are included, else the first name."""
    names = split_list(value)
    # "Sam and Dana" is the user's, but "Sales and Marketing" stays one owner.
    if any(is_me(part, user_name) for name in names for part in re.split(r"\s+(?:and|&)\s+", name)):
        return ME
    return names[0] if names else None
