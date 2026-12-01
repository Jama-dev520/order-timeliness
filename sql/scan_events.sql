-- ============================================================================
--  PUDO 扫描事件导出（MySQL 8.0+）  源表：t_trace_tracking_event_jv
--  输出与 data/PUDO扫描事件.xlsx 一致（2026-11-30 快照：582 行 / 581 单），6 列：
--    Tracking Number / Event Type / Event Description / ScanDate
--    TimeZoneOffset / timezoneID
--
--  时间窗口：与看板取数窗口一致，只看「该单最早事件 >= 2026/10/19 00:00（北京）」的单。
--            不加这条，全表会多出 9 月建单、10 月才扫描的老单（单号 2xxxxx/3xxxxx）。
--            想看全量就把 hit 两处 1792339200000 改成 0。
--
--  用到的列（已按 SHOW COLUMNS 对齐）：
--    tracking_number, project_code, vendor_code, vendor_event_code,
--    opr_timestamp(毫秒), opr_time(当地时间), opr_timezone(偏移 -4/-5/-8),
--    opr_state, opr_city, opr_zip_code(可能丢前导 0), special_opr_desc(JSON 片段)
--
--  判定口径：
--    表一 PUP→SPX  前置 PU/ARR（vendor=PUDO）+ PU/PUP，排除 PU/001 丢件、PU/002 取回
--                  证据 首个 SPX 节点 ∈ {57102, 57113, 52002}
--    表二 ARR→LMS  首个 PU/ARR 之后的第一条 LM/shipment.picked_up（不要求紧邻）
--
--  两条剔除规则（2026-12-01 加）：
--  ① PUDO ARR 的 opr_state 必须是美国 50 州 + DC + PR。
--     温哥华测试点位（2838 E Hastings St, Unit 113, Vancouver BC）会带 opr_state='BC'，
--     BC 既不在州列表、zip 也为空 → TimeZoneID 推不出来（NULL）、TimeZoneOffset 只能靠
--     opr_timezone 兜底成 +08:00，两列明显打架。实例：USPDPPS6000061413N、UDPDPPS0000003223N
--  ② 最终推不出 timezoneID 的行不出（tzid IS NULL）。这是数据质量兜底：
--     offset 和 IANA 名对不上时，宁可不给，也不给一行自相矛盾的记录
--
--  时间口径：毫秒时间戳 → UTC → 扫描地墙钟时间。
--            表里 opr_time 本身已是当地时间，但它与 opr_timestamp/opr_timezone 偶有
--            秒级偏差，为保证与已交付的 xlsx 一致，仍由时间戳换算
--  时区口径：opr_state → opr_zip_code 前 3 位 → special_opr_desc 的 IANA 名兜底。
--            JSON 可能被截断到 500 字符，故用字符串切分而非 JSON_EXTRACT；
--            且同一点位 REG 会写 America/Toronto（实际在 Brooklyn），只作兜底不作首选
-- ============================================================================

