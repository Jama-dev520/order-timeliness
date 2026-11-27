-- ============================================================================
--  PUDO 扫描事件导出（MySQL 8.0+）
--  源表：t_trace_tracking_event_jv
--  目标：复现 data/PUDO扫描事件.xlsx —— 298 行 / 297 单
--        Tracking Number / Event Type / Event Description /
--        ScanDate / TimeZoneOffset / timezoneID
--
--  业务口径（与 export_pudo_summary.py 一致，2026-11-27 定稿）：
--    表一 PUP→SPX  前置  PU/ARR（货在 PUDO 落过）+ PU/PUP（已备货等车）
--                  排除  PU/001 丢件、PU/002 寄件人取回
--                  证据  首个有效 SPX 节点 ∈ {57102, 57113, 52002}
--    表二 ARR→LMS  首个 PU/ARR 之后出现的第一条 LM/shipment.picked_up
--                  （不要求紧邻，中间常夹 DRT/DEL/ready_for_pickup）
--
--  时间口径：毫秒时间戳 → UTC → 扫描地当地时区墙上时间
--    原始 oprTimeWithZone 的 +04:00 是接口渲染时区，不是当地时间，绝不能用
--
--  用法：整段复制到客户端执行；或 mysql -u.. -p < pudo_scan_events.sql
-- ============================================================================


-- ---------------------------------------------------------------------------
-- 【0】先确认列名。本脚本假设接口字段 → 列名是一一对应的 snake_case。
--      若与实际不符，只改下面「字段映射」那 8 行即可，其余不用动。
-- ---------------------------------------------------------------------------
-- SHOW COLUMNS FROM t_trace_tracking_event_jv;
--
-- 假设的映射：
--   oprTimestamp        → opr_timestamp      (毫秒；bigint 或 varchar 都行，脚本会 CAST)
--   vendorCode          → vendor_code        (PU / SX / LM)
--   vendorEventCode     → vendor_event_code  (ARR / PUP / 57102 / shipment.picked_up)
--   oprState            → opr_state          (多为空，靠 zip 兜底)
--   zipCode             → zip_code
--   oprTimeZone         → opr_time_zone      ('-5' / '-8')
--   trackingNumber      → tracking_number
--   projectCode         → project_code       (可选过滤 'eBay-W')
--
-- ⚠ 关键前提：必须有 vendor_code / vendor_event_code。
--   表名带 _jv，如果它只存 jvEventCode（DOUS002 这类），
--   那 PUP / 57102 / shipment.picked_up 这三个锚点都不在库里，本脚本跑不出来。


WITH
-- ---------------------------------------------------------------------------
-- 【1】事件归一 + 过滤
-- ---------------------------------------------------------------------------
ev AS (
    SELECT
        tracking_number,
        UPPER(TRIM(vendor_code))                        AS vc,
        TRIM(vendor_event_code)                         AS vn,
        CAST(opr_timestamp AS UNSIGNED)                 AS ms,
        NULLIF(TRIM(opr_state), '')                     AS st,
        NULLIF(TRIM(zip_code), '')                      AS zip,
        CAST(NULLIF(TRIM(opr_time_zone), '') AS SIGNED) AS raw_off
    FROM t_trace_tracking_event_jv
    WHERE tracking_number IS NOT NULL
      -- 测试单：本轮命中本表的 8 单（收件人含 test / scraper 判定）。
      -- 换快照后要重跑 export_scan_events.py 取最新清单，或改成 join 订单表按收件人名判定。
      AND tracking_number NOT IN (
            'USPDPPS2000060236N', 'USPDPPS4000059283N', 'USPDPPS3000058577N',
            'USPDPPS5000057516N', 'USPDPPS9000057505N', 'USPDPPS6000057454N',
            'UDPDPPS9000002012N', 'UDPDPPS8000002099N')
      -- AND project_code = 'eBay-W'          -- 只看 eBay-W 项目时打开
      -- AND tracking_number = 'USPDPPS4000057524N'   -- 单测时打开
),

-- ---------------------------------------------------------------------------
-- 【2】按单聚合：判定所需的三个前置条件 + ARR 的兜底时区信息
--     （LMS 事件的 opr_time_zone 恒为 -5，是系统默认值，要用同单 ARR 的偏移纠正）
-- ---------------------------------------------------------------------------
ord AS (
    SELECT
        tracking_number,
        MIN(IF(vc = 'PU' AND vn = 'ARR', ms, NULL))       AS arr_ms,
        MAX(IF(vc = 'PU' AND vn = 'ARR', raw_off, NULL))  AS arr_off,
        MAX(IF(vc = 'PU' AND vn = 'ARR', st, NULL))       AS arr_st,
        MAX(IF(vc = 'PU' AND vn = 'ARR', zip, NULL))      AS arr_zip,
        MAX(IF(vc = 'PU' AND vn = 'ARR', 1, 0))           AS has_arr,
        MAX(IF(vc = 'PU' AND vn = 'PUP', 1, 0))           AS has_pup,
        MAX(IF(vc = 'PU' AND vn IN ('001', '002'), 1, 0)) AS has_abn
    FROM ev
    GROUP BY tracking_number
),

