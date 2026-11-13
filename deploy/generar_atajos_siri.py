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
    # ================= TELE DEL SALÓN (LG 65" + BARRA SHARP) =================
    # Control Básico y Audio
    ("lg-on", "Enciende la tele del salón", "action=encender&target=salon"),
    ("lg-off", "Apaga la tele del salón", "action=apagar&target=salon"),
    ("lg-volup-vol", "Sube el volumen de la tele del salón", "action=vol_up&target=salon"),
    ("lg-voldown-vol", "Baja el volumen de la tele del salón", "action=vol_down&target=salon"),
    ("lg-mute", "Silencia la tele del salón", "action=silenciar&target=salon"),
    ("lg-sharp", "Audio por barra en el salón", "action=audio_sharp&target=salon"),
    ("lg-noche", "Modo noche en la tele del salón", "action=noche&target=salon"),
    ("lg-dia", "Modo día en la tele del salón", "action=dia&target=salon"),
    ("lg-cine", "Modo cine en la tele del salón", "action=cine&target=salon"),

    # Canales de Televisión (Todos se abren en Movistar Plus+)
    ("lg-antena3", "Pon Antena 3 en la tele del salón", "action=reproducir&platform=movistar&q=Antena+3&target=salon"),
    ("lg-la1", "Pon La 1 en la tele del salón", "action=reproducir&platform=movistar&q=La+1&target=salon"),
    ("lg-la2", "Pon La 2 en la tele del salón", "action=reproducir&platform=movistar&q=La+2&target=salon"),
    ("lg-cuatro", "Pon Cuatro en la tele del salón", "action=reproducir&platform=movistar&q=Cuatro&target=salon"),
    ("lg-telecinco", "Pon Telecinco en la tele del salón", "action=reproducir&platform=movistar&q=Telecinco&target=salon"),
    ("lg-lasexta", "Pon La Sexta en la tele del salón", "action=reproducir&platform=movistar&q=La+Sexta&target=salon"),
    ("lg-movistar", "Pon Movistar Plus en la tele del salón", "action=reproducir&platform=movistar&q=Movistar+Plus&target=salon"),
    ("lg-vamos", "Pon Vamos en la tele del salón", "action=reproducir&platform=movistar&q=Vamos&target=salon"),
    ("lg-laliga", "Pon LaLiga en la tele del salón", "action=reproducir&platform=movistar&q=LaLiga&target=salon"),
    ("lg-champions", "Pon la Champions en la tele del salón", "action=reproducir&platform=movistar&q=Champions&target=salon"),
    ("lg-teledeporte", "Pon Teledeporte en la tele del salón", "action=reproducir&platform=movistar&q=Teledeporte&target=salon"),

    # Apps de Streaming Salón
    ("lg-nf", "Pon Netflix en la tele del salón", "action=reproducir&platform=netflix&target=salon"),
    ("lg-yt", "Pon YouTube en la tele del salón", "action=reproducir&platform=youtube&target=salon"),
    ("lg-spotify", "Pon Spotify en la tele del salón", "action=reproducir&platform=spotify&target=salon"),
    ("lg-prime", "Pon Prime Video en la tele del salón", "action=reproducir&platform=prime&target=salon"),
    ("lg-disney", "Pon Disney en la tele del salón", "action=reproducir&platform=disney&target=salon"),
    ("lg-max", "Pon Max en la tele del salón", "action=reproducir&platform=max&target=salon"),
    ("lg-dazn", "Pon DAZN en la tele del salón", "action=reproducir&platform=dazn&target=salon"),
    ("lg-appletv", "Pon Apple TV en la tele del salón", "action=reproducir&platform=appletv&target=salon"),

    # ================= TELE DEL CUARTO (XIAOMI ANDROID TV) =================
    ("xm-on", "Enciende la tele del cuarto", "action=encender&target=cuarto"),
    ("xm-off", "Apaga la tele del cuarto", "action=apagar&target=cuarto"),
    ("xm-volup-vol", "Sube el volumen de la tele del cuarto", "action=vol_up&target=cuarto"),
    ("xm-voldown-vol", "Baja el volumen de la tele del cuarto", "action=vol_down&target=cuarto"),
    ("xm-noche", "Modo noche en la tele del cuarto", "action=noche&target=cuarto"),
    ("xm-dia", "Modo día en la tele del cuarto", "action=dia&target=cuarto"),
    # Canales de Televisión Cuarto (Todos en Movistar Plus+)
    ("xm-antena3", "Pon Antena 3 en la tele del cuarto", "action=reproducir&platform=movistar&q=Antena+3&target=cuarto"),
    ("xm-la1", "Pon La 1 en la tele del cuarto", "action=reproducir&platform=movistar&q=La+1&target=cuarto"),
    ("xm-la2", "Pon La 2 en la tele del cuarto", "action=reproducir&platform=movistar&q=La+2&target=cuarto"),
    ("xm-cuatro", "Pon Cuatro en la tele del cuarto", "action=reproducir&platform=movistar&q=Cuatro&target=cuarto"),
    ("xm-telecinco", "Pon Telecinco en la tele del cuarto", "action=reproducir&platform=movistar&q=Telecinco&target=cuarto"),
    ("xm-lasexta", "Pon La Sexta en la tele del cuarto", "action=reproducir&platform=movistar&q=La+Sexta&target=cuarto"),
    ("xm-movistar", "Pon Movistar en la tele del cuarto", "action=reproducir&platform=movistar&target=cuarto"),
    # Apps Cuarto
    ("xm-st", "Pon SmartTube en la tele del cuarto", "action=reproducir&platform=smarttube&target=cuarto"),
    ("xm-yt", "Pon YouTube en la tele del cuarto", "action=reproducir&platform=youtube&target=cuarto"),
    ("xm-nf", "Pon Netflix en la tele del cuarto", "action=reproducir&platform=netflix&target=cuarto"),
    ("xm-spotify", "Pon Spotify en la tele del cuarto", "action=reproducir&platform=spotify&target=cuarto"),
    ("xm-prime", "Pon Prime Video en la tele del cuarto", "action=reproducir&platform=prime&target=cuarto"),
    ("xm-disney", "Pon Disney en la tele del cuarto", "action=reproducir&platform=disney&target=cuarto"),
    ("xm-max", "Pon Max en la tele del cuarto", "action=reproducir&platform=max&target=cuarto"),
    ("xm-dazn", "Pon DAZN en la tele del cuarto", "action=reproducir&platform=dazn&target=cuarto"),

    # ================= GENERALES / AMBAS =================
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
                    "WFSpeakTextLanguage": "es-ES",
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
    parser.add_argument("--base-url", default=DEFAULT_BASE, help="URL base del servidor")
    parser.add_argument("--out-dir", default=DEFAULT_OUT, help="Carpeta de salida para .shortcut firmados")
    parser.add_argument("--mode", default="anyone", choices=["anyone", "people-who-know-me"], help="Modo de firma")
    parser.add_argument("--filtro", default="", help="Solo procesar atajos cuyo nombre o slug contenga este texto")
    parser.add_argument("--force", action="store_true", help="Forzar regeneración de todos los atajos existentes")
    args = parser.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    base = args.base_url.rstrip("/")

    import glob
    import time

    valid_slugs = {a[0] for a in ATAJOS} | {"master"}
    # Limpieza automática de archivos .shortcut antiguos o descartados
    for existente in glob.glob(os.path.join(args.out_dir, "*.shortcut")):
        base_name = os.path.basename(existente)
        slug_exist = base_name.replace(".shortcut", "").replace("_raw", "")
        if slug_exist not in valid_slugs:
            try:
                os.remove(existente)
                print(f"[🗑️ Eliminado antiguo] {base_name}")
            except OSError:
                pass

    seleccionados = [
        a for a in ATAJOS
        if not args.filtro or args.filtro.lower() in a[1].lower() or args.filtro.lower() in a[0].lower()
    ]
    for slug, nombre, query in seleccionados:
        signed_path = os.path.join(args.out_dir, f"{slug}.shortcut")
        raw_path = os.path.join(args.out_dir, f"{slug}_raw.shortcut")

        # Si ya existe firmado y no es --force, verificar integridad
        if not args.force and os.path.exists(signed_path) and os.path.getsize(signed_path) > 10000:
            print(f"[✓ Ya vigente] {nombre}")
            continue

        url = f"{base}/api/siri?{query}"
        with open(raw_path, "wb") as f:
            plistlib.dump(construir_plist(nombre, url), f, fmt=plistlib.FMT_BINARY)

        signed_ok = False
        for attempt in range(3):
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
            # Fallback: copiar el raw plist como .shortcut si la firma de Apple falló
            import shutil
            shutil.copyfile(raw_path, signed_path)
            print(f"[!] {nombre} -> {signed_path} (sin firma CloudKit)")
        else:
            print(f"[✓ Firmado] {nombre} -> {signed_path}")

        if os.path.exists(raw_path):
            os.remove(raw_path)
        time.sleep(0.2)


if __name__ == "__main__":
    main()
