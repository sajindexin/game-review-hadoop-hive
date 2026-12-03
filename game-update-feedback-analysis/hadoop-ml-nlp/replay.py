"""Replay the recorded association-model and bilingual NLP jobs on the group cluster."""
import argparse
import base64
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4
from zipfile import ZipFile

from cluster_io import JobFiles, json_bytes

HERE = Path(__file__).resolve().parent
STAGES = ("join", "training", "nlp", "window")
RESULTS = "/datasets/agent/query-results/ml-nlp"
HOLDOUT = "/datasets/agent/datasets/ml-training-sets/20261202-v1/rbt3/test/holdout_ids.json"


def read_json(filename):
    return json.loads((HERE / filename).read_bytes())


def parquet_dir(value):
    if not re.fullmatch(r"/datasets/(?:game_reviews/|agent/datasets/)[\w./=-]+", value):
        raise argparse.ArgumentTypeError("Expected a published reviews directory under /datasets")
    if any(part in ("", ".", "..") for part in value[1:].split("/")):
        raise argparse.ArgumentTypeError("Invalid HDFS directory component")
    return value


def check_package(config):
    for filename, expected in config["code"].items():
        path = HERE / "payload" / filename
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("Payload hash mismatch: " + filename)
        worker = "ml_worker.py" if filename.startswith("steam_ml_") else "nlp_worker.py"
        with ZipFile(path) as archive:
            original = archive.read("__main__.py").decode("utf-8").splitlines()
        if original != (HERE / "workers" / worker).read_text("utf-8").splitlines():
            raise ValueError("Readable source does not match the payload: " + worker)
    for stage in STAGES:
        sql = (HERE / "sql" / (stage + ".hql")).read_text("utf-8")
        if '${hivevar:run_root}' not in sql:
            raise ValueError("Missing run output directory: " + stage)


def verify_recorded(files, config, recorded):
    root = config["original"]
    metrics = json.loads(files.read(root + "/model/metrics.json"))
    window = json.loads(files.read(root + "/evidence/window-nlp-result.json"))
    model_hash = hashlib.sha256(files.read(root + "/model/model.joblib")).hexdigest()
    if (model_hash != recorded["model_sha256"] or model_hash != metrics["model_sha256"]
            or metrics["train"]["usable_reviews"] != recorded["train_reviews"]
            or metrics["test"]["reviews"] != recorded["test_reviews"]
            or window["rows"] != recorded["window_reviews"]
            or window["by_language"] != recorded["by_language"]):
        raise ValueError("Shared HDFS results differ from the recorded run")
    return {"input": metrics["input_parquet"], "run": root, "container": metrics["container"],
            "train_reviews": metrics["train"]["usable_reviews"],
            "test_reviews": metrics["test"]["reviews"], "test_f1": metrics["test"]["f1"],
            "window_reviews": window["rows"], "window_containers": window["containers"]}


def submit(files, config, output, source, logdir):
    from hive_run import execute, session

    interpreter = config["runtimes"][0]["hdfs"]
    nlp = next(name for name in config["code"] if name.startswith("steam_nlp_"))
    count = None
    for stage in STAGES:
        sql = (HERE / "sql" / (stage + ".hql")).read_text("utf-8")
        sql = sql.replace('${hivevar:run_root}', output)
        if source and stage != "training":
            sql = sql.replace("game_reviews.reviews_v1", "steam_ml_uploaded_reviews")
        logpath = logdir / (stage + ".log")
        with session() as cursor, logpath.open("w", encoding="utf-8") as log:
            if source and stage != "training":
                execute(cursor, "CREATE TEMPORARY EXTERNAL TABLE steam_ml_uploaded_reviews "
                        "LIKE game_reviews.reviews_v1 LOCATION 'hdfs://namenode:8020"
                        + source + "'", log)
            if stage in ("nlp", "window"):
                execute(cursor, "ADD ARCHIVE hdfs://namenode:8020" + interpreter, log)
                execute(cursor, "ADD FILE hdfs://namenode:8020" + output + "/code/" + nlp, log)
            for statement in sql.split(";"):
                if statement.strip():
                    rows = execute(cursor, statement.strip(), log)
                    if rows is not None:
                        count = rows
        files.write_once(output + "/evidence/" + stage + ".log", logpath.read_bytes())
        print(f"Finished {stage}: {logpath}", flush=True)
    if not count:
        raise ValueError("Independent Hive window count is missing")
    (logdir / "independent-count.json").write_bytes(json_bytes(count))
    return count


