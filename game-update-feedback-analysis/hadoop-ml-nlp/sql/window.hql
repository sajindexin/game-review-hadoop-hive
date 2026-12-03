INSERT OVERWRITE DIRECTORY 'hdfs://namenode:8020${hivevar:run_root}/nlp-stardew-15'
SELECT TRANSFORM(r.appid,r.review_id,r.language_std,r.origin,r.body64)
USING './py311_a4afb064b9d698.tar.gz/python/bin/python3.11 steam_nlp_3cb819ba62af.pyz' AS (record string)
FROM (SELECT appid,review_id,language_std,INPUT__FILE__NAME AS origin,
             base64(encode(review_text,'UTF-8')) AS body64 FROM game_reviews.reviews_v1
      WHERE appid='413150' AND created_ts >= 1607299200 AND created_ts < 1609804800 AND language_std IN ('en','zh-Hans','zh-Hant')) r;
SELECT language_std,COUNT(*),COUNT(DISTINCT review_id) FROM game_reviews.reviews_v1 WHERE appid='413150' AND created_ts >= 1607299200 AND created_ts < 1609804800 AND language_std IN ('en','zh-Hans','zh-Hant') GROUP BY language_std;
