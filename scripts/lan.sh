#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
if [ ! -e .env ]; then cp .env.example .env; fi
python3 - <<'PY'
import ipaddress,os,socket,re
from pathlib import Path
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
    sock.connect(("192.0.2.1",9))
    ip=os.getenv("LAN_IP") or sock.getsockname()[0]
if not any(ipaddress.ip_address(ip) in ipaddress.ip_network(cidr) for cidr in ("192.168.0.0/16","10.0.0.0/8","172.16.0.0/12")):
    raise SystemExit("Informe o IPv4 privado em LAN_IP")
path=Path(".env")
data=path.read_text()
port=re.search(r"^LOCAL_PORT=(\d+)$",data,re.M)
url=f"http://{ip}:{port[1] if port else '3000'}"
if re.search(r"^PUBLIC_URL=https:",data,re.M):
    raise SystemExit("HTTPS já configurado. Use scripts/install.sh")
data=re.sub(r"^(PUBLIC_URL|BIND_IP)=.*\n?", "",data,flags=re.M)
path.write_text(data.rstrip()+f"\nBIND_IP={ip}\nPUBLIC_URL={url}\n")
print("HyperCloud •",url)
PY
exec ./scripts/install.sh
