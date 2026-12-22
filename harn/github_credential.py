"""One-shot Git credential helper for a single GitHub HTTPS push."""

import re
import sys
from pathlib import Path


def main(token_file: str, expected_path: str, operation: str) -> None:
    if operation != "get":
        return

    fields = {}
    for line in sys.stdin:
        if line == "\n":
            break
        key, sep, value = line.rstrip("\n").partition("=")
        if not sep or key in fields:
            return
        if key in {"protocol", "host", "path"}:
            fields[key] = value
    if fields != {"protocol": "https", "host": "github.com", "path": expected_path}:
        return

    try:
        token = Path(token_file).read_bytes().removesuffix(b"\n").removesuffix(b"\r")
    except OSError:
        token = b""
    if not re.fullmatch(rb"[A-Za-z0-9_]+", token):
        print("Invalid GitHub Git token file.", file=sys.stderr)
        print("quit=true")
        return
    sys.stdout.buffer.write(b"username=x-access-token\npassword=" + token + b"\n\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
