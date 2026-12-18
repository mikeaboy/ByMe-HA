from test_remote import TunnelTest
from ha_panel import Remote
from test_ha_panel import MemoryKeychain
from unittest.mock import patch
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from http.client import HTTPConnection
from urllib.error import HTTPError
import ssl, os, subprocess, unittest

class EndToEnd(TunnelTest):
    @patch("server.ingress.SUPERVISOR","127.0.0.1")
    def test_sync(self):
        t=self
        class Proxy(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_GET(self):
                h=dict(self.headers)
                h["Host"]=t.host
                h["X-Forwarded-Proto"]="https"
                c=HTTPConnection("127.0.0.1",t.api)
                c.request(self.command,self.path,self.rfile.read(int(h.get("Content-Length",0))),h)
                r=c.getresponse()
                self.send_response(r.status)
                self.end_headers()
                self.wfile.write(r.read())
                c.close()
            do_POST=do_GET
        cert=str(self.home/"cert.pem")
        key=str(self.home/"key.pem")
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1","-keyout",key,"-out",cert,"-subj","/CN=localhost","-addext","subjectAltName=DNS:localhost"],check=True,stderr=subprocess.DEVNULL)
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert,key)
        proxy=ThreadingHTTPServer(("127.0.0.1",0),Proxy)
        proxy.socket=context.wrap_socket(proxy.socket,server_side=True)
        address="https://localhost:"+str(self.serve(proxy))
        with patch.dict(os.environ,SSL_CERT_FILE=cert):
            keys=MemoryKeychain()
            a=Remote(self.home,keys)
            self.assertEqual(len(a.connect(address,self.invite())),2)
            device=self.devices.ids()[0]
            b=Remote(self.home,MemoryKeychain())
            b.connect(address,self.invite())
            a.sync("direct:a","一")
            b.sync("group:room","二")
            self.assertEqual(a.sync("group:room"),["我 · 二"])
            self.assertEqual(b.sync("direct:a"),["我 · 一"])
            b.clear()
            a.clear()
            a=Remote(self.home,keys)
            a.connect(a.endpoint,"")
            self.assertEqual(a.sync("direct:a"),["我 · 一"])
            self.form("revoke-"+device,self.csrf)
            with self.assertRaises(HTTPError) as e:a.perform("sync",("direct:a",))
            self.assertEqual(e.exception.code,401)
            self.assertIsNone(a.cache)
if __name__ == "__main__": unittest.main()
