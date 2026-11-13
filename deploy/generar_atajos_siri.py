#!/usr/bin/env python3
"""Genera y firma atajos de Apple Siri (.shortcut) para Mando TV."""
import argparse
import os
import plistlib
import subprocess
import time
import uuid

DEFAULT_BASE = os.environ.get("MANDO_URL", "http://mac-pro-2014.local:8899")
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(ROOT_DIR, "mando_tv", "shortcuts")

# (slug, nombre_siri, query_string)
ATAJOS = [
    # Tele del salón (LG)
    ("lg-on", "Enciende la tele del salón", "action=encender&target=salon"),
    ("lg-off", "Apaga la tele del salón", "action=apagar&target=salon"),
    ("lg-volup", "Sube la tele del salón", "action=vol_up&target=salon"),
    ("lg-voldown", "Baja la tele del salón", "action=vol_down&target=salon"),
    ("lg-noche", "Modo noche en el salón", "action=noche&target=salon"),
    ("lg-dia", "Modo día en el salón", "action=dia&target=salon"),
    ("lg-cine", "Modo cine en el salón", "action=cine&target=salon"),
    ("lg-nf", "Pon Netflix en el salón", "action=reproducir&platform=netflix&target=salon"),
    ("lg-yt", "Pon YouTube en el salón", "action=reproducir&platform=youtube&target=salon"),
    ("lg-sharp", "Audio por barra en el salón", "action=audio_sharp&target=salon"),
    # Tele del cuarto (Xiaomi)
    ("xm-on", "Enciende la tele del cuarto", "action=encender&target=cuarto"),
    ("xm-off", "Apaga la tele del cuarto", "action=apagar&target=cuarto"),
    ("xm-volup", "Sube la tele del cuarto", "action=vol_up&target=cuarto"),
    ("xm-voldown", "Baja la tele del cuarto", "action=vol_down&target=cuarto"),
    ("xm-noche", "Modo noche en el cuarto", "action=noche&target=cuarto"),
    ("xm-dia", "Modo día en el cuarto", "action=dia&target=cuarto"),
    ("xm-st", "Pon YouTube en el cuarto", "action=reproducir&platform=smarttube&target=cuarto"),
    ("xm-nf", "Pon Netflix en el cuarto", "action=reproducir&platform=netflix&target=cuarto"),
    # Generales / Ambas
    ("ambas-on", "Enciende las teles", "action=encender&target=ambas"),
    ("ambas-off", "Apaga las teles", "action=apagar&target=ambas"),
    ("ambas-pausa", "Pausa la tele", "action=pausa&target=ambas"),
    ("ambas-status", "Estado de las teles", "action=status"),
]


def construir_plist(nombre: str, url: str) -> dict:
    uid = str(uuid.uuid4()).upper()
    return {
        "WFWorkflowActions": [
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
                "WFWorkflowActionParameters": {
                    "UUID": uid,
                    "WFURL": url,
                    "WFHTTPMethod": "GET",
                },
            },
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
                "WFWorkflowActionParameters": {
                    "WFText": {
                        "Value": {
                            "attachmentsByRange": {
                                "{0, 1}": {
                                    "OutputName": "Contents of URL",
                                    "OutputUUID": uid,
                                    "Type": "ActionOutput",
                                }
                            },
                            "string": "\ufffc",
                        },
                        "WFSerializationType": "WFTextTokenString",
                    }
                },
            },
        ],
        "WFWorkflowClientVersion": "1300.0.0.0",
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowIcon": {"WFWorkflowIconGlyphNumber": 59511, "WFWorkflowIconStartColor": 4274264319},
        "WFWorkflowImportQuestions": [],
        "WFWorkflowInputContentItemClasses": [],
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowName": nombre,
        "WFWorkflowOutputContentItemClasses": [],
        "WFWorkflowTypes": ["NCWidget", "WatchKit"],
    }


def main():
    parser = argparse.ArgumentParser(description="Genera y firma atajos Siri para Mando TV.")
    parser.add_argument("--base-url", default=DEFAULT_BASE, help="URL base del servidor (ej. http://192.168.1.193:8899)")
    parser.add_argument("--out-dir", default=DEFAULT_OUT, help="Carpeta de salida para .shortcut firmados")
    parser.add_argument("--mode", default="anyone", choices=["anyone", "people-who-know-me"], help="Modo de firma")
    parser.add_argument("--importar", action="store_true", help="Importar cada atajo en la app Atajos de macOS")
    parser.add_argument("--filtro", default="", help="Solo procesar atajos cuyo nombre o slug contenga este texto")
    args = parser.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    base = args.base_url.rstrip("/")

    seleccionados = [
        a for a in ATAJOS
        if not args.filtro or args.filtro.lower() in a[1].lower() or args.filtro.lower() in a[0].lower()
    ]
    for slug, nombre, query in seleccionados:
        url = f"{base}/api/siri?{query}"
        raw_path = os.path.join(args.out_dir, f"{slug}_raw.shortcut")
        signed_path = os.path.join(args.out_dir, f"{slug}.shortcut")
        with open(raw_path, "wb") as f:
            plistlib.dump(construir_plist(nombre, url), f, fmt=plistlib.FMT_BINARY)
        subprocess.run(
            ["shortcuts", "sign", "--mode", args.mode, "--input", raw_path, "--output", signed_path],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        os.remove(raw_path)
        print(f"[✓] {nombre} -> {signed_path}")
        if args.importar:
            import shutil, tempfile
            tmp_named = os.path.join(tempfile.gettempdir(), f"{nombre}.shortcut")
            shutil.copy2(signed_path, tmp_named)
            subprocess.run(["open", tmp_named], check=True)
            time.sleep(1.2)
            subprocess.run(
                ["osascript", "-e", 'tell application "System Events" to tell process "Shortcuts" to click button 2 of scroll area 1 of group 1 of window 1'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            time.sleep(0.8)
            subprocess.run(
                ["osascript", "-e", 'tell application "System Events" to tell process "Shortcuts" to click button "Reemplazar" of sheet 1 of window 1'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            time.sleep(0.4)
            try:
                os.remove(tmp_named)
            except OSError:
                pass


if __name__ == "__main__":
    main()
