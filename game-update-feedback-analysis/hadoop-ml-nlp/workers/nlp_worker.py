"""Use the project's bilingual ABSA rules on a stream of warehouse reviews."""
import base64
import json
import os
import platform
import sys
from importlib.util import find_spec

from rule_labeler import label_review
from lexicon import ASPECTS

def main():
    runtime = {
        "container": os.environ.get("CONTAINER_ID") or os.environ.get("TEZ_CONTAINER_ID"),
        "python": platform.python_version(),
        "machine": platform.machine(),
        "libc": platform.libc_ver(),
        "scientific_packages": {name: bool(find_spec(name)) for name in ("numpy","scipy","sklearn","torch","transformers")},
    }
    for row in sys.stdin.buffer:
        app, rid, lang, source, encoded = row.rstrip(b"\r\n").decode("utf8").split("\t")
        text = base64.b64decode(encoded).decode("utf8")
        result = label_review(text, appid=app, lang="en" if lang=="en" else "zh")
        payload = {"appid":app, "review_id":rid, "language":lang, "source":source, "runtime":runtime, "taxonomy_size":len(ASPECTS), "result":result}
        print(json.dumps(payload,ensure_ascii=True,separators=(",",":")))
if __name__=="__main__":
    main()
