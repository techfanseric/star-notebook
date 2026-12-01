"""A local CPU embedding endpoint compatible with Karakeep 0.35.0."""
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
from threading import Lock

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from model_files import FILES, verified


MODEL = "multilingual-e5-small-int8"
# Karakeep normalizes bookmark field values to a single line and separates fields with blank lines.
PROFILE = re.compile(r"\A(?:Title: [^\r\n]*\n\n)?Type: (?:text|link|asset)(?:\n\n|\Z)")
MAX_BYTES = 256 * 1024
MAX_BATCH = 16


class Encoder:
    def __init__(self, folder):
        for name, spec in FILES.items():
            if not verified(folder / name, spec):
                raise RuntimeError(f"Missing or invalid {name}. Run bin/model-prepare.")
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"), pad_token="<pad>")
        self.tokenizer.enable_truncation(max_length=512)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(folder / "model_int8.onnx"), options, providers=["CPUExecutionProvider"])
        self.inputs = [item.name for item in self.session.get_inputs()]
        self.lock = Lock()

    def embed(self, texts):
        tagged = [("passage: " if PROFILE.match(text) else "query: ") + text for text in texts]
        # Serialize inference to bound CPU and memory when lookups overlap indexing.
        with self.lock:
            tokens = self.tokenizer.encode_batch(tagged)
            fields = {
                "input_ids": np.array([row.ids for row in tokens], dtype=np.int64),
                "attention_mask": np.array([row.attention_mask for row in tokens], dtype=np.int64),
                "token_type_ids": np.array([row.type_ids for row in tokens], dtype=np.int64),
            }
            hidden = self.session.run(["last_hidden_state"], {name: fields[name] for name in self.inputs})[0]
            mask = fields["attention_mask"][:, :, None].astype(hidden.dtype)
            pooled = (hidden * mask).sum(axis=1) / mask.sum(axis=1)
            vectors = pooled / np.linalg.norm(pooled, axis=1, keepdims=True).clip(min=1e-12)
            return vectors.tolist(), int(fields["attention_mask"].sum())


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Keep bookmark text and search queries out of access logs.
        pass

    def reply(self, status, payload):
        data = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def error(self, status, message):
        self.reply(status, {"error": {"message": message}})

    def do_GET(self):
        if self.path == "/health":
            self.reply(200, {"status": "ready", "model": MODEL, "dimensions": 384})
        else:
            self.error(404, "Unknown resource")

    def do_POST(self):
        if self.path != "/v1/embeddings":
            return self.error(404, "Unknown resource")
        supplied = self.headers.get("Authorization", "").encode()
        if not hmac.compare_digest(supplied, self.server.authorization):
            return self.error(401, "Invalid API key")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.error(400, "Invalid Content-Length")
        if not 0 < length <= MAX_BYTES:
            return self.error(413, "Invalid request size")
        try:
            body = json.loads(self.rfile.read(length))
        except (UnicodeError, ValueError):
            return self.error(400, "Expected a JSON object")
        if not isinstance(body, dict) or body.get("model") != MODEL:
            return self.error(400, f"Expected model {MODEL}")
        if body.get("dimensions", 384) != 384 or body.get("encoding_format", "float") != "float":
            return self.error(400, "Expected float vectors of dimension 384")
        texts = body.get("input")
        if isinstance(texts, str):
            texts = [texts]
        if not isinstance(texts, list) or not 1 <= len(texts) <= MAX_BATCH or not all(isinstance(text, str) for text in texts):
            return self.error(400, "Expected a string or a batch of 1 to 16 strings")
        vectors, count = self.server.encoder.embed(texts)
        self.reply(200, {
            "object": "list", "model": MODEL,
            "data": [{"object": "embedding", "index": i, "embedding": vec} for i, vec in enumerate(vectors)],
            "usage": {"prompt_tokens": count, "total_tokens": count},
        })


if __name__ == "__main__":
    key = os.environ.get("E5_API_KEY")
    if not key:
        raise SystemExit("E5_API_KEY is required")
    model = Encoder(Path("/models"))
    with ThreadingHTTPServer(("0.0.0.0", 8080), Handler) as server:
        server.encoder = model
        server.authorization = ("Bearer " + key).encode()
        print(f"Ready: {MODEL}, CPU")
        server.serve_forever()
