CREATE VIEW IF NOT EXISTS hadoop_delivery.v_patch_item_window_counts
COMMENT 'Official patch items with Chinese NLP rule hits and all-language verified quotes in the 29-day release window'
AS
SELECT i.appid, i.patch_id, i.item_id, i.title, i.title_en, i.section, i.description,
       i.source_url, i.aliases_zh, i.aliases_en, i.annotation_note,
       COALESCE(r.zh_rule_hits, CAST(0 AS BIGINT)) AS zh_rule_hits,
       COALESCE(q.verified_quote_count, CAST(0 AS BIGINT)) AS verified_quote_count
FROM hadoop_delivery.patch_items i
LEFT JOIN (
    SELECT patch_id, item_id,
           SUM(COALESCE(pre_14d, 0) + COALESCE(release_day, 0) + COALESCE(post_14d, 0)) AS zh_rule_hits
    FROM nlp_topic.item_patch_summary
    GROUP BY patch_id, item_id
) r ON i.patch_id = r.patch_id AND i.item_id = r.item_id
LEFT JOIN (
    SELECT appid, patch_id, item_id, COUNT(*) AS verified_quote_count
    FROM hadoop_delivery.verified_quotes
    WHERE day_offset BETWEEN -14 AND 14
    GROUP BY appid, patch_id, item_id
) q ON i.appid = q.appid AND i.patch_id = q.patch_id AND i.item_id = q.item_id;
