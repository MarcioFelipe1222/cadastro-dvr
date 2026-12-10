#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cadastro de acessos do DVR - servidor local com banco SQLite.
Usa apenas a biblioteca padrão do Python (nada para instalar) e não precisa de internet.

Uso:
    python server.py                       (porta 8080, sem senha)
    python server.py --porta 9000
    python server.py --admin NOME          (cria ou redefine a senha de um administrador)
"""
import argparse
import base64
import concurrent.futures
import getpass
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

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
CREATE TABLE IF NOT EXISTS contas (
    id         TEXT PRIMARY KEY,
    nome       TEXT NOT NULL,
    usuario    TEXT NOT NULL,
    papel      TEXT NOT NULL CHECK (papel IN ('admin', 'operador')),
    senha_hash TEXT NOT NULL,
    criado_em  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_conta_usuario ON contas(lower(usuario));
CREATE TABLE IF NOT EXISTS sessoes (
    token_hash TEXT PRIMARY KEY,
    conta_id   TEXT NOT NULL REFERENCES contas(id) ON DELETE CASCADE,
    expira     REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS permissoes (
    usuario_id   TEXT NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    camera_id    TEXT NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    visualizacao INTEGER NOT NULL DEFAULT 0,
    reproducao   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (usuario_id, camera_id)
);
"""


class ApiError(Exception):
    def __init__(self, code, msg, login=False):
        super().__init__(msg)
        self.code, self.msg, self.login = code, msg, login


def conn():
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.execute("PRAGMA foreign_keys = ON")
    c.row_factory = sqlite3.Row
    return c


def init_db():
    c = conn()
    c.execute("PRAGMA journal_mode = WAL")
    c.executescript(SCHEMA)
    # colunas acrescentadas depois (bancos criados por versões anteriores recebem aqui)
    cols = {r["name"] for r in c.execute("PRAGMA table_info(dvrs)")}
    for nome, tipo in (("host", "TEXT"), ("porta", "INTEGER"), ("modelo", "TEXT"),
                       ("serial", "TEXT"), ("sincronizado_em", "TEXT")):
        if nome not in cols:
            c.execute("ALTER TABLE dvrs ADD COLUMN %s %s" % (nome, tipo))
    c.commit()
    c.close()


