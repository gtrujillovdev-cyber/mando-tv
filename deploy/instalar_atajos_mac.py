#!/usr/bin/env python3
"""Instala en lote todos los atajos oficiales en la app Atajos de macOS para sincronizarlos vía iCloud con el iPhone."""
import os
import shutil
import subprocess
import time
import unicodedata

def norm(s):
    return unicodedata.normalize('NFC', s.strip().lower())

def main():
    import sys
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, base_dir)
    from deploy.generar_atajos_siri import ATAJOS, ATAJOS_BUSQUEDA

    shortcuts_dir = os.path.join(base_dir, "mando_tv", "shortcuts")
    temp_dir = "/tmp/mando_tv_import"
    os.makedirs(temp_dir, exist_ok=True)

    # 1. Obtener atajos ya instalados en macOS
    res = subprocess.run(['osascript', '-e', 'tell application "Shortcuts" to get name of every shortcut'], capture_output=True, text=True)
    actuales = {norm(s) for s in res.stdout.strip().split(',') if s.strip()}

    # Siempre instala todos para actualizar URLs aunque el nombre ya exista
    pendientes = [(slug, nombre) for slug, nombre, _ in ATAJOS] + [(slug, nombre) for slug, nombre, _, _ in ATAJOS_BUSQUEDA]
    print(f"Total catálogo: {len(ATAJOS)} | Ya en Mac: {len(actuales)} | Instalando/actualizando: {len(pendientes)}")

    # 2. Instalar/reemplazar cada atajo
    for i, (slug, nombre) in enumerate(pendientes, 1):
        src = os.path.join(shortcuts_dir, f"{slug}.shortcut")
        if not os.path.exists(src):
            print(f"[{i}/{len(pendientes)}] Archivo no encontrado: {src}")
            continue

        safe_name = nombre.replace("/", "-")
        dst = os.path.join(temp_dir, f"{safe_name}.shortcut")
        shutil.copyfile(src, dst)

        # Abrir el atajo con la app Atajos
        subprocess.run(['open', dst])
        time.sleep(0.7)

        # Confirmar el diálogo: si hay "Reemplazar" (atajo ya existe) lo pulsa; si no, pulsa Return (Añadir)
        subprocess.run(['osascript', '-e', '''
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
        time.sleep(0.4)
        print(f"[{i}/{len(pendientes)}] ✓ Instalado en Mac: {nombre}")

    # Limpiar temporales
    shutil.rmtree(temp_dir, ignore_errors=True)
    print("\n✅ ¡Todos los atajos se han instalado en la app Atajos de tu Mac!")
    print("iCloud los está sincronizando automáticamente a tu iPhone.")

if __name__ == "__main__":
    main()
