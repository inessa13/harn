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
    rebase = "Resolve Git replay conflicts for task #11" in inputs
    # Implementation starts a new thread with the model selected during drafting.
    implementing = "Implement approved revision v2" in inputs
    if not rebase and not implementing and "Read two projects" not in inputs:
        raise web.HTTPBadRequest()
    models = json.loads(os.environ["DRAFT_MODELS"])
    if body.get("model") != models[implementing or "Use the release branch" in inputs]:
        raise web.HTTPBadRequest(text="Unexpected model for the reservation")
    result = {"questions": ["Which branch?"]}
    if rebase:
        result = {"summary": "Both changes retained", "files": {"report": "approved and new master\n"}}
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
    if implementing:
        repairing = "Fix the failed independent check" in inputs
        if repairing and "missing-fix-ui" not in inputs:
            raise web.HTTPBadRequest(text="Missing independent check log")
        call_id = "call_repair" if repairing else "call_implement"
        completed = next((entry for entry in body["input"] if entry.get("type") == "function_call_output"
                          and entry.get("call_id") == call_id), None)
        if completed:
            report = {"changes": "Updated API", "tests": "Node assertion passed"}
            if "implementation-check-passed" not in str(completed["output"]):
                report = {"error": str(completed["output"])}
            item = {"type": "message", "role": "assistant", "id": "msg_implemented", "status": "completed",
                    "content": [{"type": "output_text", "text": json.dumps(report)}]}
        else:
            script = r"""set -eu
                test -z "${HARN_GITHUB_TOKEN+x}${HARN_GITHUB_GIT_TOKEN_PATH+x}"
                test -z "${HARN_BITBUCKET_EMAIL+x}${HARN_BITBUCKET_API_TOKEN+x}"
                test -z "${OPENAI_API_KEY+x}${HARN_BOT_TOKEN+x}${GIT_SSH_COMMAND+x}"
                test ! -e /run/secrets/meta_key && test ! -e /run/secrets/github_git_token && test ! -e /var/run/docker.sock
                grep -q 'rollback instructions' openspec/changes/task-1/design.md
                sed -i 's/\[ \]/[x]/' openspec/changes/task-1/tasks.md
                npm install --prefix /tmp --fetch-retries=1 --no-audit --no-fund is-number@7.0.0
                node -e "require('assert')(require('/tmp/node_modules/is-number')(123))"
                echo updated >> repos/api/README
                git -C repos/api commit -am "Update API"
                echo implementation-check-passed
            """
            if repairing:
                script = """set -eu
                    grep -Fq '[x]' openspec/changes/task-1/tasks.md
                    grep -q updated repos/api/README
                    echo repaired >> repos/ui/README
                    git -C repos/ui commit -am "Repair UI"
                    echo implementation-check-passed
                """
            item = {"type": "function_call", "id": "fc_" + call_id, "call_id": call_id,
                    "name": "exec_command", "arguments": json.dumps({"cmd": script, "yield_time_ms": 30000}),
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
