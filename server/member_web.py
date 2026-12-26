"""Separate web entry for members, with no legacy device privileges."""
import json
import secrets
from html import escape
from http.cookies import SimpleCookie, CookieError
from pathlib import Path

from .members import ROLES


def controls(members,host,csrf,button,fold):
    lines = [f'<p>成員網址 https://{escape(host)}/mobile/</p>',
             '<p>新裝置請使用 ByMe 帳號登入。首次以屋主帳號登入後停用新配對，原裝置配對仍有效。請勿分享舊裝置配對碼。</p>']
    rows = members.roster()
    roles = ('family','friend') if rows else ('owner',)
    if not rows or any(role=='owner' and ready for _,_,role,_,ready in rows):
        lines.append(f'<form method="post" action="./"><input type="hidden" name="csrf" value="{csrf}">'
                     '<label>登入名稱<input name="name" maxlength="32" required></label>'
                     '<label>身分<select name="role">'+''.join(f'<option value="{r}">{ROLES[r]}</option>' for r in roles)+
                     '</select></label><button name="action" value="member-new">產生啟用碼</button></form>')
    for person,name,role,active,ready in rows:
        state = "停用" if not active else ("已啟用" if ready else "待啟用")
        options = ""
        if active:
            options = button("member-reset-"+person,"重發啟用碼並撤銷密碼及全部登入")
            if role != 'owner':
                if ready:
                    change = "friend" if role == "family" else "family"
                    options += button("member-to"+change+"-"+person,"改為"+ROLES[change]+"並登出")
                options += button("member-stop-"+person,"停用帳號")
        else:
            options = button("member-resume-"+person,"恢復帳號")
        lines.append(fold(escape(name)+" · "+ROLES[role]+" · "+state,options))
    return fold("成員帳號與邀請","".join(lines))


def members_device_valid(members,value):
    from .devices import digest
    if not value.isascii() or len(value)!=43:return True
    with members.transaction() as db:
        return bool(db.execute("SELECT 1 FROM devices WHERE fingerprint=?",(digest(value),)).fetchone())


def serve(req,members,host):
    if req.command == 'GET':
        nonce = secrets.token_hex(16)
        data = Path(__file__).with_name('web').joinpath('members.html').read_text().replace('NONCE',nonce).encode()
        req.send_response(200)
        req.send_header('Content-Type','text/html; charset=utf-8')
        req.send_header('Content-Length',str(len(data)))
        req.send_header('Cache-Control','no-store')
        req.send_header('Content-Security-Policy',f"default-src 'none'; connect-src 'self'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'")
        req.end_headers()
        req.wfile.write(data)
        return
    if req.headers.get_all('Origin') != ['https://'+host] or int(req.headers['Content-Length'])>8192:
        return req.respond(403,{})
    body = json.loads(req.rfile.read(int(req.headers['Content-Length'])))
    if not isinstance(body,dict) or not all(isinstance(v,str) for v in body.values()):
        return req.respond(400,{})
    action = body.get('action')
    cookie = SimpleCookie()
    try:
        cookie.load(req.headers.get('Cookie',''))
    except CookieError:
        return req.respond(400,{})
    key = '__Host-byme-member'
    token = cookie[key].value if key in cookie else ''
    if '__Host-byme-device' in cookie and members_device_valid(members,cookie['__Host-byme-device'].value):
        from .accounts import linked
        if not linked(members,cookie['__Host-byme-device'].value,token):
            return req.respond(409,{})
    if action in ('login','redeem'):
        if action == 'redeem':
            issued = members.redeem(body.get('code',''))
        else:
            issued = members.login(body.get('name',''),body.get('password',''),body.get('ticket',''))
        if not issued:
            return req.respond(401,{})
        if token and token.isascii():
            members.visit(token,action='logout')
        return req.respond(200,{},member=issued)
    if action not in ('read','send','logout','logoutAll','code'):
        return req.respond(400,{})
    value = members.visit(token,body.get('room',''),body.get('message',''),action,body.get('identity',''))
    if value is None:
        return req.respond(401,{})
    return req.respond(200,value,member='' if action.startswith('logout') else None)
