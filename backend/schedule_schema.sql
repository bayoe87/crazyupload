-- Jadwal & Auto Upload: akun media sosial + antrean posting terjadwal.
CREATE TABLE IF NOT EXISTS upload_accounts (
  id           TEXT PRIMARY KEY,
  platform     TEXT NOT NULL CHECK (platform IN ('youtube','tiktok','instagram','facebook')),
  name         TEXT NOT NULL,
  credentials  TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(credentials)),
  daily_quota  INTEGER NOT NULL DEFAULT 20 CHECK (daily_quota BETWEEN 1 AND 500),
  enabled      INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS upload_queue (
  id            TEXT PRIMARY KEY,
  account_id    TEXT NOT NULL REFERENCES upload_accounts(id) ON DELETE CASCADE,
  clip_id       TEXT REFERENCES clips(id) ON DELETE SET NULL,
  video_path    TEXT,
  title         TEXT NOT NULL,
  description   TEXT NOT NULL DEFAULT '',
  hashtags      TEXT NOT NULL DEFAULT '',
  status        TEXT NOT NULL DEFAULT 'scheduled'
    CHECK (status IN ('scheduled','uploading','done','remote_scheduled','quota_wait','failed','cancelled')),
  scheduled_at  TEXT NOT NULL,
  attempts      INTEGER NOT NULL DEFAULT 0,
  last_error    TEXT,
  video_url     TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS upload_queue_due_idx ON upload_queue (status, scheduled_at);
CREATE INDEX IF NOT EXISTS upload_queue_account_idx ON upload_queue (account_id, status);

CREATE TABLE IF NOT EXISTS upload_logs (
  id         TEXT PRIMARY KEY,
  job_id     TEXT,
  level      TEXT NOT NULL DEFAULT 'info' CHECK (level IN ('info','warn','error')),
  message    TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS upload_logs_job_idx ON upload_logs (job_id, created_at);
