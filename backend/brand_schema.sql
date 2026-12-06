-- Aset Template Frame 9:16: background template & preset branding channel.
-- Disimpan permanen di DB + folder DATA/assets (tidak hilang saat app ditutup).

CREATE TABLE IF NOT EXISTS frame_templates (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  file       TEXT NOT NULL,          -- nama file di DATA/assets/templates (PNG hasil konversi)
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS channel_presets (
  id            TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  channel_name  TEXT NOT NULL DEFAULT '',
  source_text   TEXT NOT NULL DEFAULT '',
  logo_file     TEXT,                -- nama file PNG di DATA/assets/logos (NULL = tanpa logo)
  logo_w        INTEGER,
  logo_h        INTEGER,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