WITH ev AS (
    SELECT tracking_number                                                  AS tn,
           UPPER(TRIM(vendor_code))                                         AS vc,
           TRIM(vendor_event_code)                                          AS vn,
           CAST(REPLACE(CAST(opr_timestamp AS CHAR), ',', '') AS UNSIGNED)  AS ms,
           NULLIF(TRIM(opr_state), '')                                      AS st,
           NULLIF(CAST(opr_zip_code AS CHAR), '')                           AS zip,
           CAST(NULLIF(TRIM(opr_timezone), '') AS SIGNED)                   AS roff,
           CASE
               WHEN LOCATE('"trackingTimeZoneId":"', special_opr_desc) > 0
                   THEN SUBSTRING_INDEX(
                            SUBSTRING_INDEX(special_opr_desc, '"trackingTimeZoneId":"', -1), '"', 1)
               WHEN LOCATE('"timezone":"', special_opr_desc) > 0
                   THEN SUBSTRING_INDEX(
                            SUBSTRING_INDEX(special_opr_desc, '"timezone":"', -1), '"', 1)
           END                                                              AS jtz
    FROM t_trace_tracking_event_jv
    WHERE tracking_number IS NOT NULL
      AND tracking_number NOT IN (
            'USPDPPS2000060236N', 'USPDPPS4000059283N', 'USPDPPS3000058577N',
            'USPDPPS5000057516N', 'USPDPPS9000057505N', 'USPDPPS6000057454N',
            'UDPDPPS9000002012N', 'UDPDPPS8000002099N')
      -- AND project_code = 'eBay-W'
),
ord AS (
    SELECT tn,
           MIN(ms)                                             AS first_ms,
           MIN(IF(vc = 'PU' AND vn = 'ARR', ms, NULL))         AS arr_ms,
           MAX(IF(vc = 'PU' AND vn = 'ARR', roff, NULL))       AS arr_off,
           MAX(IF(vc = 'PU' AND vn = 'ARR', zip, NULL))        AS arr_zip,
           MAX(IF(vc = 'PU' AND vn = 'ARR', st, NULL))         AS arr_st,
           MAX(IF(vc = 'PU' AND vn = 'ARR', 1, 0))             AS has_arr,
           MAX(IF(vc = 'PU' AND vn = 'PUP', 1, 0))             AS has_pup,
           MAX(IF(vc = 'PU' AND vn IN ('001', '002'), 1, 0))   AS has_abn
    FROM ev
    GROUP BY tn
),
-- 美国 50 州 + DC + PR。PUDO ARR 的州不在其中视为非美国点位（如加拿大 BC/ON）直接剔除
us_states AS (
    SELECT 'AL' AS st UNION ALL SELECT 'AK' UNION ALL SELECT 'AZ' UNION ALL SELECT 'AR'
    UNION ALL SELECT 'CA' UNION ALL SELECT 'CO' UNION ALL SELECT 'CT' UNION ALL SELECT 'DE'
    UNION ALL SELECT 'DC' UNION ALL SELECT 'FL' UNION ALL SELECT 'GA' UNION ALL SELECT 'HI'
    UNION ALL SELECT 'ID' UNION ALL SELECT 'IL' UNION ALL SELECT 'IN' UNION ALL SELECT 'IA'
    UNION ALL SELECT 'KS' UNION ALL SELECT 'KY' UNION ALL SELECT 'LA' UNION ALL SELECT 'ME'
    UNION ALL SELECT 'MD' UNION ALL SELECT 'MA' UNION ALL SELECT 'MI' UNION ALL SELECT 'MN'
    UNION ALL SELECT 'MS' UNION ALL SELECT 'MO' UNION ALL SELECT 'MT' UNION ALL SELECT 'NE'
    UNION ALL SELECT 'NV' UNION ALL SELECT 'NH' UNION ALL SELECT 'NJ' UNION ALL SELECT 'NM'
    UNION ALL SELECT 'NY' UNION ALL SELECT 'NC' UNION ALL SELECT 'ND' UNION ALL SELECT 'OH'
    UNION ALL SELECT 'OK' UNION ALL SELECT 'OR' UNION ALL SELECT 'PA' UNION ALL SELECT 'RI'
    UNION ALL SELECT 'SC' UNION ALL SELECT 'SD' UNION ALL SELECT 'TN' UNION ALL SELECT 'TX'
    UNION ALL SELECT 'UT' UNION ALL SELECT 'VT' UNION ALL SELECT 'VA' UNION ALL SELECT 'WA'
    UNION ALL SELECT 'WV' UNION ALL SELECT 'WI' UNION ALL SELECT 'WY' UNION ALL SELECT 'PR'
),
hit AS (
    SELECT * FROM (
        SELECT e.tn, e.vn, e.ms, e.st, e.zip, e.roff, e.jtz, 'PUP→SPX' AS src,
               ROW_NUMBER() OVER (PARTITION BY e.tn ORDER BY e.ms) AS rn
        FROM ev e
        JOIN ord o ON o.tn = e.tn
        WHERE e.vc = 'SX' AND e.vn IN ('57102', '57113', '52002')
          AND o.has_arr = 1 AND o.has_pup = 1 AND o.has_abn = 0
          AND o.first_ms >= 1792339200000   -- 2026/10/19 00:00 北京时间（窗口起点）
          AND (o.arr_st IS NULL OR o.arr_st IN (SELECT st FROM us_states))   -- 剔除 BC/ON 等非美国点位
    ) x WHERE rn = 1

    UNION ALL

    SELECT * FROM (
        SELECT e.tn, e.vn, e.ms, e.st, e.zip, e.roff, e.jtz, 'PUDO→LMS' AS src,
               ROW_NUMBER() OVER (PARTITION BY e.tn ORDER BY e.ms) AS rn
        FROM ev e
        JOIN ord o ON o.tn = e.tn
        WHERE e.vc = 'LM' AND e.vn = 'shipment.picked_up'
          AND e.ms >= o.arr_ms
          AND o.first_ms >= 1792339200000   -- 同上，窗口起点
          AND (o.arr_st IS NULL OR o.arr_st IN (SELECT st FROM us_states))   -- 同上
    ) y WHERE rn = 1
),
enr AS (
    SELECT h.*,
           IF(h.src = 'PUDO→LMS', COALESCE(o.arr_off, h.roff), h.roff) AS eff_off,
           h.st                        AS eff_st,
           COALESCE(h.zip, o.arr_zip)  AS eff_zip,
           h.jtz                       AS eff_jtz
    FROM hit h
    JOIN ord o ON o.tn = h.tn
),
pre AS (
    SELECT e.*,
           CAST(
               LEFT(LPAD(LEFT(REGEXP_REPLACE(COALESCE(eff_zip, ''), '[^0-9]', ''), 5), 5, '0'), 3)
           AS UNSIGNED) AS zip3
    FROM enr e
),
z AS (
    SELECT p.*,
        COALESCE(
            CASE
                WHEN eff_st IN ('NY','NJ','CT','MA','RI','NH','ME','VT','PA','DE','MD','DC','VA','WV','NC','SC','GA','FL','OH','KY','IN','MI') THEN 'America/New_York'
                WHEN eff_st IN ('IL','WI','MN','IA','MO','KS','NE','ND','SD','TX','OK','AR','LA','MS','AL','TN') THEN 'America/Chicago'
                WHEN eff_st IN ('CO','WY','MT','NM','UT','ID') THEN 'America/Denver'
                WHEN eff_st = 'AZ' THEN 'America/Phoenix'
                WHEN eff_st IN ('CA','NV','WA','OR') THEN 'America/Los_Angeles'
                WHEN eff_st = 'AK' THEN 'America/Anchorage'
                WHEN eff_st = 'HI' THEN 'Pacific/Honolulu'
                WHEN eff_st = 'PR' THEN 'America/Puerto_Rico'
                WHEN zip3 IN (6, 7, 8, 9)      THEN 'America/Puerto_Rico'
                WHEN zip3 IN (398, 399)        THEN 'America/New_York'
                WHEN zip3 IN (798, 799, 885)   THEN 'America/Denver'
                WHEN zip3 BETWEEN 850 AND 865  THEN 'America/Phoenix'
                WHEN zip3 BETWEEN 967 AND 968  THEN 'Pacific/Honolulu'
                WHEN zip3 = 969                THEN 'Pacific/Guam'
                WHEN zip3 BETWEEN 995 AND 999  THEN 'America/Anchorage'
                WHEN zip3 BETWEEN 970 AND 994  THEN 'America/Los_Angeles'
                WHEN zip3 BETWEEN 889 AND 961  THEN 'America/Los_Angeles'
                WHEN zip3 BETWEEN 800 AND 884  THEN 'America/Denver'
                WHEN zip3 BETWEEN 590 AND 599  THEN 'America/Denver'
                WHEN zip3 BETWEEN 500 AND 588  THEN 'America/Chicago'
                WHEN zip3 BETWEEN 350 AND 397  THEN 'America/Chicago'
                WHEN zip3 BETWEEN 700 AND 797  THEN 'America/Chicago'
                WHEN zip3 BETWEEN 600 AND 693  THEN 'America/Chicago'
                WHEN zip3 BETWEEN 400 AND 499  THEN 'America/New_York'
                WHEN zip3 BETWEEN 200 AND 349  THEN 'America/New_York'
                WHEN zip3 BETWEEN 10  AND 199  THEN 'America/New_York'
                WHEN zip3 = 5                  THEN 'America/New_York'
                ELSE NULL
            END,
            NULLIF(eff_jtz, '')
        ) AS tzid
    FROM pre p
),
u AS (
    SELECT z.*,
           TIMESTAMPADD(SECOND, FLOOR(ms / 1000),
                        CAST('1970-01-01 00:00:00' AS DATETIME)) AS utc_dt
    FROM z
),
f AS (
    SELECT u.*,
           COALESCE(
               TIMESTAMPDIFF(SECOND, u.utc_dt, CONVERT_TZ(u.utc_dt, '+00:00', u.tzid)),
               COALESCE(u.eff_off, 0) * 3600
           ) AS off_sec
    FROM u
)
SELECT tn                                                       AS `Tracking Number`,
       IF(src = 'PUP→SPX', 'HUB', 'Sweeper')                    AS `Event Type`,
       IF(src = 'PUP→SPX', 'Arrived at sorting hub',
                          'Picked up by driver at origin')      AS `Event Description`,
       DATE_FORMAT(COALESCE(CONVERT_TZ(utc_dt, '+00:00', tzid),
                            TIMESTAMPADD(SECOND, off_sec, utc_dt)),
                   '%Y-%m-%d %H:%i:%s')                         AS `ScanDate`,
       CONCAT(IF(off_sec < 0, '-', '+'),
              LPAD(ABS(off_sec) DIV 3600, 2, '0'), ':',
              LPAD((ABS(off_sec) % 3600) DIV 60, 2, '0'))       AS `TimeZoneOffset`,
       tzid                                                     AS `timezoneID`
FROM f
WHERE tzid IS NOT NULL      -- 时区推不出来的行不出（offset 与 IANA 名会对不上）
ORDER BY ScanDate DESC, `Tracking Number`;
