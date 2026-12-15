CONNECTION_STATUS = """
SELECT
  c.id::text AS connection_id,
  COALESCE(NULLIF(c.name, ''), c.id::text) AS connection_name,
  COALESCE(NULLIF(src.name, ''), 'unknown') AS source_name,
  COALESCE(NULLIF(dst.name, ''), 'unknown') AS destination_name,
  LOWER(COALESCE(c.status::text, 'unknown')) AS status
FROM connection c
LEFT JOIN actor src ON src.id = c.source_id
LEFT JOIN actor dst ON dst.id = c.destination_id
WHERE LOWER(COALESCE(c.status::text, 'unknown')) <> 'deprecated'
ORDER BY c.name NULLS LAST, c.id;
"""

RUNNING_JOBS = """
SELECT COUNT(*)::bigint AS running_jobs
FROM jobs
WHERE LOWER(config_type::text) = 'sync'
  AND LOWER(status::text) IN ('running', 'pending', 'incomplete');
"""

JOB_COUNTS_24H = """
SELECT
  COUNT(*) FILTER (
    WHERE LOWER(status::text) = 'failed'
      AND COALESCE(updated_at, created_at) >= NOW() - INTERVAL '1 hour'
  )::bigint AS failed_last_1h,
  COUNT(*) FILTER (
    WHERE LOWER(status::text) = 'failed'
      AND COALESCE(updated_at, created_at) >= NOW() - INTERVAL '24 hours'
  )::bigint AS failed_last_24h,
  COUNT(*) FILTER (
    WHERE LOWER(status::text) = 'succeeded'
      AND COALESCE(updated_at, created_at) >= NOW() - INTERVAL '24 hours'
  )::bigint AS succeeded_last_24h,
  COUNT(*) FILTER (
    WHERE LOWER(status::text) = 'cancelled'
      AND COALESCE(updated_at, created_at) >= NOW() - INTERVAL '24 hours'
  )::bigint AS cancelled_last_24h
FROM jobs
WHERE LOWER(config_type::text) = 'sync'
  AND COALESCE(updated_at, created_at) >= NOW() - INTERVAL '24 hours';
"""

SYNC_LAST_STATS = """
WITH latest_attempt AS (
  SELECT DISTINCT ON (j.scope)
    j.scope::text AS connection_id,
    COALESCE(NULLIF(c.name, ''), j.scope::text) AS connection_name,
    COALESCE(NULLIF(src.name, ''), 'unknown') AS source_name,
    COALESCE(NULLIF(dst.name, ''), 'unknown') AS destination_name,
    LOWER(COALESCE(j.status::text, 'unknown')) AS job_status,
    COALESCE(a.created_at, j.created_at) AS started_at,
    COALESCE(a.ended_at, a.updated_at, j.updated_at) AS finished_at,
    a.output::jsonb AS attempt_output
  FROM jobs j
  LEFT JOIN attempts a ON a.job_id = j.id
  LEFT JOIN connection c ON c.id::text = j.scope
  LEFT JOIN actor src ON src.id = c.source_id
  LEFT JOIN actor dst ON dst.id = c.destination_id
  WHERE LOWER(j.config_type::text) = 'sync'
  ORDER BY j.scope, COALESCE(a.updated_at, j.updated_at) DESC NULLS LAST, j.id DESC
)
SELECT
  connection_id,
  connection_name,
  source_name,
  destination_name,
  job_status,
  GREATEST(EXTRACT(EPOCH FROM (finished_at - started_at))::double precision, 0) AS duration_seconds,
  COALESCE((attempt_output #>> '{sync,standardSyncSummary,totalStats,recordsCommitted}')::double precision, 0) AS records_committed,
  COALESCE((attempt_output #>> '{sync,standardSyncSummary,totalStats,recordsEmitted}')::double precision, 0) AS records_emitted,
  COALESCE((attempt_output #>> '{sync,standardSyncSummary,totalStats,bytesCommitted}')::double precision, 0) AS bytes_committed,
  COALESCE((attempt_output #>> '{sync,standardSyncSummary,totalStats,bytesEmitted}')::double precision, 0) AS bytes_emitted
FROM latest_attempt;
"""

# Jobs of a connection that have not finished yet (no time window, so a job
# stuck for days stays visible). Pending and incomplete (retrying) count as
# running: the data is late either way. The start is the job's creation, so
# retries add to the run time.
RUNNING_JOB_STARTS = """
SELECT
  j.id::text AS job_id,
  j.scope::text AS connection_id,
  COALESCE(NULLIF(c.name, ''), j.scope::text) AS connection_name,
  LOWER(j.config_type::text) AS config_type,
  EXTRACT(EPOCH FROM j.created_at)::double precision AS started_timestamp,
  (position('long-running' IN LOWER(COALESCE(c.name, ''))) > 0) AS long_running
FROM jobs j
JOIN connection c ON c.id::text = j.scope
WHERE LOWER(j.status::text) IN ('running', 'pending', 'incomplete');
"""

