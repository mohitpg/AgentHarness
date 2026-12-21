`from_roman("XIV")` in roman.py returns 16 instead of 14. Fix `from_roman`, and make it
raise ValueError for an empty string or for characters that aren't Roman numerals.