-- 表一候选：SPX 三个证据节点，取每单最早的一条
spx AS (
    SELECT * FROM (
        SELECT
            e.tracking_number, e.vc, e.vn, e.ms, e.st, e.zip, e.raw_off,
            ROW_NUMBER() OVER (PARTITION BY e.tracking_number ORDER BY e.ms) AS rn
        FROM ev e
        WHERE e.vc = 'SX' AND e.vn IN ('57102', '57113', '52002')
    ) t
    WHERE rn = 1
),

-- 表二候选：首个 ARR 之后的第一条 LMS 揽收（>= 而非 > ，容忍同毫秒）
lms AS (
    SELECT * FROM (
        SELECT
            e.tracking_number, e.vc, e.vn, e.ms, e.st, e.zip, e.raw_off,
            ROW_NUMBER() OVER (PARTITION BY e.tracking_number ORDER BY e.ms) AS rn
        FROM ev e
        JOIN ord o ON o.tracking_number = e.tracking_number
        WHERE e.vc = 'LM' AND e.vn = 'shipment.picked_up'
          AND e.ms >= o.arr_ms
    ) t
    WHERE rn = 1
),

-- ---------------------------------------------------------------------------
-- 【3】两条业务线合并（一单可同时命中两表，各出一行）
-- ---------------------------------------------------------------------------
hit AS (
    SELECT s.tracking_number, s.vn, s.ms, s.st, s.zip, s.raw_off, 'PUP→SPX' AS src
    FROM spx s
    JOIN ord o ON o.tracking_number = s.tracking_number
    WHERE o.has_arr = 1 AND o.has_pup = 1 AND o.has_abn = 0

    UNION ALL

    SELECT l.tracking_number, l.vn, l.ms, l.st, l.zip, l.raw_off, 'PUDO→LMS'
    FROM lms l
),

