"""Parser determinista de lenguaje natural en español para Siri."""
import re
import unicodedata
from typing import Dict, List, Optional, Tuple
from . import streaming

_PLATFORM_ALIASES: List[Tuple[str, str]] = [
    ("movistar plus+", "movistar"),
    ("movistar plus", "movistar"),
    ("movistar+", "movistar"),
    ("prime video", "prime"),
    ("disney plus", "disney"),
    ("disney+", "disney"),
    ("apple tv+", "appletv"),
    ("apple tv", "appletv"),
    ("rakuten tv", "rakuten"),
    ("rtve play", "rtve"),
    ("hbo max", "max"),
    ("smarttube", "smarttube"),
    ("atresplayer", "atresplayer"),
    ("movistar", "movistar"),
    ("netflix", "netflix"),
    ("youtube", "youtube"),
    ("stremio", "stremio"),
    ("spotify", "spotify"),
    ("appletv", "appletv"),
    ("rakuten", "rakuten"),
    ("amazon", "prime"),
    ("disney", "disney"),
    ("twitch", "twitch"),
    ("prime", "prime"),
    ("mitele", "mitele"),
    ("dazn", "dazn"),
    ("rtve", "rtve"),
    ("hbo", "max"),
    ("max", "max"),
]

_PRETTY_CHANNELS: Dict[str, str] = {
    "1": "La 1",
    "2": "La 2",
    "3": "Antena 3",
    "4": "Cuatro",
    "5": "Telecinco",
    "6": "La Sexta",
    "7": "Movistar Plus",
    "8": "Vamos",
    "52": "LaLiga",
    "53": "DAZN LaLiga",
    "56": "Champions",
    "64": "Teledeporte",
    "67": "Real Madrid TV",
    "68": "Gol Play",
}


