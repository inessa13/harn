"""One-shot Git credential helper for one repository on a supported HTTPS host."""

import re
import sys
from pathlib import Path


def main(token_file: str, host: str, expected_path: str, operation: str) -> None:
    if operation != "get" or host not in {"github.com", "bitbucket.org"}:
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
    if fields != {"protocol": "https", "host": host, "path": expected_path}:
        return

    try:
        token = Path(token_file).read_bytes().removesuffix(b"\n").removesuffix(b"\r")
    except OSError:
        token = b""
    if host == "bitbucket.org":
        if not re.fullmatch(rb"[!-~]+", token):
            print("Invalid Bitbucket token.", file=sys.stderr)
            print("quit=true")
            return
        username = b"x-bitbucket-api-token-auth"
    elif not re.fullmatch(rb"[A-Za-z0-9_]+", token):
        print("Invalid GitHub Git token file.", file=sys.stderr)
        print("quit=true")
        return
    else:
        username = b"x-access-token"
    sys.stdout.buffer.write(b"username=" + username + b"\npassword=" + token + b"\n\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
