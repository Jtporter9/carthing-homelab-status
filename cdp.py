import json,urllib.request,socket,base64,os,struct,sys
ws=[t for t in json.load(urllib.request.urlopen("http://127.0.0.1:9222/json")) if t["type"]=="page"][0]["webSocketDebuggerUrl"]
path="/"+ws.split("/",3)[3]
s=socket.create_connection(("127.0.0.1",9222))
s.send(("GET %s HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n"%(path,base64.b64encode(os.urandom(16)).decode())).encode())
buf=b""
while b"\r\n\r\n" not in buf: buf+=s.recv(1)
def rx(n):
  d=b""
  while len(d)<n: d+=s.recv(n-len(d))
  return d
def call(i,method,params={}):
  msg=json.dumps({"id":i,"method":method,"params":params}).encode();m=os.urandom(4)
  hdr=bytes([0x81,0x80|126])+struct.pack(">H",len(msg)) if len(msg)>125 else bytes([0x81,0x80|len(msg)])
  s.send(hdr+m+bytes(b^m[k%4] for k,b in enumerate(msg)))
  while True:
    data=b""
    while True:
      h=rx(2);fin=h[0]&0x80;l=h[1]&0x7f
      if l==126:l=struct.unpack(">H",rx(2))[0]
      elif l==127:l=struct.unpack(">Q",rx(8))[0]
      data+=rx(l)
      if fin:break
    r=json.loads(data)
    if r.get("id")==i:return r
if sys.argv[1]=="reload": print(call(1,"Page.reload",{"ignoreCache":True}).get("error","reloaded"))
elif sys.argv[1]=="eval": print(call(1,"Runtime.evaluate",{"expression":sys.argv[2]}))
else:
  r=call(1,"Page.captureScreenshot",{"format":"png"});open(sys.argv[2],"wb").write(base64.b64decode(r["result"]["data"]));print("shot")