# ---------- leitura ----------
def get_all(c):
    cams = {}
    for r in c.execute("SELECT id, dvr_id, num, nome FROM cameras ORDER BY dvr_id, num"):
        cams.setdefault(r["dvr_id"], []).append({"id": r["id"], "num": r["num"], "nome": r["nome"]})
    dvrs = [
        {"id": r["id"], "nome": r["nome"], "cameras": cams.get(r["id"], []),
         "host": r["host"], "porta": r["porta"], "modelo": r["modelo"],
         "serial": r["serial"], "sincronizadoEm": r["sincronizado_em"]}
        for r in c.execute("SELECT id, nome, host, porta, modelo, serial, sincronizado_em "
                           "FROM dvrs ORDER BY nome COLLATE NOCASE")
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


# ---------- escrita (sem commit próprio: quem chama controla a transação) ----------
def _text(v):
    return str(v if v is not None else "").strip()


def _upsert_dvr(c, dvr_id, body):
    nome = _text(body.get("nome"))
    cams = body.get("cameras")
    if not nome or not isinstance(cams, list) or not cams:
        raise ApiError(400, "Dados do DVR inválidos.")
    host = _text(body.get("host")) or None
    porta = int(body["porta"]) if body.get("porta") else None
    modelo = _text(body.get("modelo")) or None
    serial = _text(body.get("serial")) or None
    sinc = _text(body.get("sincronizadoEm")) or None
    c.execute(
        "INSERT INTO dvrs(id, nome, host, porta, modelo, serial, sincronizado_em) "
        "VALUES(?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET nome = excluded.nome, "
        "host = COALESCE(excluded.host, host), porta = COALESCE(excluded.porta, porta), "
        "modelo = COALESCE(excluded.modelo, modelo), serial = COALESCE(excluded.serial, serial), "
        "sincronizado_em = COALESCE(excluded.sincronizado_em, sincronizado_em)",
        (dvr_id, nome, host, porta, modelo, serial, sinc),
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


# ---------- DVRs Intelbras (protocolo HTTP/CGI compatível com Dahua) ----------
PORTAS_HTTP = (80, 8080, 81, 8081, 443)
RE_AUT = re.compile(r"^(Monitor|Replay|Playback)_?(\d+)$", re.I)


def _host_valido(host):
    try:
        ip = ipaddress.ip_address(_text(host))
    except ValueError:
        raise ApiError(400, "Informe o IP do DVR (ex.: 192.168.0.50).")
    if not (ip.is_private or ip.is_link_local):
        raise ApiError(400, "Só são permitidos IPs da rede local.")
    return str(ip)


def _porta_aberta(host, porta, timeout=0.6):
    try:
        with socket.create_connection((host, porta), timeout=timeout):
            return True
    except OSError:
        return False


def buscar_dvrs(rede):
    """Procura equipamentos com a porta 37777 aberta (porta própria de DVRs Intelbras/Dahua)."""
    if not rede:
        rede = lan_ip().rsplit(".", 1)[0] + ".0/24"
    try:
        net = ipaddress.ip_network(rede, strict=False)
    except ValueError:
        raise ApiError(400, "Faixa de rede inválida. Exemplo: 192.168.0.0/24")
    if net.version != 4 or not (net.is_private or net.is_link_local):
        raise ApiError(400, "Só são permitidas faixas de rede local (IPv4).")
    if net.num_addresses > 1024:
        raise ApiError(400, "Faixa grande demais. Use no máximo /22 (ex.: 192.168.0.0/24).")
    hosts = [str(h) for h in net.hosts()]
    with concurrent.futures.ThreadPoolExecutor(max_workers=128) as ex:
        abertos = [h for h, ok in zip(hosts, ex.map(lambda h: _porta_aberta(h, 37777), hosts)) if ok]
    achados = []
    for h in abertos:
        porta = next((p for p in PORTAS_HTTP if _porta_aberta(h, p, 0.8)), 80)
        achados.append({"host": h, "porta": porta})
    return {"rede": str(net), "dvrs": achados}


def _abrir(host, porta, usuario, senha):
    https = porta in (443, 8443)
    base = "%s://%s:%d" % ("https" if https else "http", host, porta)
    mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    mgr.add_password(None, base, usuario, senha)
    handlers = [urllib.request.HTTPDigestAuthHandler(mgr), urllib.request.HTTPBasicAuthHandler(mgr)]
    if https:
        handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    return urllib.request.build_opener(*handlers), base


def _get(opener, base, caminho, timeout=8):
    try:
        with opener.open(base + caminho, timeout=timeout) as r:
            texto = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise ApiError(422, "Usuário ou senha do DVR incorretos. (Várias tentativas erradas "
                                "podem bloquear a conta no próprio DVR.)")
        if e.code == 403:
            raise ApiError(422, "O DVR recusou o acesso (usuário sem permissão ou bloqueado).")
        raise ApiError(502, "O DVR respondeu com erro %d em %s." % (e.code, caminho.split("?")[0]))
    except (urllib.error.URLError, OSError):
        raise ApiError(502, "Não foi possível conectar ao DVR em %s. Confira o IP, a porta e se ele "
                            "está ligado na rede." % base.split("//")[1])
    if texto.lstrip().startswith("Error"):
        raise ApiError(502, "O DVR recusou o comando: " + " ".join(texto.split())[:100])
    return texto


def _get_opt(opener, base, caminho):
    try:
        return _get(opener, base, caminho)
    except ApiError as e:
        if e.code == 422:
            raise
        return ""


def _kv(texto):
    out = {}
    for linha in texto.splitlines():
        if "=" in linha:
            k, v = linha.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _perm(kv, prefixo):
    """Lê AuthorityList: Monitor_NN = visualização ao vivo; Replay_NN/Playback_NN = reprodução."""
    ver, rep = set(), set()
    pref = prefixo + ".AuthorityList["
    for k, v in kv.items():
        if k.startswith(pref):
            m = RE_AUT.match(v)
            if m:
                (ver if m.group(1).lower() == "monitor" else rep).add(int(m.group(2)))
    return ver, rep


def ler_dvr(host, porta, usuario, senha):
    host = _host_valido(host)
    try:
        porta = int(porta)
        assert 1 <= porta <= 65535
    except (ValueError, TypeError, AssertionError):
        raise ApiError(400, "Porta inválida.")
    usuario = _text(usuario)
    if not usuario or not senha:
        raise ApiError(400, "Informe o usuário e a senha do DVR.")
    opener, base = _abrir(host, porta, usuario, senha)

    txt_users = _get(opener, base, "/cgi-bin/userManager.cgi?action=getUserInfoAll")
    txt_grupos = _get_opt(opener, base, "/cgi-bin/userManager.cgi?action=getGroupInfoAll")
    txt_canais = _get_opt(opener, base, "/cgi-bin/configManager.cgi?action=getConfig&name=ChannelTitle")
    modelo = _get_opt(opener, base, "/cgi-bin/magicBox.cgi?action=getDeviceType").partition("=")[2].strip()
    serial = _get_opt(opener, base, "/cgi-bin/magicBox.cgi?action=getSerialNo").partition("=")[2].strip()

    kvg = _kv(txt_grupos)
    grupos = {}
    for k, v in kvg.items():
        m = re.match(r"^group\[(\d+)\]\.Name$", k)
        if m:
            grupos[v] = _perm(kvg, "group[%s]" % m.group(1))

    kvu = _kv(txt_users)
    indices = sorted(int(m.group(1)) for k in kvu for m in [re.match(r"^users\[(\d+)\]\.Name$", k)] if m)
    usuarios = []
    for i in indices:
        p = "users[%d]" % i
        login = kvu.get(p + ".Name", "")
        if not login or kvu.get(p + ".Anonymous", "").lower() == "true":
            continue
        if kvu.get(p + ".Reserved", "").lower() == "true" and login.lower() == "default":
            continue
        ver, rep = _perm(kvu, p)
        grupo = kvu.get(p + ".Group", "")
        herdado = False
        if not ver and not rep and grupo in grupos:
            ver, rep = grupos[grupo]
            herdado = True
        usuarios.append({"usuario": login, "memo": kvu.get(p + ".Memo", ""), "grupo": grupo,
                         "ver": sorted(ver), "rep": sorted(rep), "herdado": herdado})

    kvc = _kv(txt_canais)
    nomes = {}
    for k, v in kvc.items():
        m = re.match(r"^table\.ChannelTitle\[(\d+)\]\.Name$", k)
        if m:
            nomes[int(m.group(1)) + 1] = v
    nums = set(nomes)
    for u in usuarios:
        nums |= set(u["ver"]) | set(u["rep"])
    canais = [{"num": n, "nome": nomes.get(n) or "Câmera %d" % n} for n in sorted(nums)]

    avisos = []
    if not usuarios:
        avisos.append("Nenhum usuário foi reconhecido na resposta do DVR. Veja a resposta bruta abaixo.")
    if not canais:
        avisos.append("Nenhuma câmera foi reconhecida na resposta do DVR.")
    if not txt_grupos:
        avisos.append("Não foi possível ler os grupos de usuários (só as permissões de cada usuário foram usadas).")
    if any(u["herdado"] for u in usuarios):
        avisos.append("Alguns usuários não tinham permissões próprias e receberam as do grupo.")

    bruto = "\n".join(l for l in txt_users.splitlines() if "password" not in l.lower())
    return {"host": host, "porta": porta, "modelo": modelo, "serial": serial,
            "canais": canais, "usuarios": usuarios, "avisos": avisos, "bruto": bruto[:20000]}


def importar_leitura(body):
    l = body.get("leitura") or {}
    host = _host_valido(l.get("host"))
    try:
        porta = int(l.get("porta"))
    except (ValueError, TypeError):
        raise ApiError(400, "Leitura inválida.")
    canais, usuarios = l.get("canais"), l.get("usuarios")
    if not isinstance(canais, list) or not canais or not isinstance(usuarios, list):
        raise ApiError(400, "Leitura inválida: nenhuma câmera encontrada.")
    nome_pedido = _text(body.get("nome"))
    modelo = _text(l.get("modelo")) or None
    serial = _text(l.get("serial")) or None
    agora = time.strftime("%Y-%m-%d %H:%M:%S")
    c = conn()
    try:
        with c:
            row = c.execute("SELECT id FROM dvrs WHERE host = ? AND porta = ?", (host, porta)).fetchone()
            if not row and serial:
                row = c.execute("SELECT id FROM dvrs WHERE serial = ?", (serial,)).fetchone()
            criado = row is None
            dvr_id = secrets.token_hex(6) if criado else row["id"]
            if criado:
                c.execute("INSERT INTO dvrs(id, nome, host, porta, modelo, serial, sincronizado_em) "
                          "VALUES(?, ?, ?, ?, ?, ?, ?)",
                          (dvr_id, nome_pedido or "DVR " + host, host, porta, modelo, serial, agora))
            else:
                c.execute("UPDATE dvrs SET host = ?, porta = ?, modelo = COALESCE(?, modelo), "
                          "serial = COALESCE(?, serial), sincronizado_em = ? WHERE id = ?",
                          (host, porta, modelo, serial, agora, dvr_id))
                if nome_pedido:
                    c.execute("UPDATE dvrs SET nome = ? WHERE id = ?", (nome_pedido, dvr_id))

            atuais = {r["num"]: r["id"] for r in c.execute("SELECT id, num FROM cameras WHERE dvr_id = ?", (dvr_id,))}
            cam_id = {}
            for cam in canais:
                num = int(cam["num"])
                if num in cam_id:
                    continue
                nome_cam = _text(cam.get("nome")) or "Câmera %d" % num
                if num in atuais:
                    cam_id[num] = atuais[num]
                    c.execute("UPDATE cameras SET nome = ? WHERE id = ?", (nome_cam, atuais[num]))
                else:
                    cam_id[num] = secrets.token_hex(6)
                    c.execute("INSERT INTO cameras(id, dvr_id, num, nome) VALUES(?, ?, ?, ?)",
                              (cam_id[num], dvr_id, num, nome_cam))
            for num, cid in atuais.items():
                if num not in cam_id:
                    c.execute("DELETE FROM cameras WHERE id = ?", (cid,))

            existentes = {r["usuario"].lower(): r for r in
                          c.execute("SELECT id, nome, usuario FROM usuarios WHERE dvr_id = ?", (dvr_id,))}
            vistos, novos, atualizados = set(), 0, 0
            for u in usuarios:
                login = _text(u.get("usuario"))
                chave = login.lower()
                if not login or chave in vistos:
                    continue
                vistos.add(chave)
                if chave in existentes:
                    uid_ = existentes[chave]["id"]
                    atualizados += 1
                else:
                    uid_ = secrets.token_hex(6)
                    memo = _text(u.get("memo"))
                    nome_u = login if (not memo or memo.lower() == chave or re.search(r"'s account$", memo, re.I)) else memo
                    c.execute("INSERT INTO usuarios(id, nome, usuario, dvr_id) VALUES(?, ?, ?, ?)",
                              (uid_, nome_u, login, dvr_id))
                    novos += 1
                c.execute("DELETE FROM permissoes WHERE usuario_id = ?", (uid_,))
                ver = {int(n) for n in (u.get("ver") or [])}
                rep = {int(n) for n in (u.get("rep") or [])}
                for num in sorted(ver | rep):
                    if num in cam_id:
                        c.execute("INSERT INTO permissoes(usuario_id, camera_id, visualizacao, reproducao) "
                                  "VALUES(?, ?, ?, ?)", (uid_, cam_id[num], 1 if num in ver else 0, 1 if num in rep else 0))
            removidos = [r["usuario"] for k, r in existentes.items() if k not in vistos]
    except sqlite3.IntegrityError:
        raise ApiError(400, "Não foi possível gravar: dados repetidos na leitura.")
    finally:
        c.close()
    return {"ok": True, "dvrId": dvr_id, "criado": criado, "cameras": len(cam_id),
            "usuariosNovos": novos, "usuariosAtualizados": atualizados, "removidos": removidos}


# ---------- contas, senhas e sessões ----------
ITERACOES = 200_000
SESSAO_SEGUNDOS = 12 * 3600
RE_USUARIO = re.compile(r"^[A-Za-z0-9._-]{3,32}$")
_falhas, _falhas_lock = {}, threading.Lock()


def hash_senha(senha):
    salt = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), salt, ITERACOES)
    return "pbkdf2$%d$%s$%s" % (ITERACOES, salt.hex(), h.hex())


