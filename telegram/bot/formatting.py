"""Text formatting shared by administrative reports."""
import re


def markdown_safe(text: str) -> str:
    return re.sub(r'([\\`*_{}\[\]()<>#+.!|~-])', r'\\\1', text)
