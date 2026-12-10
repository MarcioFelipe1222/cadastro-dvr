/* Autenticação e gerenciamento de contas do Cadastro DVR.
   Inclua este arquivo no index.html antes de </body>. */
(function () {
  'use strict';
  var current = null;
  function el(tag, attrs, html) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    if (html !== undefined) n.innerHTML = html;
    return n;
  }
  function api(method, path, body) {
    return fetch(path, {
      method: method,
      headers: {'Content-Type': 'application/json'},
      credentials: 'same-origin',
      cache: 'no-store',
      body: body === undefined ? undefined : JSON.stringify(body)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.erro || (r.status === 401 ? 'Sessão encerrada.' : 'Falha na operação.'));
        return j;
      });
    });
  }
  var css = el('style', {}, `
    #auth-cover{position:fixed;inset:0;z-index:99999;background:var(--bg,#f3f4f2);display:flex;align-items:center;justify-content:center;padding:20px}
    #auth-card{width:min(420px,100%);background:var(--surface,#fff);color:var(--ink,#1d2421);border:1px solid var(--line,#d6dbd7);border-radius:8px;padding:24px}
    #auth-card h2{margin:0 0 18px} #auth-card label,#accounts-panel label{display:block;margin:10px 0 4px}
    #auth-card input,#accounts-panel input,#accounts-panel select{width:100%;padding:10px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink);font:inherit}
    #auth-error{color:var(--danger,#a8322a);min-height:22px;margin-top:8px;font-size:13px}
    #auth-user{font-size:13px;color:var(--muted);margin-left:auto}
    #tab-contas{display:none}
    #accounts-panel .account{padding:10px;border:1px solid var(--line);border-radius:6px;margin-top:8px;display:flex;justify-content:space-between;gap:10px;align-items:center}
    body.auth-readonly #view-dvrs .actions,body.auth-readonly #view-usuarios .panel:first-child,
    body.auth-readonly #view-dados .actions{display:none!important}\n    body.auth-readonly #view-usuarios [data-edit],body.auth-readonly #view-usuarios [data-del],body.auth-readonly #view-dvrs .user-head button,body.auth-readonly #imp-panel{display:none!important}
    body.auth-readonly #tab-dados{display:none}
  `);
  document.head.appendChild(css);

  var cover = el('div', {id:'auth-cover'}, `
    <form id="auth-card">
      <h2>Entrar no Cadastro DVR</h2>
      <label for="auth-username">Usuário</label>
      <input id="auth-username" name="username" autocomplete="username" required>
      <label for="auth-password">Senha</label>
      <input id="auth-password" name="password" type="password" autocomplete="current-password" required>
      <div class="actions"><button class="btn primary" type="submit">Entrar</button></div>
      <div id="auth-error" role="alert"></div>
      <p class="meta">Acesso protegido por conta individual.</p>
    </form>`);
  document.body.appendChild(cover);

  var nav = document.querySelector('header nav');
  var tab = el('button', {id:'tab-contas', type:'button', role:'tab', 'aria-selected':'false'}, 'Contas do sistema');
  nav.appendChild(tab);
  var userLabel = el('span', {id:'auth-user'}, '');
  nav.parentNode.insertBefore(userLabel, nav);
  var panel = el('section', {id:'view-contas', class:'hidden'}, `
    <div class="panel" id="accounts-panel">
      <h2>Nova conta de acesso</h2>
      <p class="meta">Crie contas para entrar no Cadastro DVR. Isso não cria usuários nos equipamentos DVR.</p>
      <div class="grid">
        <div><label for="acc-name">Nome</label><input id="acc-name" required></div>
        <div><label for="acc-user">Usuário de acesso</label><input id="acc-user" autocomplete="off" required></div>
        <div><label for="acc-pass">Senha (mínimo 8 caracteres)</label><input id="acc-pass" type="password" autocomplete="new-password" required></div>
        <div><label for="acc-role">Perfil</label><select id="acc-role"><option value="operador">Usuário comum (somente consulta)</option><option value="admin">Administrador</option></select></div>
      </div>
      <div class="actions"><button class="btn primary" id="acc-create" type="button">Criar conta</button></div>
    </div>
    <div class="panel"><h2>Contas cadastradas</h2><div id="acc-list"></div></div>
  `);
  document.querySelector('main').appendChild(panel);

  function showLogin(message) {
    cover.style.display = 'flex';
    document.getElementById('auth-error').textContent = message || '';
    document.getElementById('auth-password').value = '';
    document.getElementById('auth-username').focus();
  }
  function applyRole(user) {
    current = user;
    cover.style.display = 'none';
    userLabel.textContent = user.nome + ' (' + (user.role === 'admin' ? 'Administrador' : 'Consulta') + ')';
    tab.style.display = user.role === 'admin' ? '' : 'none';
    document.body.classList.toggle('auth-readonly', user.role !== 'admin');
    if (user.role !== 'admin' && document.getElementById('view-dados')) {
      document.getElementById('view-dados').classList.add('hidden');
      document.getElementById('view-usuarios').classList.remove('hidden');
      document.getElementById('view-dvrs').classList.add('hidden');
    }
  }
  document.getElementById('auth-card').addEventListener('submit', function (e) {
    e.preventDefault();
    api('POST', '/api/login', {
      username: document.getElementById('auth-username').value.trim(),
      password: document.getElementById('auth-password').value
    }).then(function (r) {
      applyRole(r.user);
      window.location.reload();
    }).catch(function (err) { document.getElementById('auth-error').textContent = err.message; });
  });

  function renderAccounts() {
    api('GET', '/api/accounts').then(function (r) {
      var box = document.getElementById('acc-list');
      if (!r.accounts.length) { box.textContent = 'Nenhuma conta cadastrada.'; return; }
      box.innerHTML = r.accounts.map(function (a) {
        var safe = function (v) { return String(v).replace(/[&<>"']/g, function (c) { return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); };
        return '<div class="account"><div><b>' + safe(a.nome) + '</b><div class="meta">@' + safe(a.username) + ' · ' + (a.role === 'admin' ? 'Administrador' : 'Usuário comum') + '</div></div>' +
          (a.id === current.id ? '<span class="meta">Você</span>' : '<button class="btn small danger" data-account-del="' + safe(a.id) + '">Excluir</button>') + '</div>';
      }).join('');
      box.querySelectorAll('[data-account-del]').forEach(function (b) {
        b.onclick = function () {
          if (!confirm('Excluir esta conta de acesso?')) return;
          api('DELETE', '/api/accounts/' + encodeURIComponent(b.dataset.accountDel)).then(renderAccounts).catch(function (e) { alert(e.message); });
        };
      });
    }).catch(function (e) { document.getElementById('acc-list').textContent = e.message; });
  }
  document.getElementById('acc-create').onclick = function () {
    var nome = document.getElementById('acc-name').value.trim();
    var username = document.getElementById('acc-user').value.trim();
    var password = document.getElementById('acc-pass').value;
    var role = document.getElementById('acc-role').value;
    if (!nome || !username || password.length < 8) { alert('Preencha nome, usuário e senha com pelo menos 8 caracteres.'); return; }
    api('POST', '/api/accounts', {nome:nome, username:username, password:password, role:role})
      .then(function () {
        document.getElementById('acc-name').value = '';
        document.getElementById('acc-user').value = '';
        document.getElementById('acc-pass').value = '';
        renderAccounts(); alert('Conta criada com sucesso.');
      }).catch(function (e) { alert(e.message); });
  };
  tab.onclick = function () {
    ['usuarios','dvrs','dados','contas'].forEach(function (n) {
      var view = document.getElementById('view-' + n);
      if (view) view.classList.toggle('hidden', n !== 'contas');
      var b = document.getElementById('tab-' + n);
      if (b) b.setAttribute('aria-selected', n === 'contas' ? 'true' : 'false');
    });
    renderAccounts();
  };

  // Botão de encerramento da sessão.
  var logout = el('button', {type:'button', class:'btn small', id:'auth-logout'}, 'Sair');
  nav.parentNode.insertBefore(logout, nav);
  logout.onclick = function () { api('POST','/api/logout').finally(function () { window.location.reload(); }); };

  api('GET', '/api/session').then(function (r) { applyRole(r.user); })
    .catch(function () { showLogin('Entre com seu usuário e senha.'); });
})();
