ADD ARCHIVE hdfs://namenode:8020/datasets/agent/datasets/ml-job-runtime/py311_a4afb064b9d698.tar.gz;
ADD ARCHIVE hdfs://namenode:8020/datasets/agent/datasets/ml-job-runtime/ml_site_e4b7b5b2da0656.tar.gz;
ADD FILE hdfs://namenode:8020${hivevar:run_root}/code/steam_ml_64d394560a26.pyz;
CREATE TEMPORARY EXTERNAL TABLE steam_ml_joined
(app string,rid string,lang string,source_file string,label_file string,body64 string,gold64 string)
ROW FORMAT DELIMITED FIELDS TERMINATED BY '\t' STORED AS TEXTFILE
LOCATION 'hdfs://namenode:8020${hivevar:run_root}/joined';
INSERT OVERWRITE DIRECTORY 'hdfs://namenode:8020${hivevar:run_root}/association'
SELECT TRANSFORM(grouped.app,grouped.rid,grouped.lang,grouped.source_file,
                 grouped.label_file,grouped.body64,grouped.gold64)
USING './py311_a4afb064b9d698.tar.gz/python/bin/python3.11 steam_ml_64d394560a26.pyz ml_site_e4b7b5b2da0656.tar.gz' AS (record string)
FROM (SELECT app,rid,lang,source_file,label_file,body64,gold64 FROM steam_ml_joined
      DISTRIBUTE BY length(rid)-length(rid)) grouped;