# Usual run time per connection and job type: 95th percentile of the
# succeeded jobs of the last 30 days, only when there are at least 3.
JOB_DURATION_BASELINE = """
SELECT
  j.scope::text AS connection_id,
  COALESCE(NULLIF(c.name, ''), j.scope::text) AS connection_name,
  LOWER(j.config_type::text) AS config_type,
  COUNT(*)::bigint AS runs,
  percentile_cont(0.95) WITHIN GROUP (
    ORDER BY GREATEST(EXTRACT(EPOCH FROM (j.updated_at - j.created_at)), 0)
  )::double precision AS p95_seconds
FROM jobs j
JOIN connection c ON c.id::text = j.scope
WHERE LOWER(j.status::text) = 'succeeded'
  AND j.created_at >= NOW() - INTERVAL '30 days'
GROUP BY 1, 2, 3
HAVING COUNT(*) >= 3;
"""

DB_PING = "SELECT 1 AS ok;"

# ----------------------------------------------------------------------------
# Airbyte 2.x fact-row queries for fast2.dev.
# Schema: jobs.scope is the connection UUID; config_type='sync'.
# connection has no tombstone column (Airbyte 2.3).
# Output JSON path: sync.standardSyncSummary.totalStats.{recordsEmitted,bytesEmitted}.
# Schedule lives in schedule_type + schedule_data (not connection.schedule).
# Connector type names come from actor_definition, instance names from actor.
# ----------------------------------------------------------------------------

CORE_AIRBYTE_SYNC_STATUS_24H = """
WITH recent_attempts AS (
  SELECT a.id AS attempt_pk,
         a.job_id,
         a.attempt_number,
         LOWER(a.status::text) AS status,
         a.created_at AS attempt_created_at,
         a.updated_at AS attempt_updated_at,
         a.ended_at AS attempt_ended_at,
         a.output,
         a.failure_summary
    FROM attempts a
   WHERE a.created_at >= NOW() - INTERVAL '24 hours'
),
recent_jobs AS (
  SELECT j.id AS job_id,
         j.config_type,
         j.scope,
         j.created_at AS job_created_at,
         j.updated_at AS job_updated_at
    FROM jobs j
   WHERE LOWER(j.config_type::text) = 'sync'
     AND j.created_at >= NOW() - INTERVAL '24 hours'
)
SELECT
  ra.attempt_pk::text AS sync_unique_key,
  COALESCE(rj.scope::text, '') AS connection_id,
  COALESCE(NULLIF(c.name, ''), rj.scope::text, '') AS connection_name,
  COALESCE(NULLIF(srcd.name, ''), NULLIF(src.name, ''), 'unknown') AS source_connector_name,
  COALESCE(NULLIF(dstd.name, ''), NULLIF(dst.name, ''), 'unknown') AS destination_connector_name,
  (COALESCE(NULLIF(srcd.name, ''), NULLIF(src.name, ''), 'unknown') || '->' ||
   COALESCE(NULLIF(dstd.name, ''), NULLIF(dst.name, ''), 'unknown')) AS source2destination_name,
  COALESCE(NULLIF(c.schedule_type::text, ''), 'manual') AS schedule_time_unit,
  COALESCE(
    NULLIF(c.schedule_data #>> '{basicSchedule,units}', ''),
    NULLIF(c.schedule_data #>> '{cron,cronExpression}', ''),
    '0'
  ) AS schedule_units,
  COALESCE(rj.config_type::text, 'unknown') AS config_type,
  rj.job_id::text AS job_id,
  rj.job_created_at AS jobs_created_at,
  ra.attempt_created_at AS event_at,
  (ra.attempt_number + 1) AS attempt_id,
  ra.status AS attempt_status,
  (ra.attempt_ended_at IS NOT NULL) AS attempt_ended,
  GREATEST(EXTRACT(EPOCH FROM (ra.attempt_ended_at - ra.attempt_created_at))::double precision, 0) AS attempt_duration,
  COALESCE((ra.output #>> '{sync,standardSyncSummary,totalStats,recordsEmitted}')::bigint, 0) AS volume_rows,
  COALESCE((ra.output #>> '{sync,standardSyncSummary,totalStats,bytesEmitted}')::double precision, 0) AS volume_bytes,
  (ra.status = 'succeeded') AS attempt_succeeded,
  (ra.status = 'succeeded' AND ra.attempt_number = 0) AS attempt_succeeded_first,
  (ra.status = 'failed') AS attempt_failed,
  (ra.status = 'running') AS attempt_running,
  (ra.status = 'cancelled') AS attempt_cancelled,
  COALESCE(NULLIF(ra.failure_summary #>> '{failures,0,failureType}', ''), 'none') AS failure_type,
  COALESCE(NULLIF(ra.failure_summary #>> '{failures,0,failureOrigin}', ''), 'none') AS failure_origin
FROM recent_attempts ra
JOIN recent_jobs rj ON rj.job_id = ra.job_id
LEFT JOIN connection c ON c.id::text = rj.scope
LEFT JOIN actor src ON src.id = c.source_id
LEFT JOIN actor dst ON dst.id = c.destination_id
LEFT JOIN actor_definition srcd ON srcd.id = src.actor_definition_id
LEFT JOIN actor_definition dstd ON dstd.id = dst.actor_definition_id
ORDER BY ra.attempt_created_at DESC;
"""

