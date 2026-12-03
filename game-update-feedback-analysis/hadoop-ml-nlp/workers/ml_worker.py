"""Train the original two-stage association model inside a single Tez reducer."""
from __future__ import annotations
from collections import Counter
from contextlib import redirect_stdout
from datetime import datetime,timezone
from pathlib import Path
from time import monotonic
import base64
import hashlib
import io
import json
import os
import platform
import sys
import tempfile
import zipfile

def utc():return datetime.now(timezone.utc).isoformat()
def summary_record(key,value):
    print(json.dumps({"artifact":key,"content":value},ensure_ascii=True,separators=(',',':')))
def write_rows(path,rows):
    path.parent.mkdir(exist_ok=True,parents=True)
    with path.open('w',encoding='utf8',newline='\n') as stream:
        for row in rows:stream.write(json.dumps(row,ensure_ascii=False)+'\n')
def working_rows(order):
    splits={'legacy':[], 'development':[], 'test':[]}
    paths=set();labels=set();seen=set();spaces=0
    for line in sys.stdin.buffer:
        app,rid,lang,origin,labelpath,body,gold=line.rstrip(b'\r\n').decode().split('\t')
        key=app+':'+rid
        assert key in order and key not in seen,key
        seen.add(key);paths.add(origin);labels.add(labelpath)
        split,position=order[key]
        row=json.loads(base64.b64decode(gold))
        assert (str(row['appid']),str(row['review_id']))==(app,rid)
        text=base64.b64decode(body).decode('utf8')
        assert text.split()==row['review'].split(),key
        spaces+=text!=row['review']
        # Always supply the model with Zhang's HDFS text, including its original line breaks.
        row['review']=text
        splits[split].append((position,row))
    if not seen:return None
    assert seen==set(order),(len(seen),len(order))
    sorted_splits={name:[r for _,r in sorted(items,key=lambda e:e[0])] for name,items in splits.items()}
    return sorted_splits,sorted(paths),sorted(labels),spaces
def main():
    for key in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS'):
        os.environ[key]='1'
    started=utc();tic=monotonic()
    zipname=sys.argv[0]
    site=(Path(sys.argv[1])/'site').resolve()
    sys.path.insert(0,str(site))
    with zipfile.ZipFile(zipname) as archive:
        order=json.loads(archive.read('order.json'))
        data=working_rows(order)
        if not data:return
        splits,clean_paths,label_paths,spaces=data
        with tempfile.TemporaryDirectory(prefix='steam-fit-',dir='.') as td:
            root=Path(td).resolve()
            for name in archive.namelist():
                if name.startswith('project/'):archive.extract(name,root)
            root=root/'project'
            group=root/'黄静雯_全组评测改动关联'
            dev=group/'development_AI标注.jsonl';sealed=group/'sealed_test_AI标注.jsonl'
            write_rows(root/'黄静雯_评测标注'/'AI逐条复核250条.jsonl',splits['legacy'])
            write_rows(dev,splits['development'])
            train_ids={str(r['review_id']) for r in splits['legacy']+splits['development']}
            held_ids={str(r['review_id']) for r in splits['test']}
            assert train_ids.isdisjoint(held_ids)
            sys.path.insert(0,str(group))
            import group_model,sklearn,numpy,scipy
            logs=io.StringIO()
            with redirect_stdout(logs):
                assert not sealed.exists()
                train_start=utc();group_model.train();train_end=utc()
                # Write the held-out rows only after training and model selection have completed.
                write_rows(sealed,splits['test'])
                group_model.evaluate();test_end=utc()
            selected=json.loads((group/'开发组选型.json').read_text('utf8'))
            evaluation=json.loads((group/'跨游戏独立评估.json').read_text('utf8'))
            predictions=[json.loads(x) for x in (group/'盲测逐条_selected.jsonl').read_text('utf8').splitlines()]
            model=(group/'全组关联模型.joblib').read_bytes()
            fit=selected['training_counts'][selected['selected']]
            test=evaluation['results']['selected']['overall']['all']
            assert fit['usable_reviews']==418 and test['reviews']==192 and len(predictions)==192
            result={'model':'hjw_group_patch_v1','selected':selected['selected'],'selected_threshold':selected['thresholds'][selected['selected']],'train':fit,'test':test,
                    'n_labelled':sum(map(len,splits.values())), 'source_texts_exact':len(order)-spaces,'source_texts_whitespace_only':spaces,
                    'heldout_apps':selected['held_out_games'],'train_test_review_overlap':0,'input_parquet':clean_paths,'hdfs_label_inputs':label_paths,
                    'start_utc':started,'fit_start_utc':train_start,'fit_end_utc':train_end,'eval_end_utc':test_end,'worker_elapsed_s':round(monotonic()-tic,3),
                    'container':os.environ.get('CONTAINER_ID'),'python':platform.python_version(),'sklearn':sklearn.__version__,'numpy':numpy.__version__,'scipy':scipy.__version__,
                    'model_sha256':hashlib.sha256(model).hexdigest(),'heldout_file_materialized_after_fit':True}
            assert result['container']
            summary_record('metrics.json',result)
            summary_record('model.joblib.b64',base64.b64encode(model).decode())
            summary_record('train-eval.log',logs.getvalue())
            summary_record('selection.json',selected)
            summary_record('evaluation.json',evaluation)
            for row in predictions:summary_record('prediction',row)
if __name__=='__main__':main()
