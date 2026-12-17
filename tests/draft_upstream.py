"""Local Responses API fixture used by the Docker contract test."""

import json
import os
import shlex

from aiohttp import web


async def responses(request):
    if request.headers.get("Authorization") != "Bearer upstream-test-key":
        raise web.HTTPUnauthorized()
    body = await request.json()
    inputs = json.dumps(body["input"])
    if "Read two projects" not in inputs:
        raise web.HTTPBadRequest()
    models = json.loads(os.environ["DRAFT_MODELS"])
    if body.get("model") != models["Use the release branch" in inputs]:
        raise web.HTTPBadRequest(text="Unexpected model for the reservation")
    result = {"questions": ["Which branch?"]}
    if "Use the release branch" in inputs:
        result = {"summary": "Drafted for release"}
    item = {"type": "message", "role": "assistant", "id": "msg_test", "status": "completed",
            "content": [{"type": "output_text", "text": json.dumps(result)}]}
    if "Use the release branch" in inputs:
        revised = "Add rollback instructions" in inputs
        call_id = "call_revision_2" if revised else "call_revision_1"
        files = json.loads(os.environ["DRAFT_FILES"])
        if revised:
            files["design.md"] += "\nInclude rollback instructions for the release.\n"
            item["content"][0]["text"] = json.dumps({"summary": "Added rollback instructions."})
        if not any(entry.get("type") == "function_call_output" and entry.get("call_id") == call_id
                   for entry in body["input"]):
            script = ("from pathlib import Path\n"
                      f"for name, contents in {files!r}.items():\n"
                      "    path = Path('openspec/changes/task-1') / name\n"
                      "    path.parent.mkdir(parents=True, exist_ok=True)\n"
                      "    path.write_text(contents)\n")
            item = {"type": "function_call", "id": "fc_" + call_id, "call_id": call_id,
                    "name": "exec_command", "arguments": json.dumps({"cmd": "python3 -c " + shlex.quote(script)}),
                    "status": "completed"}
    response = {"id": "resp_test", "object": "response", "status": "completed", "output": [item]}
    events = [
        {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": response},
    ]
    data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return web.Response(text=data, content_type="text/event-stream")


app = web.Application(client_max_size=32 * 1024**2)
app.router.add_post("/v1/responses", responses)
web.run_app(app, port=8080)