_ATTEMPT_FACTS = """
  SELECT
    a.created_at,
    CASE WHEN LOWER(a.status::text) IN ('succeeded', 'failed', 'cancelled')
         THEN COALESCE(a.ended_at, a.updated_at) END AS finished_at,
    LOWER(a.status::text) AS status,
    j.scope::text AS connection_id,
    COALESCE(NULLIF(c.name, ''), j.scope::text, '') AS connection_name,
    COALESCE(NULLIF(srcd.name, ''), NULLIF(src.name, ''), 'unknown') AS source_connector_name,
    COALESCE(NULLIF(dstd.name, ''), NULLIF(dst.name, ''), 'unknown') AS destination_connector_name,
    COALESCE((a.output #>> '{sync,standardSyncSummary,totalStats,recordsEmitted}')::bigint, 0) AS records_emitted,
    COALESCE((a.output #>> '{sync,standardSyncSummary,totalStats,recordsCommitted}')::bigint, 0) AS records_committed,
    COALESCE((a.output #>> '{sync,standardSyncSummary,totalStats,bytesEmitted}')::bigint, 0) AS bytes_emitted
  FROM attempts a
  JOIN jobs j ON j.id = a.job_id
  LEFT JOIN connection c ON c.id::text = j.scope
  LEFT JOIN actor src ON src.id = c.source_id
  LEFT JOIN actor dst ON dst.id = c.destination_id
  LEFT JOIN actor_definition srcd ON srcd.id = src.actor_definition_id
  LEFT JOIN actor_definition dstd ON dstd.id = dst.actor_definition_id
  WHERE LOWER(j.config_type::text) = 'sync'
"""

DAILY_ATTEMPT_COUNTS_60D = """
WITH facts AS (""" + _ATTEMPT_FACTS + """
    AND a.created_at >= NOW() - INTERVAL '60 days'
)
SELECT
  connection_id,
  connection_name,
  source_connector_name,
  destination_connector_name,
  to_char(date_trunc('day', created_at AT TIME ZONE %(tz)s), 'YYYY-MM-DD') AS day,
  COUNT(*)::bigint AS total_attempts,
  COUNT(*) FILTER (WHERE status = 'succeeded')::bigint AS succeeded,
  COUNT(*) FILTER (WHERE status = 'failed')::bigint AS failed,
  COUNT(*) FILTER (WHERE status = 'cancelled')::bigint AS cancelled,
  COUNT(*) FILTER (WHERE status = 'running')::bigint AS running,
  COALESCE(SUM(records_emitted), 0)::bigint AS volume_rows,
  COALESCE(SUM(records_committed), 0)::bigint AS records_committed,
  COALESCE(SUM(bytes_emitted), 0)::bigint AS volume_bytes,
  COALESCE(AVG(GREATEST(EXTRACT(EPOCH FROM (finished_at - created_at)), 0)) FILTER (WHERE finished_at IS NOT NULL), 0)
    ::double precision AS duration_avg_seconds,
  COALESCE(SUM(GREATEST(EXTRACT(EPOCH FROM (finished_at - created_at)), 0)) FILTER (WHERE finished_at IS NOT NULL), 0)
    ::double precision AS duration_total_seconds,
  COALESCE(MAX(GREATEST(EXTRACT(EPOCH FROM (finished_at - created_at)), 0)) FILTER (WHERE finished_at IS NOT NULL), 0)
    ::double precision AS duration_max_seconds
FROM facts
GROUP BY 1, 2, 3, 4, 5
ORDER BY day DESC;
"""

