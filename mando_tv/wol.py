"""Wake-on-LAN con broadcast dinámico."""
import socket
from typing import List, Optional
from . import config, discovery
from .config import Color


def _ip_local() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return ""


def enviar_wol(mac: str, ip_destino: Optional[str] = None) -> bool:
    """Envía Magic Packet Wake-on-LAN a través de broadcasts dinámicos y puertos 9 y 7."""
    try:
        clean = mac.replace(":", "").replace("-", "")
        data = bytes.fromhex("FF" * 6 + clean * 16)

        destinos: List[str] = ["255.255.255.255"]
        ip_ref = ip_destino
        if not ip_ref:
            mac_norm = mac.strip().lower()
            if mac_norm == config.MAC_LG.strip().lower():
                ip_ref = discovery.resolver_ip_lg()
            elif mac_norm == config.MAC_XIAOMI.strip().lower():
                ip_ref = discovery.resolver_ip_xiaomi()

        local_ip = _ip_local()
        for ref in (ip_ref, local_ip):
            if ref:
                bcast = discovery.broadcast_subred(ref)
                if bcast not in destinos:
                    destinos.append(bcast)
        if ip_ref and ip_ref not in destinos:
            destinos.append(ip_ref)

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for dest in destinos:
                try:
                    s.sendto(data, (dest, 9))
                    s.sendto(data, (dest, 7))
                except Exception:
                    pass
        return True
    except Exception as e:
        print(f"{Color.YELLOW}[!] Error enviando WoL ({mac}): {e}{Color.END}")
        return False
