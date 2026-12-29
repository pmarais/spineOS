"""Minimal, zero-dependency HTML sign-in & registration page for browser device-code auth."""

from __future__ import annotations

import html


def render_login_page(*, user_code: str = "") -> str:
    safe_code = html.escape(user_code.strip().upper(), quote=True)
    code_badge = (
        f'<div class="code-pill">Chat connect code: <strong>{safe_code}</strong></div>'
        if safe_code
        else ""
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in · SpineOS</title>
<style>
  :root {{
    --paper:#faf8f3; --panel:#ffffff; --line:#e3ded2; --line2:#cfc8b8;
    --ink:#1c1f26; --dim:#494e5a; --green:#1c664b; --green-deep:#154f3a;
    --green-soft:#e7f0eb; --rose:#943535; --rose-soft:#fbeaea;
  }}
  * {{ box-sizing:border-box; margin:0; padding:0; }}
  body {{
    min-height:100vh; display:grid; place-items:center; padding:24px;
    background:var(--paper); color:var(--ink);
    font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Inter,Roboto,sans-serif;
    line-height:1.5;
  }}
  main {{
    width:100%; max-width:420px; background:var(--panel);
    border:1px solid var(--line); border-radius:14px; padding:32px 28px;
    box-shadow:0 8px 30px rgba(28,31,38,.06);
  }}
  .brand {{ display:flex; align-items:center; gap:10px; margin-bottom:20px; }}
  .wordmark {{ font-family:ui-monospace,'SF Mono',Menlo,monospace; font-size:19px; font-weight:700; }}
  .wordmark b {{ color:var(--green); }}
  h1 {{ font-family:'Iowan Old Style',Palatino,Georgia,serif; font-size:28px; font-weight:600; margin-bottom:6px; }}
  .sub {{ color:var(--dim); font-size:14.5px; margin-bottom:18px; }}
  .code-pill {{
    background:var(--green-soft); color:var(--green-deep); border:1px solid rgba(28,102,75,.25);
    border-radius:8px; padding:8px 12px; font-size:13.5px; margin-bottom:18px;
    font-family:ui-monospace,'SF Mono',Menlo,monospace;
  }}
  .tabs {{ display:grid; grid-template-columns:1fr 1fr; gap:6px; background:#f2efe7; padding:4px; border-radius:9px; margin-bottom:18px; }}
  .tabs button {{
    border:none; background:transparent; padding:9px; border-radius:6px;
    font-weight:600; font-size:14px; color:var(--dim); cursor:pointer;
  }}
  .tabs button[aria-pressed="true"] {{ background:var(--panel); color:var(--green-deep); box-shadow:0 1px 3px rgba(0,0,0,.08); }}
  .field {{ margin-bottom:14px; }}
  label {{ display:block; font-size:13.5px; font-weight:600; margin-bottom:5px; }}
  input {{
    width:100%; padding:10px 12px; font-size:15px; border:1.5px solid var(--line2);
    border-radius:8px; background:var(--panel); color:var(--ink);
  }}
  input:focus {{ outline:3px solid rgba(28,102,75,.25); border-color:var(--green); }}
  .submit {{
    width:100%; margin-top:6px; padding:12px; border:none; border-radius:8px;
    background:var(--green); color:#fff; font-size:15px; font-weight:600; cursor:pointer;
  }}
  .submit:hover {{ background:var(--green-deep); }}
  .submit:disabled {{ opacity:.6; cursor:wait; }}
  .msg {{ margin-top:14px; padding:12px 14px; border-radius:8px; font-size:14px; display:none; }}
  .msg.err {{ display:block; background:var(--rose-soft); color:var(--rose); border:1px solid rgba(148,53,53,.25); }}
  .msg.ok {{ display:block; background:var(--green-soft); color:var(--green-deep); border:1px solid rgba(28,102,75,.28); }}
  .hidden {{ display:none; }}
</style>
</head>
<body>
<main>
  <div class="brand">
    <svg width="28" height="28" viewBox="0 0 64 64" fill="none" aria-hidden="true">
      <rect width="64" height="64" rx="14" fill="#1c664b"/>
      <rect x="30.25" y="9" width="3.5" height="46" rx="1.75" fill="#7fd0b2" fill-opacity="0.75"/>
      <rect x="19" y="9" width="30" height="8.5" rx="4.25" fill="#faf8f3"/>
      <rect x="14" y="21.5" width="27" height="8.5" rx="4.25" fill="#faf8f3"/>
      <rect x="23" y="34" width="27" height="8.5" rx="4.25" fill="#faf8f3"/>
      <rect x="15" y="46.5" width="30" height="8.5" rx="4.25" fill="#faf8f3"/>
      <circle cx="32" cy="13.25" r="1.75" fill="#1c664b"/>
      <circle cx="32" cy="25.75" r="1.75" fill="#1c664b"/>
      <circle cx="32" cy="38.25" r="1.75" fill="#1c664b"/>
      <circle cx="32" cy="50.75" r="1.75" fill="#1c664b"/>
    </svg>
    <span class="wordmark"><b>spine</b>OS</span>
  </div>

  <h1 id="heading">Sign in to SpineOS</h1>
  <p class="sub" id="sub">Connect your chat to your personal and shared workspaces.</p>
  {code_badge}

  <div class="tabs" role="group" aria-label="Account mode">
    <button type="button" id="tab-login" aria-pressed="true">Sign in</button>
    <button type="button" id="tab-register" aria-pressed="false">Create account</button>
  </div>

  <form id="auth-form">
    <input type="hidden" id="user_code" value="{safe_code}">
    <div class="field hidden" id="name-wrap">
      <label for="display_name">Your name</label>
      <input id="display_name" type="text" autocomplete="name" placeholder="Philip">
    </div>
    <div class="field">
      <label for="email">Email</label>
      <input id="email" type="email" required autocomplete="email" placeholder="you@example.com">
    </div>
    <div class="field">
      <label for="password">Password</label>
      <input id="password" type="password" required minlength="8" autocomplete="current-password" placeholder="At least 8 characters">
    </div>
    <div class="field hidden" id="invite-wrap">
      <label for="invite_code">Invite code</label>
      <input id="invite_code" type="text" autocomplete="off" placeholder="Required after the first account">
    </div>
    <button class="submit" id="submit-btn" type="submit">Sign in</button>
  </form>

  <div id="status" class="msg" role="status" aria-live="polite"></div>
</main>
<script>
  let mode = 'login';
  const tabLogin = document.getElementById('tab-login');
  const tabReg = document.getElementById('tab-register');
  const nameWrap = document.getElementById('name-wrap');
  const inviteWrap = document.getElementById('invite-wrap');
  const heading = document.getElementById('heading');
  const submitBtn = document.getElementById('submit-btn');
  const pwInput = document.getElementById('password');
  const statusEl = document.getElementById('status');
  const form = document.getElementById('auth-form');

  function setMode(next) {{
    mode = next;
    const isReg = mode === 'register';
    tabLogin.setAttribute('aria-pressed', String(!isReg));
    tabReg.setAttribute('aria-pressed', String(isReg));
    nameWrap.classList.toggle('hidden', !isReg);
    inviteWrap.classList.toggle('hidden', !isReg);
    heading.textContent = isReg ? 'Create your SpineOS account' : 'Sign in to SpineOS';
    submitBtn.textContent = isReg ? 'Create account & connect' : 'Sign in & connect';
    pwInput.setAttribute('autocomplete', isReg ? 'new-password' : 'current-password');
    statusEl.className = 'msg';
    statusEl.textContent = '';
  }}
  tabLogin.addEventListener('click', () => setMode('login'));
  tabReg.addEventListener('click', () => setMode('register'));

  form.addEventListener('submit', async (e) => {{
    e.preventDefault();
    submitBtn.disabled = true;
    statusEl.className = 'msg';
    try {{
      const payload = {{
        mode,
        email: document.getElementById('email').value.trim(),
        password: pwInput.value,
        display_name: document.getElementById('display_name').value.trim() || null,
        user_code: document.getElementById('user_code').value.trim() || null,
        invite_code: document.getElementById('invite_code').value.trim() || null,
      }};
      const res = await fetch('/v1/auth/device/complete', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(payload),
      }});
      const data = await res.json();
      if (!res.ok) {{
        throw new Error(data.message || data.detail || 'Sign-in failed');
      }}
      form.classList.add('hidden');
      document.querySelector('.tabs').classList.add('hidden');
      statusEl.className = 'msg ok';
      if (data.device_approved) {{
        statusEl.innerHTML = '<strong>Signed in as ' + data.email + '.</strong><br>You can close this tab and tell your chat &ldquo;done&rdquo; — or <a href="/app" style="color:var(--green-deep);font-weight:600">open the Web Dashboard &rarr;</a>';
      }} else {{
        statusEl.innerHTML = '<strong>Signed in as ' + data.email + '.</strong><br><a href="/app" style="color:var(--green-deep);font-weight:600">Open your Web Dashboard &rarr;</a>';
      }}
    }} catch (err) {{
      statusEl.className = 'msg err';
      statusEl.textContent = err.message || 'Could not complete sign-in.';
    }} finally {{
      submitBtn.disabled = false;
    }}
  }});
</script>
</body>
</html>
"""
