#!/usr/bin/env python3
# Cria uma cópia consistente do SQLite mesmo com o servidor em execução.
import os, sqlite3, time
BASE = os.path.dirname(os.path.abspath(__file__))
src = os.path.join(BASE, 'cadastro-dvr.db')
if not os.path.exists(src):
    raise SystemExit('Banco cadastro-dvr.db ainda não existe. Inicie o sistema primeiro.')
out = os.path.join(BASE, 'backup-cadastro-dvr-' + time.strftime('%Y%m%d-%H%M%S') + '.db')
with sqlite3.connect(src) as origem, sqlite3.connect(out) as destino:
    origem.backup(destino)
print('Backup criado:', out)
