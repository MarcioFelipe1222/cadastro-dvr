PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS app_users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('admin','operador')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dvrs (
    id TEXT PRIMARY KEY,
    nome TEXT NOT NULL,
    host TEXT,
    porta INTEGER,
    modelo TEXT,
    serial TEXT,
    sincronizado_em TEXT
);

CREATE TABLE IF NOT EXISTS cameras (
    id TEXT PRIMARY KEY,
    dvr_id TEXT NOT NULL REFERENCES dvrs(id) ON DELETE CASCADE,
    num INTEGER NOT NULL,
    nome TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usuarios (
    id TEXT PRIMARY KEY,
    nome TEXT NOT NULL,
    usuario TEXT NOT NULL,
    dvr_id TEXT NOT NULL REFERENCES dvrs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS permissoes (
    usuario_id TEXT NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    camera_id TEXT NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    visualizacao INTEGER NOT NULL DEFAULT 0,
    reproducao INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (usuario_id, camera_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_usuario_dvr
ON usuarios(dvr_id, lower(usuario));
COMMIT;
