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
    # Tele del salón (LG) - Frases naturales exactas
    ("lg-on", "Enciende la tele del salón", "action=encender&target=salon"),
    ("lg-off", "Apaga la tele del salón", "action=apagar&target=salon"),
    ("lg-voldown-vol", "Baja el volumen de la tele del salón", "action=vol_down&target=salon"),
    ("lg-volup-vol", "Sube el volumen de la tele del salón", "action=vol_up&target=salon"),
    ("lg-voldown", "Baja la tele del salón", "action=vol_down&target=salon"),
    ("lg-volup", "Sube la tele del salón", "action=vol_up&target=salon"),
    ("lg-antena3-movistar", "Pon Antena 3 en Movistar en la tele del salón", "action=reproducir&platform=movistar&q=Antena+3&target=salon"),
    ("lg-antena3", "Pon Antena 3 en la tele del salón", "action=reproducir&platform=movistar&q=Antena+3&target=salon"),
    ("lg-noche", "Modo noche en el salón", "action=noche&target=salon"),
    ("lg-dia", "Modo día en el salón", "action=dia&target=salon"),
    ("lg-cine", "Modo cine en el salón", "action=cine&target=salon"),
    ("lg-nf", "Pon Netflix en el salón", "action=reproducir&platform=netflix&target=salon"),
    ("lg-yt", "Pon YouTube en el salón", "action=reproducir&platform=youtube&target=salon"),
    ("lg-sharp", "Audio por barra en el salón", "action=audio_sharp&target=salon"),
    # Tele del cuarto (Xiaomi) - Frases naturales exactas
    ("xm-on", "Enciende la tele del cuarto", "action=encender&target=cuarto"),
    ("xm-off", "Apaga la tele del cuarto", "action=apagar&target=cuarto"),
    ("xm-voldown-vol", "Baja el volumen de la tele del cuarto", "action=vol_down&target=cuarto"),
    ("xm-volup-vol", "Sube el volumen de la tele del cuarto", "action=vol_up&target=cuarto"),
    ("xm-voldown", "Baja la tele del cuarto", "action=vol_down&target=cuarto"),
    ("xm-volup", "Sube la tele del cuarto", "action=vol_up&target=cuarto"),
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


def construir_plist_maestro(base_url: str) -> dict:
    uid_dict = str(uuid.uuid4()).upper()
    uid_choose = str(uuid.uuid4()).upper()
    uid_val = str(uuid.uuid4()).upper()
    uid_url = str(uuid.uuid4()).upper()
    uid_down = str(uuid.uuid4()).upper()
    uid_speak = str(uuid.uuid4()).upper()

    dict_items = []
    for slug, nombre, query in ATAJOS:
        if "on" in slug:
            emoji = "⚡"
        elif "off" in slug:
            emoji = "⏻"
        elif "volup" in slug:
            emoji = "🔊"
        elif "voldown" in slug:
            emoji = "🔉"
        elif "nf" in slug:
            emoji = "🍿"
        elif "yt" in slug or "st" in slug:
            emoji = "📺"
        elif "sharp" in slug:
            emoji = "🔈"
        elif "noche" in slug:
            emoji = "🌙"
        elif "status" in slug:
            emoji = "📊"
        else:
            emoji = "▶️"
        etiqueta = f"{emoji} {nombre}"
        dict_items.append({
            "WFItemType": 0,
            "WFKey": {"Value": {"string": etiqueta}, "WFSerializationType": "WFTextTokenString"},
            "WFValue": {"Value": {"string": query}, "WFSerializationType": "WFTextTokenString"},
        })

    prefix = f"{base_url}/api/siri?"
    return {
        "WFWorkflowActions": [
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.dictionary",
                "WFWorkflowActionParameters": {
                    "UUID": uid_dict,
                    "WFItems": {"Value": {"WFDictionaryFieldValueItems": dict_items}, "WFSerializationType": "WFDictionaryFieldValue"},
                },
            },
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.choosefromlist",
                "WFWorkflowActionParameters": {
                    "UUID": uid_choose,
                    "WFChooseFromListActionPrompt": "¿Qué quieres hacer con la tele?",
                    "WFInput": {"Value": {"OutputUUID": uid_dict, "Type": "ActionOutput"}, "WFSerializationType": "WFTextTokenAttachment"},
                },
            },
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
                "WFWorkflowActionParameters": {
                    "UUID": uid_val,
                    "WFDictionaryKey": {"Value": {"OutputUUID": uid_choose, "Type": "ActionOutput"}, "WFSerializationType": "WFTextTokenAttachment"},
                    "WFInput": {"Value": {"OutputUUID": uid_dict, "Type": "ActionOutput"}, "WFSerializationType": "WFTextTokenAttachment"},
                },
            },
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.url",
                "WFWorkflowActionParameters": {
                    "UUID": uid_url,
                    "WFURLActionURL": {
                        "Value": {
                            "string": f"{prefix}\uFFFC",
                            "attachmentsByRange": {
                                f"{{{len(prefix)}, 1}}": {"OutputUUID": uid_val, "Type": "ActionOutput"}
                            },
                        },
                        "WFSerializationType": "WFTextTokenString",
                    },
                },
            },
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
                "WFWorkflowActionParameters": {
                    "UUID": uid_down,
                    "WFHTTPMethod": "GET",
                    "WFURL": {"Value": {"OutputUUID": uid_url, "Type": "ActionOutput"}, "WFSerializationType": "WFTextTokenAttachment"},
                },
            },
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
                "WFWorkflowActionParameters": {
                    "UUID": uid_speak,
                    "WFSpeakTextLanguage": "es-ES",
                    "WFText": {"Value": {"OutputUUID": uid_down, "Type": "ActionOutput"}, "WFSerializationType": "WFTextTokenAttachment"},
                },
            },
        ],
        "WFWorkflowClientVersion": "900",
        "WFWorkflowIcon": {
            "WFWorkflowIconGlyphNumber": 59748,
            "WFWorkflowIconStartColor": 431817727,
        },
        "WFWorkflowImportQuestions": [],
        "WFWorkflowInputContentItemClasses": [],
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowName": "Mando TV",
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

    # Generar y firmar el Atajo Maestro "Mando TV" (todo-en-uno)
    if not args.filtro or "master" in args.filtro.lower() or "mando" in args.filtro.lower():
        raw_master = os.path.join(args.out_dir, "master_raw.shortcut")
        signed_master = os.path.join(args.out_dir, "master.shortcut")
        with open(raw_master, "wb") as f:
            plistlib.dump(construir_plist_maestro(base), f, fmt=plistlib.FMT_BINARY)
        subprocess.run(
            ["shortcuts", "sign", "--mode", args.mode, "--input", raw_master, "--output", signed_master],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        os.remove(raw_master)
        print(f"[⭐] Atajo Maestro -> {signed_master}")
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
