"""Exercise the installed model through a running *disposable* loopback Core."""
import argparse
import json
import urllib.request
from uuid import uuid4


def check(port):
    api = f"http://127.0.0.1:{port}/api"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(api + "/session", timeout=10) as response:
        token = json.load(response)["token"]

    def post(path, body):
        request = urllib.request.Request(
            api + "/v1/works" + path, data=json.dumps(body).encode(),
            headers={"X-Session-Token": token, "Content-Type": "application/json"},
        )
        with opener.open(request, timeout=60) as response:
            return json.load(response)

    work = post("", {"request_id": str(uuid4()), "title": "检索验收", "owner": "CI",
                     "requirement": "完成作品交付，保存版本。"})
    root = "/" + work["work_id"]
    artifact = post(root + "/artifacts", {
        "request_id": str(uuid4()), "expected_revision": work["revision"], "requirement_version": 1,
        "title": "片尾混音", "body": "片尾现场声音在第十一秒淡出，两秒后完全静音。",
    })
    query = {"requirement_version": 1, "input": "片尾现场声音在什么时候淡出？"}
    before = post(root + "/context-preview", query)
    if before["status"] != "OFF" or before["items"]:
        raise RuntimeError("Context returned before sharing consent")
    grant = post(root + "/context-sharing", {"request_id": str(uuid4()), "expected_revision": artifact["revision"],
                                            "enabled": True})
    found = post(root + "/context-preview", query)
    if found["status"] != "READY" or not any(
        item["ref"]["ref_id"] == artifact["artifact_id"] and item["ref"]["version"] == 1
        and "第十一秒" in item["body"] for item in found["items"]
    ):
        raise RuntimeError(f"Installed semantic retrieval failed ({found.get('reason_code', found['status'])})")
    if found["coverage"]["vector_index"] != "LOCAL" or found["coverage"]["vectors_reused"] != 0:
        raise RuntimeError("The isolated Work did not create its own persistent index")
    # The next HTTP request opens a separate database connection. Only the source
    # vectors are reused. This request's query is still evaluated by the bundled model.
    again = post(root + "/context-preview", query)
    if (again["coverage"]["vector_index"] != "LOCAL" or again["coverage"]["vectors_reused"] != 2
            or again["items"] != found["items"]):
        raise RuntimeError("The packaged Core did not reuse both persisted Work vectors")
    revoked = post(root + "/context-sharing", {"request_id": str(uuid4()), "expected_revision": grant["revision"],
                                               "enabled": False})
    if post(root + "/context-preview", query)["status"] != "OFF":
        raise RuntimeError("The prior Work grant remained readable after revocation")
    post(root + "/context-sharing", {"request_id": str(uuid4()), "expected_revision": revoked["revision"],
                                    "enabled": True})
    rebuilt = post(root + "/context-preview", query)
    if rebuilt["coverage"]["vectors_reused"] != 0 or rebuilt["items"] != found["items"]:
        raise RuntimeError("The new Work grant failed to rebuild from the original records")
    print("PACKAGED_WORK_VECTORS_VERIFIED")
    print("PACKAGED_WORK_CONTEXT_VERIFIED")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable-port", type=int, choices=range(1, 65536), metavar="PORT", required=True)
    check(parser.parse_args().disposable_port)
