"""Build the version and NLP aggregates inside an isolated batch database."""

def statements(db):
    def table(name, select):
        return f"CREATE TABLE {db}.{name} STORED AS ORC AS {select}"

    def view(name, select):
        return f"CREATE VIEW {db}.{name} AS {select}"

    yield table("patches", "SELECT * FROM hadoop_delivery.patches")
    yield table("patch_items", "SELECT * FROM hadoop_delivery.patch_items")
    yield table("item_dict", "SELECT * FROM nlp_topic.item_dict")
    offsets = ", ".join(map(str, range(-14, 15)))
    yield table("patch_calendar", f"""
        SELECT p.appid AS appid, p.patch_id AS patch_id,
               CAST(CAST(date_add(p.release_date, o.day_offset) AS DATE) AS STRING) AS utc_date,
               o.day_offset AS day_offset,
               CAST(datediff(date_add(p.release_date, 15), '1970-01-01') AS BIGINT) * 86400 AS window_end_excl
        FROM {db}.patches p LATERAL VIEW explode(array({offsets})) o AS day_offset
    """)
    yield table("app_languages", f"""
        SELECT DISTINCT appid, lang_group FROM (
            SELECT p.appid AS appid, l.lang_group AS lang_group
            FROM {db}.patches p LATERAL VIEW explode(array('all', 'chinese', 'en')) l AS lang_group
            UNION ALL
            SELECT CAST(appid AS INT) AS appid, language_std AS lang_group FROM {db}.reviews_v1
        ) groups_by_app
    """)
    yield table("day_atomic", f"""
        SELECT c.appid AS appid, c.patch_id AS patch_id, c.utc_date AS utc_date,
               r.language_std AS lang, COUNT(*) AS reviews,
               SUM(IF(r.voted_up, 1, 0)) AS recommended,
               SUM(IF(r.updated_ts >= c.window_end_excl, 1, 0)) AS edited_after_window
        FROM {db}.reviews_v1 r JOIN {db}.patch_calendar c
        ON r.appid = CAST(c.appid AS STRING) AND r.created_date = c.utc_date
        GROUP BY c.appid, c.patch_id, c.utc_date, r.language_std
    """)
    yield table("patch_daily", f"""
        SELECT c.appid AS appid, c.patch_id AS patch_id, c.utc_date AS utc_date,
               c.day_offset AS day_offset, l.lang_group AS language_group,
               COALESCE(g.reviews, 0) AS reviews, COALESCE(g.recommended, 0) AS recommended,
               CASE WHEN g.reviews > 0 THEN CAST(g.recommended AS DOUBLE)/g.reviews END AS recommendation_rate,
               COALESCE(g.edited_after_window, 0) AS edited_after_window
        FROM {db}.patch_calendar c JOIN {db}.app_languages l ON c.appid = l.appid
        LEFT JOIN (
            SELECT a.appid, a.patch_id, a.utc_date, grp,
                   SUM(a.reviews) AS reviews, SUM(a.recommended) AS recommended,
                   SUM(a.edited_after_window) AS edited_after_window
            FROM {db}.day_atomic a
            LATERAL VIEW explode(CASE WHEN a.lang IN ('zh-Hans','zh-Hant')
                THEN array('all','chinese',a.lang) ELSE array('all',a.lang) END) t AS grp
            GROUP BY a.appid, a.patch_id, a.utc_date, grp
        ) g ON c.appid = g.appid AND c.patch_id = g.patch_id
            AND c.utc_date = g.utc_date AND l.lang_group = g.grp
    """)
    yield table("patch_phase", f"""
        SELECT appid, patch_id, language_group, phase, COUNT(*) AS window_days,
               SUM(IF(reviews > 0, 1, 0)) AS covered_days, SUM(reviews) AS reviews,
               SUM(recommended) AS recommended,
               CASE WHEN SUM(reviews) > 0 THEN CAST(SUM(recommended) AS DOUBLE)/SUM(reviews) END AS recommendation_rate,
               SUM(edited_after_window) AS edited_after_window
        FROM (
            SELECT d.*, CASE WHEN day_offset < 0 THEN 'before'
                WHEN day_offset = 0 THEN 'release' ELSE 'after' END AS phase
            FROM {db}.patch_daily d
        ) days_by_phase GROUP BY appid, patch_id, language_group, phase
    """)
    counts = ", ".join(
        f"MAX(CASE WHEN phase = '{phase}' THEN {column} END) AS {phase}_{alias}"
        for phase in ("before", "release", "after")
        for column, alias in (("reviews", "reviews"), ("recommended", "recommended"),
                              ("recommendation_rate", "rate"))
    )
    yield table("patch_comparison", f"""
        SELECT appid, patch_id, language_group, before_reviews, before_recommended, before_rate,
               release_reviews, release_recommended, release_rate, after_reviews, after_recommended, after_rate,
               (after_rate - before_rate) * 100 AS change_percentage_points
        FROM (SELECT appid, patch_id, language_group, {counts}
              FROM {db}.patch_phase GROUP BY appid, patch_id, language_group) comparison
    """)
    # Only carry verified historical quotes whose review, date, verdict and evidence still match.
    yield table("verified_quotes", f"""
        SELECT q.* FROM hadoop_delivery.verified_quotes q JOIN {db}.reviews_v1 r
        ON CAST(q.appid AS STRING) = r.appid AND q.review_id = r.review_id
        WHERE q.created_ts = r.created_ts AND q.updated_ts = r.updated_ts
          AND q.voted_up = r.voted_up AND q.language_std = r.language_std
          AND length(q.evidence) > 0 AND instr(r.review_text, q.evidence) > 0
    """)
    yield table("item_patch_summary", f"""
        SELECT item_id, MAX(item_title) AS item_title, patch_id,
               SUM(IF(window_bucket = 'pre_14d',1,0)) AS pre_14d,
               SUM(IF(window_bucket = 'release_day',1,0)) AS release_day,
               SUM(IF(window_bucket = 'post_14d',1,0)) AS post_14d,
               SUM(IF(window_bucket = 'out_of_window',1,0)) AS out_of_window
        FROM {db}.item_sentiment_detail GROUP BY item_id, patch_id
    """)
    yield table("item_distribution", f"""
        SELECT item_id, MAX(item_title) AS item_title, appid, MAX(game_name) AS game,
               aspect, sentiment, COUNT(*) AS count
        FROM {db}.item_sentiment_detail GROUP BY item_id, appid, aspect, sentiment
    """)
    yield table("v_patch_item_window_counts", f"""
        SELECT i.appid AS appid, i.patch_id AS patch_id, i.item_id AS item_id, i.title AS title,
               i.title_en AS title_en, i.section AS section, i.description AS description,
               i.source_url AS source_url, i.aliases_zh AS aliases_zh, i.aliases_en AS aliases_en,
               i.annotation_note AS annotation_note,
               COALESCE(r.zh_rule_hits, 0) AS zh_rule_hits,
               COALESCE(q.verified_quote_count, 0) AS verified_quote_count
        FROM {db}.patch_items i
        LEFT JOIN (
            SELECT d.patch_id, d.item_id, COUNT(*) AS zh_rule_hits
            FROM {db}.item_sentiment_detail d JOIN {db}.reviews_v1 r
            ON d.appid = r.appid AND d.review_id = r.review_id
            WHERE r.language_std IN ('zh-Hans','zh-Hant')
              AND d.window_bucket IN ('pre_14d','release_day','post_14d')
            GROUP BY d.patch_id, d.item_id
        ) r ON i.patch_id = r.patch_id AND i.item_id = r.item_id
        LEFT JOIN (
            SELECT appid, patch_id, item_id, COUNT(*) AS verified_quote_count
            FROM {db}.verified_quotes WHERE day_offset BETWEEN -14 AND 14
            GROUP BY appid, patch_id, item_id
        ) q ON i.appid = q.appid AND i.patch_id = q.patch_id AND i.item_id = q.item_id
    """)
    for alias, source in (
        ("reviews_latest", "reviews_v1"), ("dim_patch", "patches"), ("dim_item", "patch_items"),
        ("ads_patch_compare", "patch_comparison"), ("ads_patch_daily", "patch_daily"),
        ("ads_patch_stage", "patch_phase"),
    ):
        yield view(alias, f"SELECT * FROM {db}.{source}")


def topic_distribution(db, suffix):
    return f"""CREATE TABLE {db}.topic_distribution{suffix} STORED AS ORC AS
        SELECT aspect, MAX(name_zh) AS name_zh, sentiment, COUNT(*) AS count
        FROM {db}.topic_sentiment_detail{suffix} GROUP BY aspect, sentiment"""