def verificar_senha(senha, armazenado):
    try:
        _, it, salt, h = armazenado.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), bytes.fromhex(salt), int(it))
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


HASH_FALSO = hash_senha("valor-sem-uso")  # gasta o mesmo tempo quando o usuário não existe


def _validar_senha(senha):
    if not isinstance(senha, str) or len(senha) < 8:
        raise ApiError(400, "A senha precisa ter pelo menos 8 caracteres.")
    if len(senha) > 200:
        raise ApiError(400, "Senha longa demais.")


def _validar_usuario(usuario):
    if not RE_USUARIO.match(usuario):
        raise ApiError(400, "O usuário deve ter de 3 a 32 caracteres: letras, números, ponto, hífen ou sublinhado.")


def _bloqueado(chave):
    with _falhas_lock:
        return _falhas.get(chave, (0, 0, 0))[1] > time.time()


def _falhou(chave, limite):
    agora = time.time()
    with _falhas_lock:
        n, ate, desde = _falhas.get(chave, (0, 0, agora))
        if agora - desde > 600 or (ate and ate <= agora):
            n, desde = 0, agora
        n += 1
        _falhas[chave] = (n, agora + 300 if n >= limite else 0, desde)


def _limpar_falhas(chave):
    with _falhas_lock:
        _falhas.pop(chave, None)


