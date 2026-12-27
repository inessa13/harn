"""Ordered environment selection and durable deployment checkpoints."""

import json

from .interfaces import Blocked


def selection(active, requested):
    names = list(active if requested is None else requested)
    if not names or names != [name for name in active if name in names]:
        raise Blocked("Release environments changed. Open a new preview.")
    return names


def picker(token, data):
    selected = data["selected"]
    rows = []
    for i, name in enumerate(data["active"]):
        checked = name in selected
        rows.append([dict(text=("✓ " if checked else "") + name, callback_data=f"rel:e{i}:{token}")])
    rows.append([dict(text="Continue", callback_data=f"rel:go:{token}"),
                 dict(text="Cancel", callback_data=f"rel:x:{token}")])
    return json.dumps(dict(inline_keyboard=rows))


def toggle(data, index):
    active = data["active"]
    names = set(data["selected"]) ^ {active[index]}
    if names:
        data["selected"] = [name for name in active if name in names]


def saved(row, data):
    return json.loads(row.rollout) if getattr(row, "rollout", None) else data.get("targets", {})


def pending(targets):
    return next((name for name, item in targets.items() if item["state"] != "RELEASED"), None)


def checkpoint(row, state, reason, run, deployment):
    """Return the new journal, and indicate whether to clear the active run for another target."""
    targets = saved(row, json.loads(getattr(row, "snapshot", "{}")))
    if not targets:
        return None, False
    target = targets[pending(targets)]
    if state in ("DEPLOYING", "UNKNOWN", "RELEASED", "FAILED"):
        target.update(state=state, reason=reason)
    if run:
        target.update(run_id=run.id, run_url=run.url)
    if deployment:
        target["deployment_id"] = deployment
    if state == "RELEASED" and not (target.get("run_id") and target.get("deployment_id")):
        raise Blocked("Missing environment deployment evidence.")
    return json.dumps(targets), state == "RELEASED" and pending(targets) is not None


def progress(targets):
    count = sum(item["state"] == "RELEASED" for item in targets.values())
    icons = {"RELEASED": "✅", "FAILED": "❌", "UNKNOWN": "⚠️", "DEPLOYING": "⏳"}
    lines = [f"Environments: {count}/{len(targets)}"]
    for name, item in targets.items():
        lines.append(f"{icons.get(item['state'], '⬜')} {name}")
    return "\n".join(lines)
