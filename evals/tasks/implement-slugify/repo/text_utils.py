"""Small text helpers."""


def slugify(title: str) -> str:
    """Turn a title into a URL slug.

    Lowercase ASCII letters and digits, words joined by single hyphens, no
    leading or trailing hyphen. Accented letters lose their accents
    ("Café" becomes "cafe"); any other character separates words.
    """
    raise NotImplementedError