def precisa_criar_admin():
    c = conn()
    try:
        return c.execute("SELECT COUNT(*) FROM contas").fetchone()[0] == 0
    finally:
        c.close()


def _publica(r):
    return {"id": r["id"], "nome": r["nome"], "usuario": r["usuario"], "papel": r["papel"]}


def criar_sessao(c, conta_id):
    token = secrets.token_urlsafe(32)
    c.execute("DELETE FROM sessoes WHERE expira < ?", (time.time(),))
    c.execute("INSERT INTO sessoes(token_hash, conta_id, expira) VALUES(?, ?, ?)",
              (hashlib.sha256(token.encode()).hexdigest(), conta_id, time.time() + SESSAO_SEGUNDOS))
    c.commit()
    return token


def conta_da_sessao(token):
    if not token:
        return None
    h = hashlib.sha256(token.encode()).hexdigest()
    c = conn()
    try:
        r = c.execute("SELECT c.id, c.nome, c.usuario, c.papel, s.expira FROM sessoes s "
                      "JOIN contas c ON c.id = s.conta_id WHERE s.token_hash = ?", (h,)).fetchone()
        agora = time.time()
        if not r or r["expira"] < agora:
            return None
        if r["expira"] < agora + SESSAO_SEGUNDOS - 600:  # renova a sessão em uso
            c.execute("UPDATE sessoes SET expira = ? WHERE token_hash = ?", (agora + SESSAO_SEGUNDOS, h))
            c.commit()
        conta = _publica(r)
        conta["token_hash"] = h
        return conta
    finally:
        c.close()


