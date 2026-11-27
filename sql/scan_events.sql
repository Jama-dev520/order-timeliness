WITH ev AS (
    SELECT tracking_number                                 AS tn,
           UPPER(TRIM(vendor_code))                        AS vc,
           TRIM(vendor_event_code)                         AS vn,
           CAST(opr_timestamp AS UNSIGNED)                 AS ms,
           NULLIF(TRIM(opr_state), '')                      AS st,
           NULLIF(TRIM(zip_code), '')                       AS zip,
           CAST(NULLIF(TRIM(opr_time_zone), '') AS SIGNED)  AS roff
    FROM t_trace_tracking_event_jv
    WHERE tracking_number IS NOT NULL
      AND tracking_number NOT IN (
            'USPDPPS2000060236N', 'USPDPPS4000059283N', 'USPDPPS3000058577N',
            'USPDPPS5000057516N', 'USPDPPS9000057505N', 'USPDPPS6000057454N',
            'UDPDPPS9000002012N', 'UDPDPPS8000002099N')
),
ord AS (
    SELECT tn,
           MIN(IF(vc = 'PU' AND vn = 'ARR', ms, NULL))         AS arr_ms,
           MAX(IF(vc = 'PU' AND vn = 'ARR', roff, NULL))       AS arr_off,
           MAX(IF(vc = 'PU' AND vn = 'ARR', st, NULL))         AS arr_st,
           MAX(IF(vc = 'PU' AND vn = 'ARR', zip, NULL))        AS arr_zip,
           MAX(IF(vc = 'PU' AND vn = 'ARR', 1, 0))             AS has_arr,
           MAX(IF(vc = 'PU' AND vn = 'PUP', 1, 0))             AS has_pup,
           MAX(IF(vc = 'PU' AND vn IN ('001', '002'), 1, 0))   AS has_abn
    FROM ev
    GROUP BY tn
),
hit AS (
    SELECT * FROM (
        SELECT e.tn, e.vn, e.ms, e.st, e.zip, e.roff, 'PUP→SPX' AS src,
               ROW_NUMBER() OVER (PARTITION BY e.tn ORDER BY e.ms) AS rn
        FROM ev e
        JOIN ord o ON o.tn = e.tn
        WHERE e.vc = 'SX' AND e.vn IN ('57102', '57113', '52002')
          AND o.has_arr = 1 AND o.has_pup = 1 AND o.has_abn = 0
    ) x WHERE rn = 1

    UNION ALL

    SELECT * FROM (
        SELECT e.tn, e.vn, e.ms, e.st, e.zip, e.roff, 'PUDO→LMS' AS src,
               ROW_NUMBER() OVER (PARTITION BY e.tn ORDER BY e.ms) AS rn
        FROM ev e
        JOIN ord o ON o.tn = e.tn
        WHERE e.vc = 'LM' AND e.vn = 'shipment.picked_up'
          AND e.ms >= o.arr_ms
    ) y WHERE rn = 1
),
enr AS (
    SELECT h.*,
           IF(h.src = 'PUDO→LMS', COALESCE(o.arr_off, h.roff), h.roff) AS eff_off,
           COALESCE(h.st,  o.arr_st)   AS eff_st,
           COALESCE(h.zip, o.arr_zip)  AS eff_zip
    FROM hit h
    JOIN ord o ON o.tn = h.tn
),
pre AS (
    SELECT e.*,
           CAST(LEFT(LPAD(LEFT(REGEXP_REPLACE(COALESCE(eff_zip, ''), '[^0-9]', ''), 5), 5), '0', 5), 3)
               AS UNSIGNED AS zip3
    FROM enr e
),
z AS (
    SELECT p.*,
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
        END AS tzid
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
ORDER BY ScanDate DESC, `Tracking Number`;
