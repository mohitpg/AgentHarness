"""Split a list into pages."""


def paginate(items: list, page: int, per_page: int) -> list:
    """The items on `page` (1-based), `per_page` at a time."""
    start = page * per_page
    return items[start : start + per_page]


def page_count(items: list, per_page: int) -> int:
    """How many pages `items` fills."""
    return len(items) // per_page