def fazer_login(usuario, senha, ip):
    usuario = _text(usuario)
    chaves = (("u|%s|%s" % (ip, usuario.lower()), 5), ("ip|" + ip, 20))
    if any(_bloqueado(k) for k, _ in chaves):
        raise ApiError(429, "Muitas tentativas incorretas. Aguarde alguns minutos e tente de novo.")
    c = conn()
    try:
        r = c.execute("SELECT id, nome, usuario, papel, senha_hash FROM contas WHERE lower(usuario) = lower(?)",
                      (usuario,)).fetchone()
        ok = verificar_senha(senha if isinstance(senha, str) else "", r["senha_hash"] if r else HASH_FALSO)
        if not (r and ok):
            for k, lim in chaves:
                _falhou(k, lim)
            raise ApiError(401, "Usuário ou senha incorretos.")
        _limpar_falhas(chaves[0][0])
        return _publica(r), criar_sessao(c, r["id"])
    finally:
        c.close()


def criar_admin_inicial(body, ip):
    if ip not in ("127.0.0.1", "::1"):
        raise ApiError(403, "O primeiro acesso precisa ser feito no próprio computador do servidor "
                            "(abra http://localhost no navegador dele).")
    nome, usuario, senha = _text(body.get("nome")), _text(body.get("usuario")), body.get("senha")
    if not nome:
        raise ApiError(400, "Informe seu nome.")
    _validar_usuario(usuario)
    _validar_senha(senha)
    c = conn()
    try:
        with c:
            c.execute("BEGIN IMMEDIATE")
            if c.execute("SELECT COUNT(*) FROM contas").fetchone()[0]:
                raise ApiError(403, "Já existe um administrador. Entre com o seu usuário.")
            cid = secrets.token_hex(6)
            c.execute("INSERT INTO contas(id, nome, usuario, papel, senha_hash, criado_em) VALUES(?, ?, ?, 'admin', ?, ?)",
                      (cid, nome, usuario, hash_senha(senha), time.strftime("%Y-%m-%d %H:%M:%S")))
        r = c.execute("SELECT id, nome, usuario, papel FROM contas WHERE id = ?", (cid,)).fetchone()
        return _publica(r), criar_sessao(c, cid)
    finally:
        c.close()


