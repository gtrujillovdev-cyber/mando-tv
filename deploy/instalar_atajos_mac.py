#!/usr/bin/env python3
"""Purga atajos obsoletos de Mando TV por UUID e instala los 13 atajos oficiales en macOS Shortcuts (iCloud)."""
import argparse
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata

OLD_TV_PATTERNS = [
    r"^(enciende|apaga|estado de) (todo|las teles|las dos teles|tele salon|tele cuarto|el salon|el cuarto)$",
    r"^(enciende|apaga|silencia|modo \w+|audio por barra|audio barra) .*(salon|cuarto|tele)",
    r"^(sube|baja) (el )?volumen .*(salon|cuarto)$",
    r"^(pon|busca) .+ en (el )?(salon|cuarto)$",
    r"^pausa la tele(\s+\d+)?$",
    r"^mando tv$",
]

_LINE_UUID_RE = re.compile(r"^(.*)\s+\(([0-9A-Fa-f-]{36})\)$")


def norm(s: str) -> str:
    nfkd = unicodedata.normalize("NFKD", s.strip().lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def es_atajo_viejo_mando(nombre: str, nuevos_norm: set) -> bool:
    n = norm(nombre)
    if n in nuevos_norm:
        return False
    return any(re.search(pat, n) for pat in OLD_TV_PATTERNS)


def listar_atajos_con_id() -> list:
    """Devuelve lista de tuplas (nombre, uuid) usando shortcuts list --show-identifiers."""
    res = subprocess.run(["shortcuts", "list", "--show-identifiers"], capture_output=True, text=True)
    if res.returncode != 0:
        return []
    salida = []
    for raw in res.stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _LINE_UUID_RE.match(line)
        if m:
            salida.append((m.group(1).strip(), m.group(2).upper()))
        else:
            salida.append((line, ""))
    return salida


def _esc_as(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def borrar_atajo_por_id(shortcut_id: str, nombre: str) -> bool:
    if shortcut_id:
        script = f'tell application "Shortcuts" to delete shortcut id "{_esc_as(shortcut_id)}"'
    else:
        script = f'tell application "Shortcuts" to delete shortcut "{_esc_as(nombre)}"'
    res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return res.returncode == 0


def asegurar_carpeta(nombre_carpeta: str) -> None:
    esc = _esc_as(nombre_carpeta)
    script = f'''
    tell application "Shortcuts"
        if not (exists folder "{esc}") then
            make new folder with properties {{name:"{esc}"}}
        end if
    end tell
    '''
    subprocess.run(["osascript", "-e", script], capture_output=True, text=True)


def mover_a_carpeta(shortcut_id: str, nombre_carpeta: str) -> bool:
    if not shortcut_id:
        return False
    script = f'tell application "Shortcuts" to set folder of shortcut id "{_esc_as(shortcut_id)}" to folder "{_esc_as(nombre_carpeta)}"'
    res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return res.returncode == 0


def main():
    parser = argparse.ArgumentParser(description="Purga atajos viejos por UUID e instala los 13 oficiales.")
    parser.add_argument("--no-purge-old", action="store_true", help="No borrar ni aislar atajos antiguos")
    args = parser.parse_args()

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if base_dir not in sys.path:
        sys.path.insert(0, base_dir)
    from deploy.generar_atajos_siri import ATAJO_MAESTRO, ATAJOS

    oficiales = [(ATAJO_MAESTRO[0], ATAJO_MAESTRO[1])] + [(s, n) for s, n, _ in ATAJOS]
    nuevos_norm = {norm(n) for _, n in oficiales}

    actuales = listar_atajos_con_id()
    print(f"Atajos actualmente en Mac: {len(actuales)}")

    if not args.no_purge_old:
        viejos = [(n, sid) for n, sid in actuales if es_atajo_viejo_mando(n, nuevos_norm)]
        if viejos:
            print(f"Intentando purgar {len(viejos)} atajos obsoletos por UUID...")
            for n, sid in viejos:
                borrar_atajo_por_id(sid, n)
            time.sleep(0.8)

            viejos_ids = {sid for _, sid in viejos if sid}
            restantes = [
                (n, sid)
                for n, sid in listar_atajos_con_id()
                if (sid and sid in viejos_ids) or es_atajo_viejo_mando(n, nuevos_norm)
            ]
            if restantes:
                print(f"[!] macOS restringió delete por AppleScript en {len(restantes)} atajos viejos.")
                print("    Aislándolos en carpeta «Borrar Mando TV»...")
                asegurar_carpeta("Borrar Mando TV")
                movidos = 0
                for n, sid in restantes:
                    if mover_a_carpeta(sid, "Borrar Mando TV"):
                        movidos += 1
                print(f"[✓] Movidos {movidos}/{len(restantes)} atajos obsoletos a la carpeta «Borrar Mando TV».")
            else:
                print(f"[✓] Purgados los {len(viejos)} atajos obsoletos.")

    shortcuts_dir = os.path.join(base_dir, "mando_tv", "shortcuts")
    temp_dir = "/tmp/mando_tv_import"
    os.makedirs(temp_dir, exist_ok=True)

    for i, (slug, nombre) in enumerate(oficiales, 1):
        src = os.path.join(shortcuts_dir, f"{slug}.shortcut")
        if not os.path.exists(src):
            print(f"[{i}/{len(oficiales)}] Archivo no encontrado: {src}")
            continue

        safe_name = nombre.replace("/", "-")
        dst = os.path.join(temp_dir, f"{safe_name}.shortcut")
        shutil.copyfile(src, dst)

        subprocess.run(["open", dst])
        time.sleep(0.75)

        subprocess.run(["osascript", "-e", '''
        tell application "System Events"
            tell application process "Shortcuts"
                set frontmost to true
                delay 0.35
                try
                    click button "Reemplazar" of sheet 1 of window 1
                on error
                    try
                        keystroke return
                    end try
                end try
            end tell
        end tell
        '''])
        time.sleep(0.45)
        print(f"[{i}/{len(oficiales)}] ✓ Instalado: {nombre}")

    shutil.rmtree(temp_dir, ignore_errors=True)
    time.sleep(0.6)

    asegurar_carpeta("Mando TV")
    finales = listar_atajos_con_id()
    movidos_mando = 0
    instalados_norm = set()
    for n, sid in finales:
        nn = norm(n)
        if nn in nuevos_norm:
            instalados_norm.add(nn)
            if mover_a_carpeta(sid, "Mando TV"):
                movidos_mando += 1

    print(
        f"\n✅ Oficiales presentes en Mac: {len(instalados_norm)}/{len(oficiales)} "
        f"(en carpeta «Mando TV»: {movidos_mando}, Total en Mac: {len(finales)})"
    )


if __name__ == "__main__":
    main()
