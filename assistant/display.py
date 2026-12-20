"""How things look on the page: colours, initials, friendly dates and grouping."""

from datetime import date, timedelta

# Each has a matching .c-<name> rule in style.css. Red, green and yellow are left out: they carry meaning elsewhere.
COLORS = ["blue", "cyan", "teal", "violet", "pink", "orange", "olive", "slate"]


def person_color(name: str) -> str:
    """Always the same colour for the same person."""
    return COLORS[sum(name.lower().encode()) % len(COLORS)]


def initials(name: str) -> str:
    words = name.split()
    return (words[0][0] + (words[-1][0] if len(words) > 1 else "")).upper() if words else "?"


def nice_date(value: str, today: str) -> str:
    day, now = date.fromisoformat(value), date.fromisoformat(today)
    days = (day - now).days
    if days in (-1, 0, 1):
        return ("Yesterday", "Today", "Tomorrow")[days + 1]
    if 1 < days < 7:
        return f"{day:%A}"
    return f"{day.day} {day:%b}" + (f" {day.year}" if day.year != now.year else "")


def group_todos(todos: list[dict], today: str) -> list[tuple[str, list[dict]]]:
    """Split TODOs by urgency, leaving out empty groups."""
    week_end = (date.fromisoformat(today) + timedelta(days=7)).isoformat()
    groups = {name: [] for name in ("Overdue", "Today", "Next 7 days", "Later", "No deadline", "Done")}
    for todo in todos:
        due = todo["due"]
        if todo["done_at"]:
            name = "Done"
        elif not due:
            name = "No deadline"
        elif due < today:
            name = "Overdue"
        elif due == today:
            name = "Today"
        else:
            name = "Next 7 days" if due <= week_end else "Later"
        groups[name].append(todo)
    return [(name, items) for name, items in groups.items() if items]