def publish_model(files, root, recorded):
    artifacts = {}
    predictions = []
    for result in files.json_rows(root + "/association"):
        key, value = result["artifact"], result["content"]
        if key == "prediction":
            predictions.append(value)
        elif key in artifacts:
            raise ValueError("Duplicate model artifact: " + key)
        else:
            artifacts[key] = value
    if set(artifacts) != {"model.joblib.b64", "metrics.json", "evaluation.json",
                          "selection.json", "train-eval.log"}:
        raise ValueError("Incomplete association-job output")
    model = base64.b64decode(artifacts.pop("model.joblib.b64"), validate=True)
    metrics = artifacts["metrics.json"]
    if (hashlib.sha256(model).hexdigest() != metrics["model_sha256"]
            or metrics["train"]["usable_reviews"] != recorded["train_reviews"]
            or len({r["review_id"] for r in predictions}) != len(predictions)
            or len(predictions) != metrics["test"]["reviews"]
            or len(predictions) != recorded["test_reviews"]
            or not metrics["container"]):
        raise ValueError("Invalid model, training log provenance, or independent predictions")
    files.write_once(root + "/model/model.joblib", model)
    lines = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in predictions)
    files.write_once(root + "/model/predictions.jsonl", lines.encode())
    for name, value in artifacts.items():
        data = value.encode() if isinstance(value, str) else json_bytes(value)
        files.write_once(root + "/model/" + name, data)
    return metrics


def verify_nlp(files, output, source, count):
    held = list(files.json_rows(output + "/nlp-holdout"))
    expected = set(map(str, json.loads(files.read(HOLDOUT))))
    if len(held) != 48 or {r["review_id"] for r in held} != expected:
        raise ValueError("Unexpected held-out NLP reviews")
    ids = set()
    languages = Counter()
    for row in files.json_rows(output + "/nlp-stardew-15"):
        if row["review_id"] in ids or source.rstrip("/") + "/" not in row["source"]:
            raise ValueError("Duplicate review or unexpected HDFS input")
        ids.add(row["review_id"])
        languages[row["language"]] += 1
    independent = {language: total for language, total, unique in count if total == unique}
    if len(independent) != len(count) or dict(languages) != independent:
        raise ValueError("NLP output differs from the independent Hive count")
    return {"heldout_nlp": len(held), "window_reviews": len(ids), "by_language": languages}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-package", action="store_true", help="Verify local worker archives and SQL offline.")
    mode.add_argument("--verify-only", action="store_true", help="Check recorded artifacts in HDFS without submitting a job.")
    parser.add_argument("--parquet-dir", type=parquet_dir, help="Admin-published HDFS reviews directory for the full v1 batch.")
    args = parser.parse_args()
    if args.parquet_dir and (args.check_package or args.verify_only):
        parser.error("--parquet-dir selects input for a new run")
    config = read_json("metadata.json")
    recorded = read_json("recorded-run.json")
    check_package(config)
    if args.check_package:
        print("Verified two recorded Python payloads, their readable sources, and four Hive SQL files.")
        return
    files = JobFiles()
    if args.verify_only:
        print(json_bytes(verify_recorded(files, config, recorded)).decode())
        return
    for runtime in config["runtimes"]:
        if files.status(runtime["hdfs"])["length"] != runtime["bytes"]:
            raise ValueError("Unexpected size for HDFS runtime: " + runtime["hdfs"])
    batch = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex
    output = RESULTS + "/" + batch
    logdir = HERE / "runs" / batch
    logdir.mkdir(parents=True)
    if files.exists(output):
        raise FileExistsError(output)
    files.files.mkdir(output + "/code")
    print("HDFS output:", output, flush=True)
    for name in config["code"]:
        files.write_once(output + "/code/" + name, (HERE / "payload" / name).read_bytes())
    count = submit(files, config, output, args.parquet_dir, logdir)
    metrics = publish_model(files, output, recorded)
    source = args.parquet_dir or "/datasets/game_reviews/v1"
    summary = {"results": output, "input": source, "training": metrics,
               **verify_nlp(files, output, source, count)}
    data = json_bytes(summary)
    files.write_once(output + "/evidence/replay.json", data)
    (logdir / "replay.json").write_bytes(data)
    print(data.decode())


if __name__ == "__main__":
    main()
