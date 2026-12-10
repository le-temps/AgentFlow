"""Run with `uv run python tests/smoke_http.py` to check real HTTP routes."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request


def request(path, data=None, method=None):
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request("http://127.0.0.1:8767" + path,
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=3) as response:
        return response.status, response.read()


with tempfile.TemporaryDirectory() as directory:
    env = os.environ.copy()
    env["AGENTFLOW_DATA_DIR"] = directory
    env["AGENTFLOW_MODEL_API_KEY"] = ""  # exercise the documented local fallback
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "agentflow.app:app",
                             "--host", "127.0.0.1", "--port", "8767"],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(30):
            try:
                status, body = request("/api/health")
                break
            except OSError:
                time.sleep(0.2)
        else:
            raise RuntimeError("Server did not start")
        assert status == 200 and json.loads(body) == {"status": "ok"}
        page_status, page = request("/")
        assert page_status == 200
        asset = re.search(rb'src="(/assets/[^"]+\.js)"', page)
        assert asset and request(asset.group(1).decode())[0] == 200
        folder = json.loads(request("/api/folders", {"name": "案例"})[1])
        assert folder["id"]
        assert len(json.loads(request("/api/folders")[1])) == 1
        boundary = "agentflowtest"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"folder_id\"\r\n\r\n"
                f"{folder['id']}\r\n--{boundary}\r\nContent-Disposition: form-data; "
                "name=\"file\"; filename=\"notes.txt\"\r\nContent-Type: text/plain\r\n\r\n"
                "Budget is 100 yuan.\r\n" + f"--{boundary}--\r\n").encode()
        upload = urllib.request.Request("http://127.0.0.1:8767/api/documents", data=body,
                                        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(upload, timeout=3) as response:
            job = json.load(response)
        # Ingestion is async: poll the import job until the document is ready.
        doc_id = None
        for _ in range(60):
            imports = json.loads(request("/api/document-imports?limit=10")[1])["imports"]
            job_row = next((i for i in imports if i["id"] == job["import_id"]), None)
            if job_row and job_row["status"] == "done":
                doc_id = job_row["document_id"]
                break
            if job_row and job_row["status"] == "failed":
                raise RuntimeError(f"import failed: {job_row['error']}")
            time.sleep(0.2)
        assert doc_id, "document import did not finish"
        assert json.loads(request("/api/search?q=Budget")[1])[0]["document"] == "notes.txt"
        request("/api/documents/" + doc_id, method="DELETE")
        assert json.loads(request("/api/search?q=Budget")[1]) == []
        task = json.loads(request("/api/tasks", {"goal": "What is the budget?",
                                               "mode": "task", "require_plan_approval": True})[1])
        assert json.loads(request("/api/tasks/" + task["id"] + "/workers")[1]) == []
        for _ in range(50):
            detail = json.loads(request("/api/tasks/" + task["id"])[1])
            if detail["status"] == "waiting_approval":
                break
            time.sleep(0.1)
        assert detail["status"] == "waiting_approval", detail
        request("/api/tasks/" + task["id"] + "/approve-plan", {})
        for _ in range(50):
            detail = json.loads(request("/api/tasks/" + task["id"])[1])
            if detail["status"] == "completed":
                break
            time.sleep(0.1)
        assert detail["status"] == "completed", detail
        assert "没有足够证据" in detail["result"]
        print("HTTP smoke: workbench, files, approval, trace and fallback OK")
    finally:
        if os.name == "nt":
            # The venv launcher can own a child Python process on Windows.
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            proc.terminate()
        proc.wait(timeout=5)
