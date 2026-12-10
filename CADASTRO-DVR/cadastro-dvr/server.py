#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cadastro de acessos do DVR - servidor local com banco SQLite.
Usa apenas a biblioteca padrão do Python (nada para instalar) e não precisa de internet.

Uso:
    python server.py --senha M@rini732*                       (porta 8080, sem senha)
    python server.py --porta 9000
    python server.py --senha M@rini732*    (pede senha ao abrir no navegador)
"""
import argparse
import base64
import hmac
import json
import os
import re
import socket
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DVR_DB", os.path.join(BASE, "cadastro-dvr.db"))
INDEX = os.path.join(BASE, "index.html")

SCHEMA = """
CREATE TABLE IF NOT EXISTS dvrs (
    id   TEXT PRIMARY KEY,
    nome TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cameras (
    id     TEXT PRIMARY KEY,
    dvr_id TEXT NOT NULL REFERENCES dvrs(id) ON DELETE CASCADE,
    num    INTEGER NOT NULL,
    nome   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usuarios (
    id      TEXT PRIMARY KEY,
    nome    TEXT NOT NULL,
    usuario TEXT NOT NULL,
    dvr_id  TEXT NOT NULL REFERENCES dvrs(id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_usuario_dvr ON usuarios(dvr_id, lower(usuario));
CREATE TABLE IF NOT EXISTS permissoes (
    usuario_id   TEXT NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    camera_id    TEXT NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    visualizacao INTEGER NOT NULL DEFAULT 0,
    reproducao   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (usuario_id, camera_id)
);
"""


class ApiError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def conn():
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.execute("PRAGMA foreign_keys = ON")
    c.row_factory = sqlite3.Row
    return c


def init_db():
    c = conn()
    c.execute("PRAGMA journal_mode = WAL")
    c.executescript(SCHEMA)
    c.commit()
    c.close()


#  leitura 
def get_all(c):
    cams = {}
    for r in c.execute("SELECT id, dvr_id, num, nome FROM cameras ORDER BY dvr_id, num"):
        cams.setdefault(r["dvr_id"], []).append({"id": r["id"], "num": r["num"], "nome": r["nome"]})
    dvrs = [
        {"id": r["id"], "nome": r["nome"], "cameras": cams.get(r["id"], [])}
        for r in c.execute("SELECT id, nome FROM dvrs ORDER BY nome COLLATE NOCASE")
    ]
    perms = {}
    for r in c.execute("SELECT usuario_id, camera_id, visualizacao, reproducao FROM permissoes"):
        perms.setdefault(r["usuario_id"], {})[r["camera_id"]] = {
            "ver": bool(r["visualizacao"]),
            "rep": bool(r["reproducao"]),
        }
    users = [
        {
            "id": r["id"], "nome": r["nome"], "usuario": r["usuario"],
            "dvrId": r["dvr_id"], "permissoes": perms.get(r["id"], {}),
        }
        for r in c.execute("SELECT id, nome, usuario, dvr_id FROM usuarios ORDER BY nome COLLATE NOCASE")
    ]
    return {"dvrs": dvrs, "users": users}


# escrita (sem commit próprio: quem chama controla a transação) 
def _text(v):
    return str(v if v is not None else "").strip()


def _upsert_dvr(c, dvr_id, body):
    nome = _text(body.get("nome"))
    cams = body.get("cameras")
    if not nome or not isinstance(cams, list) or not cams:
        raise ApiError(400, "Dados do DVR inválidos.")
    c.execute(
        "INSERT INTO dvrs(id, nome) VALUES(?, ?) "
        "ON CONFLICT(id) DO UPDATE SET nome = excluded.nome",
        (dvr_id, nome),
    )
    keep = []
    for cam in cams:
        cid, num = _text(cam.get("id")), int(cam.get("num"))
        if not cid:
            raise ApiError(400, "Câmera sem identificador.")
        keep.append(cid)
        c.execute(
            "INSERT INTO cameras(id, dvr_id, num, nome) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET num = excluded.num, nome = excluded.nome",
            (cid, dvr_id, num, _text(cam.get("nome")) or "Câmera %d" % num),
        )
    marks = ",".join("?" * len(keep))
    c.execute("DELETE FROM cameras WHERE dvr_id = ? AND id NOT IN (%s)" % marks, [dvr_id] + keep)


def _upsert_user(c, user_id, body):
    nome, usuario, dvr_id = _text(body.get("nome")), _text(body.get("usuario")), _text(body.get("dvrId"))
    if not (nome and usuario and dvr_id):
        raise ApiError(400, "Informe nome, usuário e DVR.")
    if not c.execute("SELECT 1 FROM dvrs WHERE id = ?", (dvr_id,)).fetchone():
        raise ApiError(400, "DVR não encontrado.")
    c.execute(
        "INSERT INTO usuarios(id, nome, usuario, dvr_id) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET nome = excluded.nome, usuario = excluded.usuario, "
        "dvr_id = excluded.dvr_id",
        (user_id, nome, usuario, dvr_id),
    )
    c.execute("DELETE FROM permissoes WHERE usuario_id = ?", (user_id,))
    valid = {r["id"] for r in c.execute("SELECT id FROM cameras WHERE dvr_id = ?", (dvr_id,))}
    for cid, p in (body.get("permissoes") or {}).items():
        if cid in valid and (p.get("ver") or p.get("rep")):
            c.execute(
                "INSERT INTO permissoes(usuario_id, camera_id, visualizacao, reproducao) VALUES(?, ?, ?, ?)",
                (user_id, cid, 1 if p.get("ver") else 0, 1 if p.get("rep") else 0),
            )


def put_dvr(dvr_id, body):
    c = conn()
    try:
        with c:
            _upsert_dvr(c, dvr_id, body)
    finally:
        c.close()


def put_user(user_id, body):
    c = conn()
    try:
        with c:
            _upsert_user(c, user_id, body)
    except sqlite3.IntegrityError:
        raise ApiError(409, "Já existe esse usuário neste DVR.")
    finally:
        c.close()


def delete_row(table, row_id):
    c = conn()
    try:
        with c:
            c.execute("DELETE FROM %s WHERE id = ?" % table, (row_id,))
    finally:
        c.close()


def clear_all():
    c = conn()
    try:
        with c:
            for t in ("permissoes", "usuarios", "cameras", "dvrs"):
                c.execute("DELETE FROM " + t)
    finally:
        c.close()


def import_all(data):
    if not isinstance(data, dict) or not isinstance(data.get("dvrs"), list) or not isinstance(data.get("users"), list):
        raise ApiError(400, "Arquivo de backup inválido.")
    c = conn()
    try:
        with c:
            for t in ("permissoes", "usuarios", "cameras", "dvrs"):
                c.execute("DELETE FROM " + t)
            for d in data["dvrs"]:
                _upsert_dvr(c, _text(d.get("id")), d)
            for u in data["users"]:
                _upsert_user(c, _text(u.get("id")), u)
    except sqlite3.IntegrityError:
        raise ApiError(400, "O backup tem usuários repetidos no mesmo DVR.")
    finally:
        c.close()


# HTTP
ROUTE = re.compile(r"^/api/(dvrs|users)/([A-Za-z0-9_-]{1,64})$")


class Handler(BaseHTTPRequestHandler):
    server_version = "CadastroDVR/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s  %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        senha = self.server.senha
        if not senha:
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                given = base64.b64decode(header[6:]).decode("utf-8").partition(":")[2]
                if hmac.compare_digest(given.encode("utf-8"), senha.encode("utf-8")):
                    return True
            except Exception:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Cadastro DVR"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 10_000_000:
            raise ApiError(413, "Arquivo grande demais.")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def _handle(self, method):
        if not self._authorized():
            return
        path = urlparse(self.path).path
        try:
            if method == "GET" and path in ("/", "/index.html"):
                with open(INDEX, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if path == "/api/data":
                if method == "GET":
                    c = conn()
                    try:
                        return self._send(200, get_all(c))
                    finally:
                        c.close()
                if method == "DELETE":
                    clear_all()
                    return self._send(200, {"ok": True})
            if path == "/api/import" and method == "POST":
                import_all(self._body())
                return self._send(200, {"ok": True})
            m = ROUTE.match(path)
            if m:
                kind, row_id = m.groups()
                if method == "PUT":
                    (put_dvr if kind == "dvrs" else put_user)(row_id, self._body())
                    return self._send(200, {"ok": True})
                if method == "DELETE":
                    delete_row("dvrs" if kind == "dvrs" else "usuarios", row_id)
                    return self._send(200, {"ok": True})
            raise ApiError(404, "Não encontrado.")
        except ApiError as e:
            self._send(e.code, {"erro": e.msg})
        except (ValueError, KeyError, TypeError, AttributeError):
            self._send(400, {"erro": "Dados inválidos."})
        except sqlite3.OperationalError as e:
            self._send(503, {"erro": "Banco ocupado, tente novamente. (%s)" % e})
        except Exception as e:  # noqa
            sys.stderr.write("ERRO: %r\n" % (e,))
            self._send(500, {"erro": "Erro interno no servidor."})

    def do_GET(self):    self._handle("GET")
    def do_POST(self):   self._handle("POST")
    def do_PUT(self):    self._handle("PUT")
    def do_DELETE(self): self._handle("DELETE")


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    try:
        sys.stdout.reconfigure(errors="replace")
        sys.stderr.reconfigure(errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Cadastro de acessos do DVR")
    ap.add_argument("--porta", type=int, default=int(os.environ.get("PORTA", 8080)))
    ap.add_argument("--host", default="0.0.0.0", help="0.0.0.0 = acessível pela rede; 127.0.0.1 = só neste computador")
    ap.add_argument("--senha", default=os.environ.get("SENHA", ""), help="senha opcional de acesso")
    args = ap.parse_args()

    init_db()
    srv = ThreadingHTTPServer((args.host, args.porta), Handler)
    srv.senha = args.senha
    print("Cadastro de acessos do DVR em execucao.")
    print("  Neste computador:   http://localhost:%d" % args.porta)
    if args.host == "0.0.0.0":
        print("  Outros computadores: http://%s:%d" % (lan_ip(), args.porta))
    print("  Banco de dados:     " + DB_PATH)
    print("  Senha de acesso:    " + ("ativada" if args.senha else "NAO definida (qualquer pessoa da rede pode editar)"))
    print("Feche esta janela (ou Ctrl+C) para parar o servidor.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor encerrado.")


if __name__ == "__main__":
    main()
