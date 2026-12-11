#!/usr/bin/env python3
"""Genera y firma los 13 atajos oficiales de Apple Siri (.shortcut) para Mando TV."""
import argparse
import glob
import os
import plistlib
import shutil
import subprocess
import time
import uuid

DEFAULT_BASE = os.environ.get("MANDO_URL", "http://100.108.212.124:8899")
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(ROOT_DIR, "mando_tv", "shortcuts")

# Atajo maestro universal con lenguaje natural (/api/siri/nl?text=...)
ATAJO_MAESTRO = (
    "mando-tele",
    "Mando Tele",
    "text=",
    "¿Qué quieres en la tele?",
)

# 12 atajos directos con prefijo único "Mando" para evitar secuestro de HomeKit / Siri nativo
ATAJOS = [
    ("lg-on", "Mando salón", "action=encender&target=lg"),
    ("lg-off", "Mando apaga salón", "action=apagar&target=lg"),
    ("xm-on", "Mando cuarto", "action=encender&target=xiaomi"),
    ("xm-off", "Mando apaga cuarto", "action=apagar&target=xiaomi"),
    ("ambas-off", "Mando apaga todo", "action=apagar&target=ambas"),
    ("lg-noche", "Mando noche salón", "action=noche&target=lg"),
    ("xm-noche", "Mando noche cuarto", "action=noche&target=xiaomi"),
    ("lg-sharp", "Mando barra", "action=audio_sharp&target=lg"),
    ("lg-volup", "Mando sube volumen", "action=vol_up&target=lg"),
    ("lg-voldown", "Mando baja volumen", "action=vol_down&target=lg"),
    ("ambas-pausa", "Mando pausa", "action=pausa&target=ambas"),
    ("ambas-status", "Mando estado", "action=status"),
]


def _output_action(uid_url: str) -> dict:
    """Devuelve el resultado de la URL a Siri y lo muestra en pantalla al tocar manualmente."""
    output_token = {
        "Value": {
            "attachmentsByRange": {
                "{0, 1}": {
                    "OutputName": "Contents of URL",
                    "OutputUUID": uid_url,
                    "Type": "ActionOutput",
                }
            },
            "string": "\ufffc",
        },
        "WFSerializationType": "WFTextTokenString",
    }
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.output",
        "WFWorkflowActionParameters": {
            "WFNoOutputSurfaceBehavior": "Respond",
            "WFOutput": output_token,
            "WFResponse": output_token,
        },
    }


def construir_plist_maestro(nombre: str, base_url_sin_text: str, prompt: str) -> dict:
    """Plist Ask-for-Input -> URL Encode -> Download URL -> Output para Siri."""
    uid_ask = str(uuid.uuid4()).upper()
    uid_enc = str(uuid.uuid4()).upper()
    uid_url = str(uuid.uuid4()).upper()
    pos = len(base_url_sin_text)
    full_url_string = base_url_sin_text + "\ufffc"
    return {
        "WFWorkflowActions": [
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.ask",
                "WFWorkflowActionParameters": {
                    "UUID": uid_ask,
                    "WFAskActionPrompt": prompt,
                    "WFInputType": "Text",
                },
            },
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.urlencode",
                "WFWorkflowActionParameters": {
                    "UUID": uid_enc,
                    "WFEncodeMode": "Encode",
                    "WFInput": {
                        "Value": {
                            "attachmentsByRange": {
                                "{0, 1}": {
                                    "OutputName": "Provided Input",
                                    "OutputUUID": uid_ask,
                                    "Type": "ActionOutput",
                                }
                            },
                            "string": "\ufffc",
                        },
                        "WFSerializationType": "WFTextTokenString",
                    },
                },
            },
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
                "WFWorkflowActionParameters": {
                    "UUID": uid_url,
                    "WFURL": {
                        "Value": {
                            "attachmentsByRange": {
                                f"{{{pos}, 1}}": {
                                    "OutputName": "URL Encoded Text",
                                    "OutputUUID": uid_enc,
                                    "Type": "ActionOutput",
                                }
                            },
                            "string": full_url_string,
                        },
                        "WFSerializationType": "WFTextTokenString",
                    },
                    "WFHTTPMethod": "GET",
                },
            },
            _output_action(uid_url),
        ],
        "WFWorkflowClientVersion": "2605.0.5",
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowIcon": {"WFWorkflowIconGlyphNumber": 59511, "WFWorkflowIconStartColor": 4274264319},
        "WFWorkflowImportQuestions": [],
        "WFWorkflowInputContentItemClasses": [],
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowName": nombre,
        "WFWorkflowOutputContentItemClasses": ["WFStringContentItem"],
        "WFWorkflowTypes": [],
    }


