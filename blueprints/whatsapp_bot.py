import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.request
from flask import Blueprint, jsonify, request, send_file
from werkzeug.utils import secure_filename

from nube_core import (
    ARCHIVOS_NUBE_DIR,
    EXTENSIONES_PERMITIDAS,
    NUBE_DB_LOCK,
    _evaluar_vigencia_punto,
    _normalizar_heic_a_jpg,
    _obtener_cfg_maestro,
    get_nube_db,
)

whatsapp_bp = Blueprint("whatsapp_bp", __name__)
_WA_LOTE_TIMERS = {}
_WA_LOTE_LOCK = threading.Lock()

_MIME_EXT = {
    "application/pdf": ".pdf",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "text/plain": ".txt",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}


def _enviar_whatsapp_texto(token_wa: str, phone_id: str, to_num: str, texto: str) -> None:
    if not token_wa or not phone_id or not to_num:
        return
    try:
        req = urllib.request.Request(
            f"https://graph.facebook.com/v20.0/{phone_id}/messages",
            data=json.dumps({
                "messaging_product": "whatsapp",
                "to": to_num,
                "type": "text",
                "text": {"body": texto},
            }).encode("utf-8"),
            headers={"Authorization": f"Bearer {token_wa}", "Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=8)
    except Exception:
        pass


def _descargar_media_whatsapp(token_wa: str, media_id: str) -> tuple[bytes | None, str]:
    try:
        req_meta = urllib.request.Request(
            f"https://graph.facebook.com/v20.0/{media_id}",
            headers={"Authorization": f"Bearer {token_wa}"},
        )
        with urllib.request.urlopen(req_meta, timeout=8) as r:
            meta = json.loads(r.read().decode("utf-8") or "{}")
        url_dl = meta.get("url") or ""
        mime = (meta.get("mime_type") or "").split(";")[0].strip().lower()
        if not url_dl:
            return None, mime
        req_bin = urllib.request.Request(url_dl, headers={"Authorization": f"Bearer {token_wa}"})
        with urllib.request.urlopen(req_bin, timeout=20) as rb:
            return rb.read(), mime
    except Exception:
        return None, ""


@whatsapp_bp.route("/api/whatsapp/media/<token>")
def api_whatsapp_media(token: str):
    tok = (token or "").strip()
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            row = conn.execute(
                "SELECT archivo_ruta, archivo_nombre, expira_ts FROM whatsapp_media_temp WHERE token = ?",
                (tok,),
            ).fetchone()
        finally:
            conn.close()
    if not row or float(row["expira_ts"] or 0.0) < time.time():
        return jsonify({"ok": False, "error": "Enlace expirado."}), 410
    ruta = row["archivo_ruta"]
    if not ruta or not os.path.exists(ruta):
        return jsonify({"ok": False, "error": "Archivo no disponible."}), 404
    return send_file(ruta, download_name=row["archivo_nombre"] or "foto.jpg")


@whatsapp_bp.route("/api/whatsapp/webhook", methods=["GET", "POST"])
def api_whatsapp_webhook():
    if request.method == "GET":
        mode = request.args.get("hub.mode") or ""
        token_v = request.args.get("hub.verify_token") or ""
        challenge = request.args.get("hub.challenge") or ""
        with NUBE_DB_LOCK:
            conn = get_nube_db()
            try:
                esperado = (_obtener_cfg_maestro(conn, "whatsapp_verify_token") or "").strip()
            finally:
                conn.close()
        if mode == "subscribe" and esperado and hmac.compare_digest(token_v, esperado):
            return challenge, 200
        return "Forbidden", 403

    app_secret = (os.environ.get("WHATSAPP_APP_SECRET") or "").strip()
    if not app_secret and not os.environ.get("IMPRIMEYA_DEV"):
        return jsonify({"ok": False, "error": "WHATSAPP_APP_SECRET no configurado"}), 403
    if app_secret:
        sig = (request.headers.get("X-Hub-Signature-256") or "").strip()
        esperada = "sha256=" + hmac.new(app_secret.encode("utf-8"), request.get_data(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, esperada):
            return jsonify({"ok": False}), 403

    data = request.get_json(silent=True) or {}
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            tok_wa = (_obtener_cfg_maestro(conn, "whatsapp_token") or "").strip()
            phone_id = (_obtener_cfg_maestro(conn, "whatsapp_phone_id") or "").strip()
        finally:
            conn.close()

    if not tok_wa or not phone_id:
        return jsonify({"ok": True, "info": "WhatsApp no configurado"})

    base_url = request.url_root.rstrip("/")
    if base_url.startswith("http://") and "127.0.0.1" not in base_url and "localhost" not in base_url:
        base_url = "https://" + base_url[7:]

    for entry in data.get("entry") or []:
        for ch in entry.get("changes") or []:
            val = ch.get("value") or {}
            contacts = val.get("contacts") or []
            nom_perfil = ((contacts[0].get("profile") or {}).get("name") or "").strip()[:60] if contacts else ""
            for msg in val.get("messages") or []:
                tel_from = (msg.get("from") or "").strip()[:30]
                mtype = (msg.get("type") or "").strip()
                txt_body = ((msg.get("text") or {}).get("body") or "").strip() if mtype == "text" else ""
                caption = ((msg.get(mtype) or {}).get("caption") or "").strip() if mtype in ("image", "document") else ""

                m_pid = re.search(r"\b(PUNTO[-_ ]?\d{1,4})\b", (txt_body + " " + caption).upper())
                pid_detectado = m_pid.group(1).replace(" ", "").replace("_", "-") if m_pid else ""

                with NUBE_DB_LOCK:
                    conn = get_nube_db()
                    try:
                        if pid_detectado:
                            conn.execute(
                                "INSERT INTO whatsapp_sesiones (telefono, punto_id, nombre_perfil, actualizado_en) VALUES (?, ?, ?, ?) ON CONFLICT(telefono) DO UPDATE SET punto_id = excluded.punto_id, nombre_perfil = excluded.nombre_perfil, actualizado_en = excluded.actualizado_en",
                                (tel_from, pid_detectado, nom_perfil, time.time()),
                            )
                            conn.commit()
                        else:
                            sr = conn.execute("SELECT punto_id, actualizado_en FROM whatsapp_sesiones WHERE telefono = ?", (tel_from,)).fetchone()
                            if sr and (time.time() - float(sr["actualizado_en"] or 0.0)) <= 1200:
                                pid_detectado = sr["punto_id"]
                        # Auto-limpieza de sesiones (>30m) e imagenes temporales expiradas
                        conn.execute("DELETE FROM whatsapp_sesiones WHERE actualizado_en < ?", (time.time() - 1800,))
                        exp_rows = conn.execute("SELECT token, archivo_ruta FROM whatsapp_media_temp WHERE expira_ts < ?", (time.time(),)).fetchall()
                        for er in exp_rows:
                            try:
                                if er["archivo_ruta"] and os.path.exists(er["archivo_ruta"]):
                                    os.remove(er["archivo_ruta"])
                            except Exception:
                                pass
                        if exp_rows:
                            conn.execute("DELETE FROM whatsapp_media_temp WHERE expira_ts < ?", (time.time(),))
                        conn.commit()
                    finally:
                        conn.close()

                if mtype == "text":
                    if pid_detectado:
                        _enviar_whatsapp_texto(tok_wa, phone_id, tel_from, f"👋 Listo para imprimir en {pid_detectado}. Envía ahora tu foto, PDF o documento.")
                    else:
                        _enviar_whatsapp_texto(tok_wa, phone_id, tel_from, "👋 Escanea el QR de la tienda o escribe el código (ej. IMPRIMIR PUNTO-05) antes de enviar tu archivo.")
                    continue

                if mtype not in ("image", "document"):
                    continue

                if not pid_detectado:
                    _enviar_whatsapp_texto(tok_wa, phone_id, tel_from, "⚠️ Primero escanea el QR de la tienda o escribe su código (ej. PUNTO-05) y vuelve a enviar tu archivo.")
                    continue

                with NUBE_DB_LOCK:
                    conn = get_nube_db()
                    try:
                        prow = conn.execute("SELECT * FROM puntos WHERE punto_id = ?", (pid_detectado,)).fetchone()
                        p_eval = _evaluar_vigencia_punto(conn, prow) if prow else None
                    finally:
                        conn.close()

                if not p_eval or p_eval.get("suspendido"):
                    _enviar_whatsapp_texto(tok_wa, phone_id, tel_from, f"❌ El punto {pid_detectado} no está disponible en este momento.")
                    continue

                ip_wa = f"wa:{tel_from}"
                with NUBE_DB_LOCK:
                    conn = get_nube_db()
                    try:
                        bloq = conn.execute(
                            "SELECT bloqueado_hasta FROM bloqueos_qr WHERE punto_id = ? AND ip_cliente = ? AND bloqueado_hasta > ? ORDER BY id DESC LIMIT 1",
                            (pid_detectado, ip_wa, time.time()),
                        ).fetchone()
                        pend_wa = conn.execute(
                            "SELECT COUNT(*) AS c FROM trabajos_nube WHERE punto_id = ? AND ip_cliente = ? AND estado = 'PENDIENTE'",
                            (pid_detectado, ip_wa),
                        ).fetchone()["c"]
                        tmp_wa = conn.execute(
                            "SELECT COUNT(*) AS c FROM whatsapp_media_temp WHERE punto_id = ? AND cliente_telefono = ? AND expira_ts > ?",
                            (pid_detectado, tel_from, time.time()),
                        ).fetchone()["c"]
                    finally:
                        conn.close()
                if bloq:
                    continue
                if pend_wa >= 2:
                    _enviar_whatsapp_texto(tok_wa, phone_id, tel_from, f"⚠️ Ya tienes 2 pedidos pendientes en {pid_detectado}. Retíralos en caja antes de enviar más.")
                    continue
                if mtype == "image" and tmp_wa >= 20:
                    _enviar_whatsapp_texto(tok_wa, phone_id, tel_from, "⚠️ Límite de 20 fotos por lote alcanzado. Abre el enlace enviado o espera unos minutos.")
                    continue

                media_obj = msg.get(mtype) or {}
                media_id = media_obj.get("id") or ""
                raw_bytes, mime = _descargar_media_whatsapp(tok_wa, media_id)
                if not raw_bytes:
                    _enviar_whatsapp_texto(tok_wa, phone_id, tel_from, "⚠️ No pude descargar tu archivo de WhatsApp. Intenta enviarlo de nuevo.")
                    continue

                max_mb = 250 if str(p_eval.get("tipo_plan") or "").startswith("SUSCRIPCION") else 25
                if len(raw_bytes) > max_mb * 1024 * 1024:
                    _enviar_whatsapp_texto(tok_wa, phone_id, tel_from, f"⚠️ Tu archivo supera el límite de {max_mb} MB para {pid_detectado}.")
                    continue

                orig_name = (media_obj.get("filename") or "").strip()
                ext_a = os.path.splitext(orig_name)[1].lower() if orig_name else _MIME_EXT.get(mime, ".jpg" if mtype == "image" else ".pdf")
                if ext_a not in EXTENSIONES_PERMITIDAS:
                    _enviar_whatsapp_texto(tok_wa, phone_id, tel_from, "⚠️ Formato no permitido. Envía PDF, Word, Excel o Imagen.")
                    continue

                cli_nom = nom_perfil or f"WA {tel_from[-4:]}"
                nombre_seg = secure_filename(orig_name or f"{cli_nom}_wa{ext_a}") or f"wa{ext_a}"
                ruta = os.path.join(ARCHIVOS_NUBE_DIR, f"{pid_detectado}_{secrets.token_hex(4)}_{nombre_seg}")
                with open(ruta, "wb") as f_out:
                    f_out.write(raw_bytes)

                cap_low = caption.lower()
                es_img = ext_a in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

                # Si es imagen y no pidio "directo", agrupar en lote (hasta 20 fotos) por 20 min y mandar 1 enlace al editor
                if es_img and "directo" not in cap_low:
                    wa_tok = secrets.token_urlsafe(12)
                    with NUBE_DB_LOCK:
                        conn = get_nube_db()
                        try:
                            prev_l = conn.execute(
                                "SELECT lote_id FROM whatsapp_media_temp WHERE punto_id = ? AND cliente_telefono = ? AND expira_ts > ? AND COALESCE(lote_id, '') != '' ORDER BY expira_ts DESC, token DESC LIMIT 1",
                                (pid_detectado, tel_from, time.time()),
                            ).fetchone()
                            lote_id = (prev_l["lote_id"] if prev_l else "") or secrets.token_urlsafe(9)
                            conn.execute(
                                "INSERT INTO whatsapp_media_temp (token, lote_id, punto_id, cliente_nombre, cliente_telefono, archivo_nombre, archivo_ruta, expira_ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                (wa_tok, lote_id, pid_detectado, cli_nom, tel_from, nombre_seg, ruta, time.time() + 1200),
                            )
                            conn.commit()
                        finally:
                            conn.close()
                    nom_pt_wa = p_eval.get("nombre") or pid_detectado
                    link_ed = f"{base_url}/qr/{pid_detectado}?wa_lote={lote_id}"

                    def _notificar_lote(lid=lote_id, pid_n=pid_detectado, nom_p=nom_pt_wa, t_wa=tok_wa, p_id=phone_id, to_n=tel_from, lnk=link_ed):
                        with NUBE_DB_LOCK:
                            c2 = get_nube_db()
                            try:
                                cnt = c2.execute(
                                    "SELECT COUNT(*) AS c FROM whatsapp_media_temp WHERE lote_id = ? AND expira_ts > ?",
                                    (lid, time.time()),
                                ).fetchone()["c"]
                            finally:
                                c2.close()
                        if cnt <= 1:
                            msg_l = f"📸 ¡Foto recibida para {nom_p}!\nToca aquí para acomodar (Carnet, 2x2 o normal) y enviar a imprimir:\n{lnk}"
                        else:
                            msg_l = f"📸 ¡Recibidas {cnt} fotos para {nom_p}!\nToca aquí para acomodarlas juntas (collage, 2x2, 3x3) y enviar a imprimir:\n{lnk}"
                        _enviar_whatsapp_texto(t_wa, p_id, to_n, msg_l)

                    with _WA_LOTE_LOCK:
                        old_tm = _WA_LOTE_TIMERS.pop(lote_id, None)
                        if old_tm:
                            old_tm.cancel()
                        tm = threading.Timer(3.5, _notificar_lote)
                        tm.daemon = True
                        _WA_LOTE_TIMERS[lote_id] = tm
                        tm.start()
                    continue

                # Documento (o imagen directa): enviar directo a cola de impresion
                try:
                    t_raw = json.loads(p_eval.get("tarifas_json") or "{}")
                except Exception:
                    t_raw = {}
                tipo_imp = "imagen" if es_img else ("color" if "color" in cap_low else "nb")
                tam_imp = "oficio" if "oficio" in cap_low else "carta"
                m_cop = re.search(r"\b(\d{1,2})\s*copia", cap_low)
                copias = max(1, min(50, int(m_cop.group(1)))) if m_cop else 1
                hojas = 1
                if ext_a == ".pdf":
                    try:
                        import fitz
                        with fitz.open(ruta) as dpdf:
                            hojas = max(1, len(dpdf))
                    except Exception:
                        hojas = 1

                unit = float(t_raw.get("precio_imagen") or 2.0) if es_img else (float(t_raw.get("precio_color") or 1.5) if tipo_imp == "color" else float(t_raw.get("precio_hoja") or 0.5))
                monto = round(hojas * copias * unit, 2)
                with NUBE_DB_LOCK:
                    conn = get_nube_db()
                    try:
                        cur = conn.cursor()
                        cur.execute(
                            "INSERT INTO trabajos_nube (punto_id, cliente_nombre, cliente_telefono, archivo_nombre, archivo_ruta, hojas, copias, tipo_impresion, tamano_papel, paginas_seleccionadas, monto_cobrar, metodo_pago, submission_token, ip_cliente, nota_cliente) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, 'efectivo', ?, ?, ?)",
                            (pid_detectado, cli_nom, tel_from, nombre_seg, ruta, hojas, copias, tipo_imp, tam_imp, monto, f"wa_{media_id}", ip_wa, "📱 Enviado por WhatsApp"),
                        )
                        tid = int(cur.lastrowid)
                        conn.commit()
                    finally:
                        conn.close()
                _enviar_whatsapp_texto(
                    tok_wa,
                    phone_id,
                    tel_from,
                    f"✅ Recibido en {p_eval.get('nombre') or pid_detectado} ({pid_detectado}).\nTurno #{tid} · {hojas}h × {copias}c · Total estimado: Bs {monto:.2f}. Pasa por caja.",
                )

    return jsonify({"ok": True})
