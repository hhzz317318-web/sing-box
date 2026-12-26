"""JSON with optional comments, as used by sing-box node files."""
import json
import re


def parse_jsonc(text):
    # Preserve quoted URLs, paths and escaped quotes when removing comments.
    if "//" in text or "/*" in text:
        text = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*[\s\S]*?\*/',
                      lambda match: match[1] if match[1] is not None else " ", text)
    return json.loads(text)