def listar_contas():
    c = conn()
    try:
        return {"contas": [dict(_publica(r), criadoEm=r["criado_em"]) for r in
                           c.execute("SELECT id, nome, usuario, papel, criado_em FROM contas "
                                     "ORDER BY nome COLLATE NOCASE")]}
    finally:
        c.close()


def _admins_restantes(c, excluindo):
    return c.execute("SELECT COUNT(*) FROM contas WHERE papel = 'admin' AND id != ?", (excluindo,)).fetchone()[0]


def salvar_conta(conta_id, body):
    nome, usuario, papel = _text(body.get("nome")), _text(body.get("usuario")), _text(body.get("papel"))
    senha = body.get("senha") or ""
    if not nome:
        raise ApiError(400, "Informe o nome.")
    _validar_usuario(usuario)
    if papel not in ("admin", "operador"):
        raise ApiError(400, "Nível de acesso inválido.")
    c = conn()
    try:
        with c:
            atual = c.execute("SELECT id, papel FROM contas WHERE id = ?", (conta_id,)).fetchone()
            if not atual:
                _validar_senha(senha)
                c.execute("INSERT INTO contas(id, nome, usuario, papel, senha_hash, criado_em) VALUES(?, ?, ?, ?, ?, ?)",
                          (conta_id, nome, usuario, papel, hash_senha(senha), time.strftime("%Y-%m-%d %H:%M:%S")))
            else:
                if atual["papel"] == "admin" and papel != "admin" and not _admins_restantes(c, conta_id):
                    raise ApiError(400, "Precisa existir pelo menos um administrador.")
                c.execute("UPDATE contas SET nome = ?, usuario = ?, papel = ? WHERE id = ?",
                          (nome, usuario, papel, conta_id))
                if senha:
                    _validar_senha(senha)
                    c.execute("UPDATE contas SET senha_hash = ? WHERE id = ?", (hash_senha(senha), conta_id))
                    c.execute("DELETE FROM sessoes WHERE conta_id = ?", (conta_id,))  # derruba logins antigos
    except sqlite3.IntegrityError:
        raise ApiError(409, "Já existe uma conta com esse usuário.")
    finally:
        c.close()


