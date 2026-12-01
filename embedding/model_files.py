"""Prepare the pinned public multilingual-e5-small files and check them before use."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen


FILES = {
    "model_int8.onnx": {
        "path": "onnx/model_int8.onnx",
        "size": 118054593,
        "sha256": "4d24e2bc01a447951524466ef533e52944bf48509e6552810bcee1a2711cb02c",
        "huggingface": "761b726dd34fb83930e26aab4e9ac3899aa1fa78",
        "modelscope": "252d0dcb679dda2c7b6fd5bbfed15df3c7feaebf",
    },
    "tokenizer.json": {
        "path": "tokenizer.json",
        "size": 17082730,
        "sha256": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
        "huggingface": "47e7f554d04b0779fbadcc680936cb21826ba3ec",
        "modelscope": "a68f91cc31363a52c34be8cd041f2cdb10c44017",
    },
}
SOURCES = {
    "huggingface": "https://huggingface.co/Xenova/multilingual-e5-small/resolve",
    "modelscope": "https://modelscope.cn/models/Xenova/multilingual-e5-small/resolve",
}


def verified(path, spec):
    if not path.is_file() or path.stat().st_size != spec["size"]:
        return False
    checksum = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest() == spec["sha256"]


def prepare(directory, source, local):
    directory.mkdir(parents=True, exist_ok=True)
    for name, spec in FILES.items():
        target = directory / name
        if verified(target, spec):
            print(f"Verified {name}")
            continue
        if local:
            stream = (local / name).open("rb")
        else:
            url = f"{SOURCES[source]}/{spec[source]}/{spec['path']}"
            stream = urlopen(Request(url, headers={"User-Agent": "star-notebook-model/1"}), timeout=60)
        with stream, NamedTemporaryFile(dir=directory, delete=False) as out:
            tmp = Path(out.name)
            try:
                shutil.copyfileobj(stream, out, length=1024 * 1024)
                out.flush()
                if not verified(tmp, spec):
                    raise ValueError(f"Checksum mismatch for {name}")
                os.chmod(tmp, 0o644)  # The read-only inference container runs as a separate UID.
                tmp.replace(target)
            finally:
                tmp.unlink(missing_ok=True)
        print(f"Prepared {name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="local", type=Path, help="use these existing files")
    parser.add_argument("--source", choices=SOURCES, default="huggingface")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent / "model")
    args = parser.parse_args()
    prepare(args.output, args.source, args.local)
