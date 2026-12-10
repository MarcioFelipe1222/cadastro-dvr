(function(){
  'use strict';
  var style = document.createElement('style');
  style.textContent = `
  #auth-overlay{position:fixed;inset:0;z-index:99999;background:var(--bg,#f3f4f2);display:flex;align-items:center;justify-content:center;padding:18px}
  #auth-card{width:min(420px,100%);background:var(--surface,#fff);color:var(--ink,#1d2421);border:1px solid var(--line,#d6dbd7);border-radius:8px;padding:24px;box-shadow:0 12px 40px #0002}
  #auth-card h2{margin:0 0 8px} #auth-card input,#account-panel input,#account-panel select{width:100%;padding:9px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink);font:inherit;margin:4px 0 12px}
  #auth-card button,#account-panel button{padding:9px 14px;border:1px solid var(--line);border-radius:6px;background:var(--accent);color:var(--accent-ink);cursor:pointer;font:inherit}
  #auth-error{color:#b33;margin-top:10px;min-height:20px} #auth-tools{display:flex;gap:10px;align-items:center;font-size:13px;color:var(--muted)}
  #account-panel{display:none} #account-panel .account{padding:10px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap}
  #account-panel .account button{background:transparent;color:var(--danger)} #account-panel form{max-width:480px}
  body.operator [data-admin-only]{display:none!important}
  `;
  document.head.appendChild(style);
  var overlay=document.createElement('div'); overlay.id='auth-overlay'; overlay.innerHTML='<div id="auth-card"><h2>Entrar no Cadastro DVR</h2><p class="meta">Acesso interno do sistema</p><form id="auth-form"><label for="auth-user">Usuário</label><input id="auth-user" autocomplete="username" required value="admin"><label for="auth-pass">Senha</label><input id="auth-pass" type="password" autocomplete="current-password" required><button type="submit">Entrar</button></form><div id="auth-error" role="alert"></div><p class="meta">Primeiro acesso: admin / Dvr@2026!</p></div>';
  document.body.appendChild(overlay);
  var bar=document.createElement('div'); bar.id='auth-tools'; bar.innerHTML='<span id="auth-who"></span><button id="auth-logout" class="btn small">Sair</button>';
  var header=document.querySelector('header'); if(header) header.appendChild(bar);
  var nav=document.querySelector('nav');
  var tab=document.createElement('button'); tab.type='button'; tab.id='tab-contas'; tab.textContent='Contas do sistema'; tab.setAttribute('aria-selected','false'); if(nav) nav.appendChild(tab);
  var panel=document.createElement('section'); panel.id='account-panel'; panel.innerHTML='<div class="panel"><h2>Contas do sistema</h2><p class="meta">Administradores podem alterar os dados. Operadores têm acesso somente para consulta.</p><form id="account-form"><div class="grid"><div><label for="a-user">Novo login</label><input id="a-user" minlength="3" maxlength="40" pattern="[A-Za-z0-9_.-]+" required></div><div><label for="a-pass">Senha (mínimo 8 caracteres)</label><input id="a-pass" type="password" minlength="8" required></div><div><label for="a-role">Perfil</label><select id="a-role"><option value="operador">Operador (somente leitura)</option><option value="admin">Administrador</option></select></div></div><button type="submit">Criar conta</button></form><div id="account-list"></div></div><div class="panel"><h2>Alterar minha senha</h2><form id="password-form"><label for="p-current">Senha atual</label><input id="p-current" type="password" required><label for="p-new">Nova senha (mínimo 8 caracteres)</label><input id="p-new" type="password" minlength="8" required><button type="submit">Alterar senha</button></form></div>';
  var main=document.querySelector('main'); if(main) main.appendChild(panel);
  function api(method,path,body){return fetch(path,{method:method,headers:{'Content-Type':'application/json'},credentials:'same-origin',cache:'no-store',body:body===undefined?undefined:JSON.stringify(body)}).then(function(r){return r.json().catch(function(){return {};}).then(function(j){if(!r.ok)throw new Error(j.erro||'Erro no servidor.');return j;});});}
  function showLogin(){overlay.style.display='flex';bar.style.display='none';if(main)main.style.visibility='hidden';}
  function enter(s){overlay.style.display='none';bar.style.display='flex';if(main)main.style.visibility='';document.body.classList.toggle('operator',s.role!=='admin');document.getElementById('auth-who').textContent=s.username+' · '+(s.role==='admin'?'Administrador':'Operador');
    document.querySelectorAll('#view-usuarios .btn, #view-dvrs .btn, #view-dados .btn').forEach(function(b){if(s.role!=='admin')b.style.display='none';else b.style.display='';});
    if(s.role==='admin')loadAccounts();
  }
  function activateAccounts(){['usuarios','dvrs','dados'].forEach(function(n){var v=document.getElementById('view-'+n),t=document.getElementById('tab-'+n);if(v)v.classList.add('hidden');if(t)t.setAttribute('aria-selected','false');});panel.style.display='block';tab.setAttribute('aria-selected','true');if(window.scrollTo)window.scrollTo(0,0);}
  function leaveAccounts(){panel.style.display='none';}
  if(tab)tab.addEventListener('click',activateAccounts);
  document.querySelectorAll('#tab-usuarios,#tab-dvrs,#tab-dados').forEach(function(b){b.addEventListener('click',leaveAccounts);});
  function loadAccounts(){api('GET','/api/accounts').then(function(r){var list=document.getElementById('account-list');list.innerHTML=r.accounts.map(function(a){return '<div class="account"><span><b>'+escapeHtml(a.username)+'</b> · '+(a.role==='admin'?'Administrador':'Operador')+'</span><button type="button" data-account-del="'+escapeHtml(a.id)+'">Excluir</button></div>';}).join('')||'<p class="meta">Nenhuma conta.</p>';list.querySelectorAll('[data-account-del]').forEach(function(b){b.onclick=function(){if(confirm('Excluir esta conta?'))api('DELETE','/api/accounts/'+encodeURIComponent(b.dataset.accountDel)).then(loadAccounts).catch(alert);};});}).catch(function(e){alert(e.message);});}
  function escapeHtml(s){return String(s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
  document.getElementById('auth-form').addEventListener('submit',function(e){e.preventDefault();var err=document.getElementById('auth-error');err.textContent='';api('POST','/api/login',{username:document.getElementById('auth-user').value,password:document.getElementById('auth-pass').value}).then(function(s){location.reload();}).catch(function(x){err.textContent=x.message;});});
  document.getElementById('auth-logout').addEventListener('click',function(){api('POST','/api/logout').finally(function(){location.reload();});});
  document.getElementById('account-form').addEventListener('submit',function(e){e.preventDefault();api('POST','/api/accounts',{username:document.getElementById('a-user').value,password:document.getElementById('a-pass').value,role:document.getElementById('a-role').value}).then(function(){e.target.reset();loadAccounts();alert('Conta criada.');}).catch(function(x){alert(x.message);});});
  document.getElementById('password-form').addEventListener('submit',function(e){e.preventDefault();api('POST','/api/password',{current:document.getElementById('p-current').value,new:document.getElementById('p-new').value}).then(function(){e.target.reset();alert('Senha alterada.');}).catch(function(x){alert(x.message);});});
  api('GET','/api/session').then(function(s){if(s.authenticated)enter(s);else showLogin();}).catch(showLogin);
})();