def excluir_conta(conta_id, atual):
    if conta_id == atual["id"]:
        raise ApiError(400, "Você não pode excluir a sua própria conta.")
    c = conn()
    try:
        with c:
            r = c.execute("SELECT papel FROM contas WHERE id = ?", (conta_id,)).fetchone()
            if r and r["papel"] == "admin" and not _admins_restantes(c, conta_id):
                raise ApiError(400, "Precisa existir pelo menos um administrador.")
            c.execute("DELETE FROM contas WHERE id = ?", (conta_id,))
    finally:
        c.close()


def trocar_minha_senha(atual, body):
    senha_atual, nova = body.get("atual"), body.get("nova")
    _validar_senha(nova)
    c = conn()
    try:
        with c:
            r = c.execute("SELECT senha_hash FROM contas WHERE id = ?", (atual["id"],)).fetchone()
            if not r or not verificar_senha(senha_atual if isinstance(senha_atual, str) else "", r["senha_hash"]):
                raise ApiError(400, "A senha atual está incorreta.")
            c.execute("UPDATE contas SET senha_hash = ? WHERE id = ?", (hash_senha(nova), atual["id"]))
            c.execute("DELETE FROM sessoes WHERE conta_id = ? AND token_hash != ?", (atual["id"], atual["token_hash"]))
    finally:
        c.close()


def encerrar_sessao(token_hash):
    c = conn()
    try:
        with c:
            c.execute("DELETE FROM sessoes WHERE token_hash = ?", (token_hash,))
    finally:
        c.close()


def definir_admin_no_console(usuario):
    """Cria um administrador, ou redefine a senha dele (recuperação de acesso)."""
    _validar_usuario(usuario)
    s1 = getpass.getpass("Nova senha para %s (mínimo 8 caracteres): " % usuario)
    if s1 != getpass.getpass("Repita a senha: "):
        print("As senhas não conferem.")
        return 1
    _validar_senha(s1)
    c = conn()
    try:
        with c:
            r = c.execute("SELECT id FROM contas WHERE lower(usuario) = lower(?)", (usuario,)).fetchone()
            if r:
                c.execute("UPDATE contas SET senha_hash = ?, papel = 'admin' WHERE id = ?", (hash_senha(s1), r["id"]))
                c.execute("DELETE FROM sessoes WHERE conta_id = ?", (r["id"],))
                print("Senha do administrador '%s' redefinida." % usuario)
            else:
                c.execute("INSERT INTO contas(id, nome, usuario, papel, senha_hash, criado_em) VALUES(?, ?, ?, 'admin', ?, ?)",
                          (secrets.token_hex(6), usuario, usuario, hash_senha(s1), time.strftime("%Y-%m-%d %H:%M:%S")))
                print("Administrador '%s' criado." % usuario)
    finally:
        c.close()
    return 0


# ---------- HTTP ----------
ROUTE = re.compile(r"^/api/(dvrs|users)/([A-Za-z0-9_-]{1,64})$")


