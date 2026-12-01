"""Run inside the embedding container to check inference and access controls."""
import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen


URL = "http://127.0.0.1:8080/v1/embeddings"
samples = [
    "Title: SQLite\n\nType: text\n\nContent excerpt: The VACUUM INTO command backs up a live SQLite database to a separate file.",
    "Type: link\n\nDomain: docs.python.org\n\nURL: https://docs.python.org/3/library/zipfile.html\n\nDescription: The ZIP file format is an archive and compression standard.",
    "如何备份正在使用的数据库？",
]
payload = json.dumps({"model": "multilingual-e5-small-int8", "input": samples}).encode()
req = Request(URL, data=payload, headers={"Content-Type": "application/json"})
try:
    urlopen(req, timeout=5).close()
except HTTPError as error:
    if error.code != 401:
        raise
else:
    raise RuntimeError("Unauthenticated inference unexpectedly succeeded")
req.add_header("Authorization", "Bearer " + os.environ["E5_API_KEY"])
with urlopen(req, timeout=20) as reply:
    output = json.load(reply)
vectors = [row["embedding"] for row in output["data"]]
if len(vectors) != 3 or any(len(v) != 384 for v in vectors):
    raise RuntimeError("Unexpected embedding size or batch length")
scores = [sum(a * b for a, b in zip(vectors[2], doc)) for doc in vectors[:2]]
if scores[0] <= scores[1]:
    raise RuntimeError(f"Unexpected ranking: {scores}")
print(f"Chinese query ranks SQLite above ZIP ({scores[0]:.4f} vs {scores[1]:.4f}), 384 dimensions; unauthenticated call rejected.")