def _norm(texto: str) -> str:
    s = unicodedata.normalize("NFKD", (texto or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^\w\s+]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _detectar_target(norm: str) -> Tuple[str, bool]:
    if re.search(r"\b(ambas|las dos|dos teles|todas|las teles|las televisiones|todo)\b", norm):
        return "ambas", True
    if re.search(r"\b(cuarto|habitacion|dormitorio|xiaomi)\b", norm):
        return "xiaomi", True
    if re.search(r"\b(salon|lg|comedor|grande)\b", norm):
        return "lg", True
    return "lg", False


def _detectar_plataforma(norm: str) -> Optional[Tuple[str, str]]:
    for alias, key in _PLATFORM_ALIASES:
        pat = r"(?:^|\s)" + re.escape(alias) + r"(?:$|\s)"
        if re.search(pat, norm):
            return alias, key
    return None


def _limpiar_query(norm: str, alias_plat: Optional[str] = None) -> str:
    q = " " + norm + " "
    if alias_plat:
        q = re.sub(r"\s+(?:en|de|por)?\s*" + re.escape(alias_plat) + r"(?=\s)", " ", q)
    # Quitar referencias de habitación / dispositivo
    room_pats = [
        r"\s+(?:en|de|del)\s+(?:el\s+|la\s+)?(?:tele|television|tv)\s+(?:del\s+)?(?:salon|cuarto|comedor)\b",
        r"\s+(?:en|de|del)\s+(?:el\s+|la\s+)?(?:habitacion|dormitorio|salon|cuarto|lg|xiaomi)\b",
        r"\s+(?:en\s+)?(?:ambas|las\s+dos)\s+(?:teles|televisiones)\b",
        r"\b(?:tele|television|tv|salon|cuarto|habitacion|dormitorio|xiaomi|lg)\b",
    ]
    for rp in room_pats:
        q = re.sub(rp, " ", q)

    q = re.sub(r"\s+", " ", q).strip()
    # Quitar verbos iniciales
    q = re.sub(
        r"^(?:oye siri\s+)?(?:quiero ver|ponme|pon|abre|abrir|busca|buscar|ver|reproduce|reproducir|escucha|escuchar|poner|mira)\b\s*",
        "",
        q,
    ).strip()
    q = re.sub(r"^(?:en|el|la|los|las|de|del)\b\s*", "", q).strip()
    q = re.sub(r"\s+(?:en|de|del|la|el)$", "", q).strip()
    return q


def _detectar_canal_movistar(norm: str) -> Optional[str]:
    limpio = _limpiar_query(norm)
    canales_norm: List[Tuple[str, str]] = []
    for k, dial in streaming.DIALES_MOVISTAR.items():
        kn = _norm(k)
        # Evitar coincidir con dígitos sueltos ("1", "5") salvo prefijo canal/dial/la
        if kn.isdigit():
            continue
        canales_norm.append((kn, dial))
    canales_norm.sort(key=lambda x: len(x[0]), reverse=True)

    for kn, dial in canales_norm:
        if re.search(r"(?:^|\s)" + re.escape(kn) + r"(?:$|\s)", limpio) or re.search(r"(?:^|\s)" + re.escape(kn) + r"(?:$|\s)", norm):
            return _PRETTY_CHANNELS.get(dial, kn.title())

    m_dial = re.search(r"\b(?:canal|dial)\s+(\d{1,3})\b", norm)
    if m_dial:
        d = m_dial.group(1)
        if d in streaming._DIALES_VALIDOS:
            return _PRETTY_CHANNELS.get(d, d)
    return None


def parsear_frase_siri(texto: str) -> Dict[str, str]:
    """Convierte una frase en español natural en parámetros estructurados para /api/siri."""
    norm = _norm(texto)
    if not norm:
        return {"action": "status", "target": "ambas", "platform": "", "q": "", "val": ""}

    target, target_explicit = _detectar_target(norm)
    plat_match = _detectar_plataforma(norm)

    # 1. Estado
    if re.search(r"\b(estado|como estan|esta encendida|estan encendidas)\b", norm):
        return {"action": "status", "target": target if target_explicit else "ambas", "platform": "", "q": "", "val": ""}

    # 2. Salida de audio y Solo Audio (exclusivos LG)
    if re.search(r"\b(barra|sharp|arc)\b", norm):
        return {"action": "audio_sharp", "target": "lg", "platform": "", "q": "", "val": ""}
    if re.search(r"\b(altavoz|altavoces)\b", norm):
        return {"action": "audio_tv", "target": "lg", "platform": "", "q": "", "val": ""}
    if re.search(r"\b(solo audio|sin pantalla|apaga la pantalla|apaga pantalla)\b", norm):
        return {"action": "solo_audio", "target": "lg", "platform": "", "q": "", "val": ""}

    # 3. Cancelar temporizador
    if re.search(r"\b(cancela|cancelar|quita|quitar|desactiva|desactivar|anula)\b.*\b(temporizador|timer|apagado|sueno)\b", norm):
        return {"action": "cancelar_timer", "target": target if target_explicit else "ambas", "platform": "", "q": "", "val": ""}

    # 4. Modos de imagen y sueño
    if re.search(r"\bmodo\s+noche\b", norm) or (re.search(r"\bnoche\b", norm) and not plat_match):
        val = "90"
        if re.search(r"\bsin\s+(?:temporizador|timer)\b", norm):
            val = "0"
        else:
            m_min = re.search(r"(\d{1,3})\s*(?:min|minutos?)\b", norm)
            m_hr = re.search(r"(\d{1,2})\s*(?:h|horas?)\b", norm)
            if m_min:
                val = str(max(0, min(360, int(m_min.group(1)))))
            elif m_hr:
                val = str(max(5, min(360, int(m_hr.group(1)) * 60)))
        return {"action": "noche", "target": target if target_explicit else "lg", "platform": "", "q": "", "val": val}

    if re.search(r"\bmodo\s+dia\b|\bbrillo\s*(?:al\s+maximo|100)\b", norm) or norm == "dia":
        return {"action": "dia", "target": target if target_explicit else "lg", "platform": "", "q": "", "val": ""}
    if re.search(r"\bmodo\s+cine\b|\bfilmmaker\b", norm):
        return {"action": "cine", "target": target if target_explicit else "lg", "platform": "", "q": "", "val": ""}
    if re.search(r"\bmodo\s+juego\b|\bgaming\b", norm):
        return {"action": "juego", "target": target if target_explicit else "lg", "platform": "", "q": "", "val": ""}
    if re.search(r"\b(modo\s+descanso|descanso visual|confort ocular)\b", norm):
        return {"action": "descanso", "target": target if target_explicit else "lg", "platform": "", "q": "", "val": ""}

    # 5. Volumen y mute
    if re.search(r"\b(silencia|silenciar|mute|sin sonido|quita el sonido)\b", norm):
        return {"action": "silenciar", "target": target if target_explicit else "lg", "platform": "", "q": "", "val": ""}

    m_vol_num = re.search(r"\bvolumen\b[^\d]{0,12}(\d{1,3})\b", norm)
    if m_vol_num:
        v = max(0, min(100, int(m_vol_num.group(1))))
        return {"action": "volumen", "target": target if target_explicit else "lg", "platform": "", "q": "", "val": str(v)}

    if re.search(r"\b(sube|subir)\b", norm) and re.search(r"\b(volumen|sonido|tele)\b", norm):
        return {"action": "vol_up", "target": target if target_explicit else "lg", "platform": "", "q": "", "val": ""}
    if re.search(r"\b(baja|bajar)\b", norm) and re.search(r"\b(volumen|sonido|tele)\b", norm):
        return {"action": "vol_down", "target": target if target_explicit else "lg", "platform": "", "q": "", "val": ""}

    # 6. Reproducción
    if re.search(r"\b(retrocede|retroceder|rebobina|rebobinar)\b", norm):
        return {"action": "retroceder", "target": target if target_explicit else "lg", "platform": "", "q": "", "val": ""}
    if re.search(r"\b(adelanta|adelantar|avanza|avanzar)\b", norm):
        return {"action": "adelantar", "target": target if target_explicit else "lg", "platform": "", "q": "", "val": ""}
    if re.search(r"\b(pausa|pausar|play|reanuda|reanudar)\b", norm) and not plat_match:
        return {"action": "pausa", "target": target if target_explicit else "ambas", "platform": "", "q": "", "val": ""}

    # 7. Encender / Apagar
    if re.search(r"\b(enciende|encender|prende|prender|despierta|despertar)\b", norm):
        return {"action": "encender", "target": target if target_explicit else "ambas", "platform": "", "q": "", "val": ""}
    if re.search(r"\b(apaga|apagar|suspende|suspender)\b", norm):
        return {"action": "apagar", "target": target if target_explicit else "ambas", "platform": "", "q": "", "val": ""}

    # 8. Plataforma explícita (+ búsqueda)
    if plat_match:
        alias, plat_key = plat_match
        q = _limpiar_query(norm, alias_plat=alias)
        tgt = target
        if not target_explicit:
            tgt = "xiaomi" if plat_key == "smarttube" else "lg"
        return {"action": "reproducir", "target": tgt, "platform": plat_key, "q": q, "val": ""}

    # 9. Canal TV en Movistar Plus+
    canal = _detectar_canal_movistar(norm)
    if canal:
        return {"action": "reproducir", "target": target if target_explicit else "lg", "platform": "movistar", "q": canal, "val": ""}

    # 10. Búsqueda libre fallback en YouTube / SmartTube
    q_libre = _limpiar_query(norm)
    if q_libre:
        plat_default = "smarttube" if target == "xiaomi" else "youtube"
        return {"action": "reproducir", "target": target if target_explicit else "lg", "platform": plat_default, "q": q_libre, "val": ""}

    return {"action": "status", "target": "ambas", "platform": "", "q": "", "val": ""}
