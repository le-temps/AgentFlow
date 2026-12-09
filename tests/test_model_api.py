"""Check both supported OpenAI-compatible response shapes without network access."""

import io
import json
import os
import unittest
from unittest.mock import patch

from agentflow.runtime import gateway


class ModelAPITest(unittest.TestCase):
    def test_responses_json_extracts_message_text(self):
        body = {"status": "completed", "output": [
            {"type": "reasoning", "content": []},
            {"type": "message", "content": [{"type": "output_text", "text": "OK"}]},
        ]}
        settings = {"AGENTFLOW_MODEL_API_KEY": "test-key", "AGENTFLOW_MODEL_BASE_URL": "https://example.test/v1",
                    "AGENTFLOW_MODEL_NAME": "test-model", "AGENTFLOW_MODEL_API_STYLE": "responses"}
        with patch.dict(os.environ, settings), patch.object(gateway.urllib.request, "urlopen",
                                                  return_value=io.BytesIO(json.dumps(body).encode())) as opened:
            self.assertEqual(gateway.model("hello"), "OK")
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.test/v1/responses")
        self.assertEqual(json.loads(request.data)["model"], "test-model")

    def test_responses_stream_emits_text_deltas(self):
        lines = (b'data: {"type":"response.output_text.delta","delta":"O"}\n\n'
                 b'data: {"type":"response.output_text.delta","delta":"K"}\n\n'
                 b'data: {"type":"response.completed"}\n\n')
        pieces = []
        with patch.dict(os.environ, {"AGENTFLOW_MODEL_API_KEY": "test-key",
                                   "AGENTFLOW_MODEL_API_STYLE": "responses"}), patch.object(
                gateway.urllib.request, "urlopen", return_value=io.BytesIO(lines)):
            self.assertEqual(gateway.model("hello", on_delta=pieces.append), "OK")
        self.assertEqual(pieces, ["O", "K"])


if __name__ == "__main__":
    unittest.main()
