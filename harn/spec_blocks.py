"""Read the requirement and scenario blocks relevant to OpenSpec conflicts."""

import re
from collections import Counter


REQUIREMENT = re.compile(r"^### Requirement:[ \t]*(.+?)[ \t]*\r?$", re.MULTILINE)
RENAME = re.compile(r"^- (?:FROM|TO): `### Requirement: (.+)`\r?$", re.MULTILINE)
SCENARIO = re.compile(r"^#### Scenario:[ \t]*(.+?)[ \t]*\r?$", re.MULTILINE)
SECTION = re.compile(r"^## (ADDED|MODIFIED|REMOVED|RENAMED) Requirements[ \t]*\r?\n(.*?)(?=^## |\Z)",
                     re.MULTILINE | re.DOTALL)


def normalized(title):
    return " ".join(title.split()).casefold()


def blocks(text, pattern):
    matches = list(pattern.finditer(text))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        yield match[1], text[match.start():end].rstrip("\r\n")


def requirements(document):
    return [(normalized(title), block) for title, block in blocks((document or b"").decode(), REQUIREMENT)]


def operations(delta, kind):
    return [(name, block) for section, body in SECTION.findall(delta.decode()) if section == kind
            for name, block in blocks(body, REQUIREMENT)]


def omissions(original, replacement):
    approved = Counter(SCENARIO.findall(replacement))
    missing = []
    for title, text in blocks(original, SCENARIO):
        if approved[title]:
            approved[title] -= 1
        else:
            missing.append((title, text))
    return missing


def diagnostics(specs, files):
    issues = []
    for relative, delta in files.items():
        if not relative.startswith("specs/") or not relative.endswith("/spec.md"):
            continue
        live = dict(requirements(specs.get("openspec/" + relative)))
        for kind in ("MODIFIED", "ADDED", "REMOVED"):
            for name, block in operations(delta, kind):
                original = live.get(normalized(name))
                detail = ""
                if kind == "MODIFIED" and not original:
                    detail = "missing canonical requirement"
                elif original and REQUIREMENT.findall(original) != [name]:
                    detail = f"canonical spelling is '{REQUIREMENT.match(original)[1]}'"
                elif kind == "MODIFIED" and (missing := omissions(original, block)):
                    detail = "omitted scenarios: " + ", ".join(title for title, _ in missing)
                elif kind == "ADDED" and original and original != block:
                    detail = "conflicts with an existing requirement"
                if detail:
                    issues.append(f"{relative} {kind} '{name}': {detail}")
        renames = RENAME.findall(delta.decode())
        for source, target in zip(renames[::2], renames[1::2]):
            if normalized(source) not in live or normalized(target) in live:
                issues.append(f"{relative} RENAMED '{source}' to '{target}': check live requirement names")
    return "\n".join(issues)
