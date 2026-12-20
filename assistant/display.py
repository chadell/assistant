"""How things look on the page: colours, initials, friendly dates and grouping."""

from calendar import monthrange
from datetime import date, timedelta

PRIORITIES = ["high", "medium", "low"]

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


def overdue_by(due: str, today: str) -> str:
    days = (date.fromisoformat(today) - date.fromisoformat(due)).days
    return f"{days} day{'s' if days != 1 else ''} overdue"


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


def add_months(day: date, months: int) -> date:
    """The same day in a later month, or that month's last day if it is shorter."""
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def timeline(todos: list[dict], today: str, months: int = 3) -> dict:
    """Place deadlines between today (0) and some months later (100). Overdue TODOs are placed at 0."""
    start = date.fromisoformat(today)
    end = add_months(start, months)

    def place(day: date) -> float:
        return round(100 * (day - start).days / (end - start).days, 2)

    firsts = [add_months(start.replace(day=1), n) for n in range(1, months + 1)]
    edges = [start, *[d for d in firsts if d < end], end]
    result = {
        "end": end.isoformat(),
        "months": [{"name": f"{a:%b}", "left": place(a), "width": place(b) - place(a)} for a, b in zip(edges, edges[1:])],
        "rows": [], "undated": 0, "later": 0, "finished": 0,
    }
    for todo in todos:
        due = todo["due"] and date.fromisoformat(todo["due"])
        if not due:
            result["undated"] += 1
        elif due > end:
            result["later"] += 1
        elif due < start and todo["done_at"]:
            result["finished"] += 1
        else:
            result["rows"].append({"todo": todo, "left": place(max(due, start)), "overdue": due < start})
    result["rows"].sort(key=lambda row: row["todo"]["due"])
    return result