class Handler(BaseHTTPRequestHandler):
    server_version = "CadastroDVR/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s  %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, code, payload, ctype="application/json; charset=utf-8", cookie=None):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def _token(self):
        try:
            m = SimpleCookie(self.headers.get("Cookie", "")).get("sessao")
            return m.value if m else ""
        except Exception:
            return ""

    def _conta(self):
        return conta_da_sessao(self._token())

    @staticmethod
    def _cookie(token, max_age):
        return "sessao=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=%d" % (token, max_age)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 10_000_000:
            raise ApiError(413, "Arquivo grande demais.")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def _handle(self, method):
        path = urlparse(self.path).path
        try:
            ip = self.client_address[0]
            if method == "GET" and path in ("/", "/index.html"):
                with open(INDEX, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if method != "GET" and self.headers.get("X-Requested-With") != "cadastro-dvr":
                raise ApiError(403, "Requisição inválida.")
            # --- rotas públicas ---
            if path == "/api/sessao" and method == "GET":
                conta = self._conta()
                if conta:
                    return self._send(200, {"logado": True, "conta": {k: conta[k] for k in ("nome", "usuario", "papel")}})
                return self._send(200, {"logado": False, "precisaCriarAdmin": precisa_criar_admin()})
            if path == "/api/login" and method == "POST":
                b = self._body()
                conta, token = fazer_login(b.get("usuario"), b.get("senha"), ip)
                return self._send(200, {"conta": conta}, cookie=self._cookie(token, SESSAO_SEGUNDOS))
            if path == "/api/setup" and method == "POST":
                conta, token = criar_admin_inicial(self._body(), ip)
                return self._send(200, {"conta": conta}, cookie=self._cookie(token, SESSAO_SEGUNDOS))
            # --- daqui em diante é preciso estar logado ---
            conta = self._conta()
            if not conta:
                raise ApiError(401, "Sua sessão expirou. Entre novamente.", login=True)
            if path == "/api/logout" and method == "POST":
                encerrar_sessao(conta["token_hash"])
                return self._send(200, {"ok": True}, cookie=self._cookie("", 0))
            if path == "/api/minha-senha" and method == "POST":
                trocar_minha_senha(conta, self._body())
                return self._send(200, {"ok": True})
            admin = conta["papel"] == "admin"
            if (path.startswith("/api/contas") or (path == "/api/import" and method == "POST")
                    or (path == "/api/data" and method == "DELETE")) and not admin:
                raise ApiError(403, "Apenas administradores podem fazer isso.")
            if path == "/api/contas" and method == "GET":
                return self._send(200, listar_contas())
            mc = re.match(r"^/api/contas/([A-Za-z0-9_-]{1,64})$", path)
            if mc and method == "PUT":
                salvar_conta(mc.group(1), self._body())
                return self._send(200, {"ok": True})
            if mc and method == "DELETE":
                excluir_conta(mc.group(1), conta)
                return self._send(200, {"ok": True})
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
            if path == "/api/dvr/buscar" and method == "GET":
                q = parse_qs(urlparse(self.path).query)
                return self._send(200, buscar_dvrs(_text((q.get("rede") or [""])[0])))
            if path == "/api/dvr/ler" and method == "POST":
                b = self._body()
                return self._send(200, ler_dvr(b.get("host"), b.get("porta") or 80, b.get("usuario"), b.get("senha")))
            if path == "/api/dvr/importar" and method == "POST":
                return self._send(200, importar_leitura(self._body()))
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
            self._send(e.code, {"erro": e.msg, "login": True} if e.login else {"erro": e.msg})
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
    ap.add_argument("--admin", metavar="USUARIO", help="cria um administrador (ou redefine a senha dele) e sai")
    ap.add_argument("--senha", default="", help=argparse.SUPPRESS)  # antigo; agora existe login no sistema
    args = ap.parse_args()

    init_db()
    if args.admin:
        sys.exit(definir_admin_no_console(args.admin))
    srv = ThreadingHTTPServer((args.host, args.porta), Handler)
    print("Cadastro de acessos do DVR em execucao.")
    print("  Neste computador:   http://localhost:%d" % args.porta)
    if args.host == "0.0.0.0":
        print("  Outros computadores: http://%s:%d" % (lan_ip(), args.porta))
    print("  Banco de dados:     " + DB_PATH)
    if args.senha:
        print("  Aviso: --senha nao e mais usado; o acesso agora e por usuario e senha no navegador.")
    print("  Acesso:             " + ("PRIMEIRO ACESSO: abra http://localhost:%d neste computador e crie o administrador." % args.porta
                                     if precisa_criar_admin() else "login por usuario e senha"))
    print("Feche esta janela (ou Ctrl+C) para parar o servidor.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor encerrado.")


if __name__ == "__main__":
    main()