def construir_plist(nombre: str, url: str) -> dict:
    """Plist directo: Download URL -> Output para Siri."""
    uid_url = str(uuid.uuid4()).upper()
    return {
        "WFWorkflowActions": [
            {
                "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
                "WFWorkflowActionParameters": {
                    "UUID": uid_url,
                    "WFURL": url,
                    "WFHTTPMethod": "GET",
                },
            },
            _output_action(uid_url),
        ],
        "WFWorkflowClientVersion": "2605.0.5",
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowIcon": {"WFWorkflowIconGlyphNumber": 59511, "WFWorkflowIconStartColor": 4274264319},
        "WFWorkflowImportQuestions": [],
        "WFWorkflowInputContentItemClasses": [],
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowName": nombre,
        "WFWorkflowOutputContentItemClasses": ["WFStringContentItem"],
        "WFWorkflowTypes": [],
    }


def main():
    parser = argparse.ArgumentParser(description="Genera y firma los 13 atajos Siri para Mando TV.")
    parser.add_argument("--base-url", default=DEFAULT_BASE, help="URL base del servidor")
    parser.add_argument("--out-dir", default=DEFAULT_OUT, help="Carpeta de salida para .shortcut firmados")
    parser.add_argument("--mode", default="anyone", choices=["anyone", "people-who-know-me"], help="Modo de firma")
    parser.add_argument("--filtro", default="", help="Solo procesar atajos cuyo nombre o slug contenga este texto")
    parser.add_argument("--force", action="store_true", help="Forzar regeneración de todos los atajos existentes")
    args = parser.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    base = args.base_url.rstrip("/")

    valid_slugs = {ATAJO_MAESTRO[0]} | {a[0] for a in ATAJOS}
    for existente in glob.glob(os.path.join(args.out_dir, "*.shortcut")):
        base_name = os.path.basename(existente)
        slug_exist = base_name.replace(".shortcut", "").replace("_raw", "")
        if slug_exist not in valid_slugs or "_raw.shortcut" in base_name:
            try:
                os.remove(existente)
                print(f"[🗑️ Eliminado obsoleto] {base_name}")
            except OSError:
                pass

    def firmar_y_guardar(slug: str, nombre: str, plist_data: dict):
        signed_path = os.path.join(args.out_dir, f"{slug}.shortcut")
        raw_path = os.path.join(args.out_dir, f"{slug}_raw.shortcut")

        if not args.force and os.path.exists(signed_path) and os.path.getsize(signed_path) > 10000:
            print(f"[✓ Ya vigente] {nombre}")
            return

        with open(raw_path, "wb") as f:
            plistlib.dump(plist_data, f, fmt=plistlib.FMT_BINARY)

        signed_ok = False
        for _ in range(3):
            try:
                subprocess.run(
                    ["shortcuts", "sign", "--mode", args.mode, "--input", raw_path, "--output", signed_path],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                signed_ok = True
                break
            except subprocess.CalledProcessError:
                time.sleep(1.0)

        if not signed_ok:
            shutil.copyfile(raw_path, signed_path)
            print(f"[!] {nombre} -> {signed_path} (sin firma CloudKit)")
        else:
            print(f"[✓ Firmado] {nombre} -> {signed_path}")

        if os.path.exists(raw_path):
            os.remove(raw_path)
        time.sleep(0.15)

    # 1. Atajo maestro universal
    slug_m, nombre_m, qbase_m, prompt_m = ATAJO_MAESTRO
    if not args.filtro or args.filtro.lower() in nombre_m.lower() or args.filtro.lower() in slug_m.lower():
        base_url_nl = f"{base}/api/siri/nl?{qbase_m}"
        firmar_y_guardar(slug_m, nombre_m, construir_plist_maestro(nombre_m, base_url_nl, prompt_m))

    # 2. 12 atajos directos
    seleccionados = [
        a for a in ATAJOS
        if not args.filtro or args.filtro.lower() in a[1].lower() or args.filtro.lower() in a[0].lower()
    ]
    for slug, nombre, query in seleccionados:
        url = f"{base}/api/siri?{query}"
        firmar_y_guardar(slug, nombre, construir_plist(nombre, url))


if __name__ == "__main__":
    main()
