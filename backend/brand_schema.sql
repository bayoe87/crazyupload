-- Aset Template Frame 9:16: background template & preset branding channel.
-- Disimpan permanen di DB + folder DATA/assets (tidak hilang saat app ditutup).

CREATE TABLE IF NOT EXISTS frame_templates (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  file       TEXT NOT NULL,          -- nama file PNG di DATA/assets/templates
  builtin    INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS channel_presets (
  id            TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  channel_name  TEXT NOT NULL DEFAULT '',
  source_text   TEXT NOT NULL DEFAULT '',
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