PERIOD_COMPARISON = """
WITH windows AS (
  SELECT p.period,
         (date_trunc('day', (NOW() - p.lag) AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s) AS window_start,
         NOW() - p.lag AS window_end
    FROM (VALUES ('today', INTERVAL '0 days'), ('yesterday', INTERVAL '1 day'),
                 ('week_ago', INTERVAL '7 days'), ('two_weeks_ago', INTERVAL '14 days')) AS p(period, lag)
),
facts AS (""" + _ATTEMPT_FACTS + """
    AND a.created_at >= date_trunc('day', NOW() - INTERVAL '15 days')
)
SELECT
  w.period,
  f.connection_id,
  f.connection_name,
  f.source_connector_name,
  f.destination_connector_name,
  COUNT(*)::bigint AS attempts,
  COUNT(*) FILTER (WHERE f.status = 'succeeded' AND f.finished_at <= w.window_end)::bigint AS succeeded,
  COUNT(*) FILTER (WHERE f.status = 'failed' AND f.finished_at <= w.window_end)::bigint AS failed,
  COALESCE(SUM(f.records_emitted) FILTER (WHERE f.finished_at <= w.window_end), 0)::bigint AS volume_rows,
  COALESCE(SUM(f.records_committed) FILTER (WHERE f.finished_at <= w.window_end), 0)::bigint AS records_committed,
  COALESCE(SUM(f.bytes_emitted) FILTER (WHERE f.finished_at <= w.window_end), 0)::bigint AS volume_bytes,
  COALESCE(SUM(GREATEST(EXTRACT(EPOCH FROM (f.finished_at - f.created_at)), 0))
    FILTER (WHERE f.finished_at <= w.window_end), 0)::double precision AS duration_seconds
FROM windows w
JOIN facts f ON f.created_at >= w.window_start AND f.created_at < w.window_end
GROUP BY 1, 2, 3, 4, 5;
"""

TABLE_DAILY = """
SELECT
  ss.connection_id::text AS connection_id,
  COALESCE(NULLIF(c.name, ''), ss.connection_id::text) AS connection_name,
  COALESCE(NULLIF(ss.stream_namespace, ''), 'default') AS stream_namespace,
  ss.stream_name AS stream,
  to_char(date_trunc('day', a.created_at AT TIME ZONE %(tz)s), 'YYYY-MM-DD') AS day,
  COALESCE(SUM(ss.records_committed), 0)::bigint AS records_committed,
  COALESCE(SUM(ss.bytes_committed), 0)::bigint AS bytes_committed
FROM stream_stats ss
JOIN attempts a ON a.id = ss.attempt_id
LEFT JOIN connection c ON c.id = ss.connection_id
WHERE a.created_at >= NOW() - make_interval(days => %(days)s)
  AND ss.connection_id IS NOT NULL
GROUP BY 1, 2, 3, 4, 5;
"""

TABLE_LAST_SUCCESS = """
SELECT DISTINCT ON (ss.connection_id, ss.stream_namespace, ss.stream_name)
  ss.connection_id::text AS connection_id,
  COALESCE(NULLIF(c.name, ''), ss.connection_id::text) AS connection_name,
  COALESCE(NULLIF(ss.stream_namespace, ''), 'default') AS stream_namespace,
  ss.stream_name AS stream,
  EXTRACT(EPOCH FROM COALESCE(a.ended_at, a.updated_at))::double precision AS last_success_timestamp,
  COALESCE(ss.records_committed, 0)::bigint AS records_committed
FROM stream_stats ss
JOIN attempts a ON a.id = ss.attempt_id
JOIN connection c ON c.id = ss.connection_id
WHERE LOWER(a.status::text) = 'succeeded'
  AND LOWER(COALESCE(c.status::text, 'unknown')) <> 'deprecated'
  AND a.created_at >= NOW() - INTERVAL '90 days'
ORDER BY ss.connection_id, ss.stream_namespace, ss.stream_name, COALESCE(a.ended_at, a.updated_at) DESC;
"""

CONNECTION_LAST_SUCCESS = """
SELECT
  j.scope::text AS connection_id,
  COALESCE(NULLIF(c.name, ''), j.scope::text) AS connection_name,
  EXTRACT(EPOCH FROM MAX(COALESCE(a.ended_at, a.updated_at)))::double precision AS last_success_timestamp
FROM attempts a
JOIN jobs j ON j.id = a.job_id
JOIN connection c ON c.id::text = j.scope
WHERE LOWER(j.config_type::text) = 'sync'
  AND LOWER(a.status::text) = 'succeeded'
  AND LOWER(COALESCE(c.status::text, 'unknown')) <> 'deprecated'
GROUP BY 1, 2;
"""

WORKSPACE_INFO = """
SELECT id::text AS workspace_id, name, slug
  FROM workspace
 WHERE COALESCE(tombstone, false) = false
 ORDER BY name NULLS LAST;
"""