-- ---------------------------------------------------------------------------
-- 【4】补时区：事件自带 → 同单 ARR 兜底；州优先，其次 zip 前 3 位
-- ---------------------------------------------------------------------------
enr AS (
    SELECT
        h.*,
        CASE WHEN h.src = 'PUDO→LMS' THEN COALESCE(o.arr_off, h.raw_off)
             ELSE h.raw_off END          AS eff_off,
        COALESCE(h.st,  o.arr_st)        AS eff_st,
        COALESCE(h.zip, o.arr_zip)       AS eff_zip
    FROM hit h
    JOIN ord o ON o.tracking_number = h.tracking_number
),
pre AS (
    SELECT
        e.*,
        CAST(LEFT(LPAD(LEFT(REGEXP_REPLACE(COALESCE(e.eff_zip, ''), '[^0-9]', ''), 5), 5), '0', 5), 3)
            AS UNSIGNED AS p
    FROM enr e
),
tz AS (
    SELECT
        p.*,
        CASE
            -- 州已知（本批 295/298 行为空，主要靠下面的 zip 前缀）
            WHEN eff_st IN ('NY','NJ','CT','MA','RI','NH','ME','VT','PA','DE',
                            'MD','DC','VA','WV','NC','SC','GA','FL','OH','KY','IN','MI')
                 THEN 'America/New_York'
            WHEN eff_st IN ('IL','WI','MN','IA','MO','KS','NE','ND','SD',
                            'TX','OK','AR','LA','MS','AL','TN')
                 THEN 'America/Chicago'
            WHEN eff_st IN ('CO','WY','MT','NM','UT','ID') THEN 'America/Denver'
            WHEN eff_st = 'AZ' THEN 'America/Phoenix'
            WHEN eff_st IN ('CA','NV','WA','OR') THEN 'America/Los_Angeles'
            WHEN eff_st = 'AK' THEN 'America/Anchorage'
            WHEN eff_st = 'HI' THEN 'Pacific/Honolulu'
            WHEN eff_st = 'PR' THEN 'America/Puerto_Rico'
            -- zip 前 3 位（USPS 分配区间，已按同为一时区的相邻区间合并；
            --  跨区州按主体归：FL/IN/MI/KS/NE/ND/SD/TN/TX 的边界县会差 1 小时）
            WHEN p IN (6, 7, 8, 9)              THEN 'America/Puerto_Rico'
            WHEN p IN (398, 399)                THEN 'America/New_York'      -- GA
            WHEN p IN (798, 799, 885)           THEN 'America/Denver'        -- TX El Paso
            WHEN p BETWEEN 850 AND 865          THEN 'America/Phoenix'       -- AZ，无夏令时
            WHEN p BETWEEN 967 AND 968          THEN 'Pacific/Honolulu'
            WHEN p = 969                        THEN 'Pacific/Guam'
            WHEN p BETWEEN 995 AND 999          THEN 'America/Anchorage'
            WHEN p BETWEEN 970 AND 994          THEN 'America/Los_Angeles'   -- OR / WA
            WHEN p BETWEEN 889 AND 961          THEN 'America/Los_Angeles'   -- NV / CA
            WHEN p BETWEEN 800 AND 884          THEN 'America/Denver'        -- CO/WY/MT/NM/UT/ID
            WHEN p BETWEEN 590 AND 599          THEN 'America/Denver'        -- MT
            WHEN p BETWEEN 500 AND 588          THEN 'America/Chicago'       -- IA/WI/MN/SD/ND
            WHEN p BETWEEN 350 AND 397          THEN 'America/Chicago'       -- AL/TN/MS
            WHEN p BETWEEN 700 AND 797          THEN 'America/Chicago'       -- LA/AR/OK/TX
            WHEN p BETWEEN 600 AND 693          THEN 'America/Chicago'       -- IL/MO/KS/NE
            WHEN p BETWEEN 400 AND 499          THEN 'America/New_York'      -- KY/OH/IN/MI
            WHEN p BETWEEN 200 AND 349          THEN 'America/New_York'      -- DC~FL
            WHEN p BETWEEN 10  AND 199          THEN 'America/New_York'      -- MA~PA/DE
            WHEN p = 5                          THEN 'America/New_York'      -- NY 005xx
            ELSE NULL
        END AS tzid
    FROM pre p
),
-- ---------------------------------------------------------------------------
-- 【5】时间换算：ms → UTC → 当地
--     CONVERT_TZ 依赖 mysql 时区表（mysql_tzinfo_to_sql 导入）。
--     没导入时它返回 NULL，COALESCE 会自动退回「事件自带偏移」，不会报错。
-- ---------------------------------------------------------------------------
fin AS (
    SELECT
        t.tracking_number,
        t.src,
        t.vn,
        t.tzid,
        TIMESTAMPADD(SECOND, FLOOR(t.ms / 1000),
                     CAST('1970-01-01 00:00:00' AS DATETIME))          AS utc_dt,
        COALESCE(
            TIMESTAMPDIFF(SECOND,
                TIMESTAMPADD(SECOND, FLOOR(t.ms / 1000),
                             CAST('1970-01-01 00:00:00' AS DATETIME)),
                CONVERT_TZ(TIMESTAMPADD(SECOND, FLOOR(t.ms / 1000),
                                        CAST('1970-01-01 00:00:00' AS DATETIME)),
                           '+00:00', t.tzid)),
            COALESCE(t.eff_off, 0) * 3600
        ) AS off_sec
    FROM tz t
)

-- ---------------------------------------------------------------------------
-- 【6】出表：6 列
-- ---------------------------------------------------------------------------
SELECT
    tracking_number                                                AS `Tracking Number`,
    IF(src = 'PUP→SPX', 'HUB', 'Sweeper')                          AS `Event Type`,
    IF(src = 'PUP→SPX', 'Arrived at sorting hub',
                       'Picked up by driver at origin')            AS `Event Description`,
    DATE_FORMAT(
        COALESCE(CONVERT_TZ(utc_dt, '+00:00', tzid),
                 TIMESTAMPADD(SECOND, off_sec, utc_dt)),
        '%Y-%m-%d %H:%i:%s')                                       AS `ScanDate`,
    CONCAT(IF(off_sec < 0, '-', '+'),
           LPAD(ABS(off_sec) DIV 3600, 2, '0'), ':',
           LPAD((ABS(off_sec) % 3600) DIV 60, 2, '0'))             AS `TimeZoneOffset`,
    tzid                                                           AS `timezoneID`
FROM fin
ORDER BY ScanDate DESC, `Tracking Number`;


-- ============================================================================
-- 跑完自查（把上面整段包成 CTE 或临时表后跑，或者单独执行下面的对照）
-- ============================================================================
-- 期望：298 行 / 297 单；HUB 293（52002 209、57102 83、57113 1）、Sweeper 5
--
-- SELECT `Event Type`, COUNT(*) c, COUNT(DISTINCT `Tracking Number`) n
-- FROM (<上面的查询>) x GROUP BY `Event Type`;
--
-- 单点校验：USPDPPS6000058093N（SX/52002，Linden NJ 07036）
--   期望  ScanDate = 2026-11-24 14:22:22 / -05:00 / America/New_York
--   反算北京 = 2026-11-25 03:22:22（与看板 spxPickupTime 一致）
-- ============================================================================
