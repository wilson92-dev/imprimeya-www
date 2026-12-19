import json
import math
import os
import re
import secrets
import time
from flask import Blueprint, jsonify, request
from werkzeug.utils import secure_filename

from nube_core import (
    ARCHIVOS_NUBE_DIR,
    EXTENSIONES_PERMITIDAS,
    NUBE_DB_LOCK,
    _armar_pdf_multi_hojas,
    _evaluar_vigencia_punto,
    _normalizar_heic_a_jpg,
    _ip_cliente_real,
    get_nube_db,
)

app_movil_bp = Blueprint("app_movil_bp", __name__)

_ORIGENES_PERMITIDOS = {
    "https://localhost",
    "http://localhost",
    "capacitor://localhost",
    "https://imprimeya.onrender.com",
}


def _origen_permitido(origin: str) -> str:
    o = (origin or "").strip().rstrip("/")
    if not o:
        return ""
    if o in _ORIGENES_PERMITIDOS:
        return o
    if re.match(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$", o):
        return o
    return ""


@app_movil_bp.before_request
def _app_cors_preflight():
    if request.method == "OPTIONS":
        resp = jsonify({"ok": True})
        return resp, 204


@app_movil_bp.after_request
def _app_cors_headers(resp):
    orig = _origen_permitido(request.headers.get("Origin") or "")
    if orig:
        resp.headers["Access-Control-Allow-Origin"] = orig
        resp.headers["Vary"] = "Origin"
    else:
        resp.headers["Access-Control-Allow-Origin"] = "https://localhost"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Requested-With"
    return resp


def _extraer_coords_maps(maps_url: str):
    if not maps_url:
        return None
    m = re.search(r"[@q=](-?\d+\.\d+),\s*(-?\d+\.\d+)", maps_url)
    if m:
        try:
            return float(m.group(1)), float(m.group(2))
        except Exception:
            return None
    return None


def _distancia_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 2)


def _serializar_punto_app(p: dict) -> dict:
    try:
        t_raw = json.loads(p.get("tarifas_json") or "{}")
    except Exception:
        t_raw = {}
    tipo_plan = str(p.get("tipo_plan") or "COMISION").upper()
    permite_libros = tipo_plan.startswith("SUSCRIPCION")
    max_mb = 250 if permite_libros else 25
    abierto = (not p.get("suspendido")) and (not p.get("modo_ocupado")) and bool(p.get("en_linea"))
    tarifas = {
        "precio_hoja": float(t_raw.get("precio_hoja") or 0.50),
        "precio_color": float(t_raw.get("precio_color") or 1.50),
        "precio_imagen": float(t_raw.get("precio_imagen") or 2.00),
        "precio_imagen_grande": float(t_raw.get("precio_imagen_grande") or 3.50),
        "precio_imagen_nb": float(t_raw.get("precio_imagen_nb") or t_raw.get("precio_hoja") or 0.50),
        "precio_imagen_grande_nb": float(t_raw.get("precio_imagen_grande_nb") or t_raw.get("precio_hoja") or 0.50),
        "umbral_descuento_hojas": int(t_raw.get("umbral_descuento_hojas") or 150),
        "descuento_libro_pct": float(t_raw.get("descuento_libro_pct") or 0.0) if permite_libros else 0.0,
    }
    return {
        "punto_id": p["punto_id"],
        "nombre": p.get("nombre") or p["punto_id"],
        "direccion": p.get("direccion") or "",
        "zona": p.get("zona") or "",
        "maps_url": p.get("maps_url") or "",
        "abierto": abierto,
        "en_linea": bool(p.get("en_linea")),
        "modo_ocupado": bool(p.get("modo_ocupado")),
        "plan": tipo_plan,
        "max_mb": max_mb,
        "servicios": {
            "nb": True,
            "color": True,
            "imagen": True,
            "imagen_grande": True,
            "carta": True,
            "oficio": True,
            "duplex": bool(p.get("tiene_duplex")),
            "descuento_libros": permite_libros and tarifas["descuento_libro_pct"] > 0,
        },
        "tarifas": tarifas,
    }


@app_movil_bp.route("/api/app/puntos", methods=["GET", "OPTIONS"])
def api_app_puntos():
    lat_q = request.args.get("lat", type=float)
    lng_q = request.args.get("lng", type=float)
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            filas = conn.execute("SELECT * FROM puntos WHERE estado = 'ACTIVO' ORDER BY punto_id ASC").fetchall()
            salida = []
            for r in filas:
                p = _evaluar_vigencia_punto(conn, r)
                if p.get("suspendido"):
                    continue
                item = _serializar_punto_app(p)
                if lat_q is not None and lng_q is not None:
                    coords = _extraer_coords_maps(p.get("maps_url") or "")
                    item["distancia_km"] = _distancia_km(lat_q, lng_q, coords[0], coords[1]) if coords else 9999.0
                salida.append(item)
        finally:
            conn.close()
    if lat_q is not None and lng_q is not None:
        salida.sort(key=lambda x: (not x["abierto"], x.get("distancia_km", 9999.0)))
    return jsonify({"ok": True, "puntos": salida})


@app_movil_bp.route("/api/app/punto/<punto_id>", methods=["GET", "OPTIONS"])
def api_app_punto_detalle(punto_id: str):
    pid = punto_id.strip().upper()
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            row = conn.execute("SELECT * FROM puntos WHERE punto_id = ?", (pid,)).fetchone()
            if not row:
                return jsonify({"ok": False, "error": f"El punto {pid} no existe."}), 404
            p = _evaluar_vigencia_punto(conn, row)
        finally:
            conn.close()
    info = _serializar_punto_app(p)
    motivo = ""
    if p.get("suspendido"):
        motivo = p.get("motivo_suspension") or "Servicio suspendido."
    elif p.get("modo_ocupado"):
        motivo = "La tienda está pausada temporalmente."
    elif not p.get("en_linea"):
        motivo = "La computadora del punto está desconectada."
    return jsonify({
        "ok": True,
        **info,
        "motivo_cierre": motivo,
        "opciones": {
            "tipos_impresion": ["nb", "color", "imagen", "imagen_grande"],
            "tamanos_papel": ["carta", "oficio"],
            "metodos_pago": ["efectivo", "qr"],
            "extensiones": sorted(EXTENSIONES_PERMITIDAS),
        },
    })


@app_movil_bp.route("/api/app/punto/<punto_id>/enviar", methods=["POST", "OPTIONS"])
def api_app_enviar_trabajo(punto_id: str):
    pid = punto_id.strip().upper()
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            row = conn.execute("SELECT * FROM puntos WHERE punto_id = ?", (pid,)).fetchone()
            if not row:
                return jsonify({"ok": False, "error": f"El punto {pid} no existe."}), 404
            p = _evaluar_vigencia_punto(conn, row)
        finally:
            conn.close()

    if p.get("suspendido"):
        return jsonify({"ok": False, "error": "Este punto está suspendido temporalmente."}), 403
    if p.get("modo_ocupado"):
        return jsonify({"ok": False, "error": "La tienda pausó los envíos en este momento."}), 409

    ip_cli = _ip_cliente_real()
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            bloq = conn.execute(
                "SELECT bloqueado_hasta FROM bloqueos_qr WHERE punto_id = ? AND ip_cliente = ? AND bloqueado_hasta > ? ORDER BY id DESC LIMIT 1",
                (pid, ip_cli, time.time()),
            ).fetchone()
            if bloq:
                return jsonify({"ok": False, "error": "Tu dispositivo fue restringido temporalmente en este punto."}), 403
            pend_ip = conn.execute(
                "SELECT COUNT(*) AS c FROM trabajos_nube WHERE punto_id = ? AND ip_cliente = ? AND estado = 'PENDIENTE'",
                (pid, ip_cli),
            ).fetchone()["c"]
            if pend_ip >= 2:
                return jsonify({"ok": False, "error": "Ya tienes 2 pedidos pendientes en cola en este punto."}), 429
        finally:
            conn.close()

    sub_token = (request.form.get("submission_token") or "").strip()[:80]
    if sub_token:
        with NUBE_DB_LOCK:
            conn = get_nube_db()
            try:
                dup = conn.execute(
                    "SELECT id, estado, monto_cobrar FROM trabajos_nube WHERE punto_id = ? AND submission_token = ?",
                    (pid, sub_token),
                ).fetchone()
                if dup:
                    tid_d = int(dup["id"])
                    return jsonify({
                        "ok": True,
                        "duplicado": True,
                        "trabajo_id": tid_d,
                        "codigo_retiro": f"IY-{tid_d:04d}",
                        "estado": "EN_COLA" if dup["estado"] == "PENDIENTE" else dup["estado"],
                        "punto_id": pid,
                        "monto_cobrar": float(dup["monto_cobrar"] or 0.0),
                    })
            finally:
                conn.close()

    info = _serializar_punto_app(p)
    tarifas = info["tarifas"]
    max_mb = info["max_mb"]
    max_bytes = max_mb * 1024 * 1024
    permite_libros = info["plan"].startswith("SUSCRIPCION")

    cliente = (request.form.get("cliente_nombre") or "").strip()[:80]
    if not cliente:
        return jsonify({"ok": False, "error": "El campo cliente_nombre es obligatorio."}), 400
    tel = (request.form.get("cliente_telefono") or "").strip()[:30]
    tipo = (request.form.get("tipo_impresion") or "nb").strip().lower()
    if tipo not in ("nb", "color", "imagen", "imagen_grande"):
        tipo = "nb"
    tamano = (request.form.get("tamano_papel") or "carta").strip().lower()
    if tamano not in ("carta", "oficio"):
        tamano = "carta"
    rango = (request.form.get("paginas_seleccionadas") or "").strip()[:60]
    metodo_pago = (request.form.get("metodo_pago") or "efectivo").strip().lower()
    if metodo_pago not in ("efectivo", "qr"):
        metodo_pago = "efectivo"
    try:
        copias = max(1, min(100, int(request.form.get("copias") or 1)))
        hojas = max(1, int(request.form.get("hojas_estimadas") or 1))
    except ValueError:
        return jsonify({"ok": False, "error": "Valores numéricos inválidos en copias u hojas_estimadas."}), 400

    img_b64 = (request.form.get("imagen_editada_base64") or "").strip()
    imgs_json = (request.form.get("imagenes_editadas_json") or "").strip()
    nombre, ruta = None, None

    if imgs_json:
        if len(imgs_json.encode("utf-8", errors="ignore")) > max_bytes * 2:
            return jsonify({"ok": False, "error": f"El archivo supera el límite de {max_mb} MB."}), 413
        nombre = secure_filename(f"{cliente}_hojas.pdf") or "imagenes.pdf"
        ruta = os.path.join(ARCHIVOS_NUBE_DIR, f"{pid}_{secrets.token_hex(4)}_{nombre}")
        cant_p = _armar_pdf_multi_hojas(imgs_json, ruta)
        if cant_p:
            hojas = cant_p
        else:
            ruta = None

    if not ruta and img_b64 and "," in img_b64:
        import base64
        try:
            raw = base64.b64decode(img_b64.split(",", 1)[1])
            if len(raw) > max_bytes:
                return jsonify({"ok": False, "error": f"La imagen supera el límite de {max_mb} MB."}), 413
            ext_img = "jpg" if "jpeg" in img_b64.split(",", 1)[0].lower() else "png"
            nombre = secure_filename(f"{cliente}_hoja.{ext_img}") or f"imagen.{ext_img}"
            ruta = os.path.join(ARCHIVOS_NUBE_DIR, f"{pid}_{secrets.token_hex(4)}_{nombre}")
            with open(ruta, "wb") as f:
                f.write(raw)
            hojas = 1
        except Exception:
            ruta = None

    if not ruta:
        archivo = request.files.get("archivo")
        if not archivo or not archivo.filename:
            return jsonify({"ok": False, "error": "Debes adjuntar un archivo válido."}), 400
        ext_a = os.path.splitext(archivo.filename)[1].lower()
        if ext_a not in EXTENSIONES_PERMITIDAS:
            return jsonify({"ok": False, "error": f"Extensión '{ext_a}' no permitida."}), 400
        archivo.stream.seek(0, 2)
        tam_a = archivo.stream.tell()
        archivo.stream.seek(0)
        if tam_a > max_bytes:
            return jsonify({"ok": False, "error": f"El archivo supera el límite de {max_mb} MB para este punto."}), 413
        nombre = secure_filename(archivo.filename) or f"archivo{ext_a}"
        ruta = os.path.join(ARCHIVOS_NUBE_DIR, f"{pid}_{secrets.token_hex(4)}_{nombre}")
        archivo.save(ruta)
        ruta, nombre = _normalizar_heic_a_jpg(ruta, nombre)

    unit = (
        tarifas["precio_color"]
        if tipo == "color"
        else (tarifas["precio_imagen"] if tipo == "imagen" else (tarifas["precio_imagen_grande"] if tipo == "imagen_grande" else (tarifas["precio_imagen_nb"] if tipo == "imagen_nb" else (tarifas["precio_imagen_grande_nb"] if tipo == "imagen_grande_nb" else tarifas["precio_hoja"]))))
    )
    tot_h = hojas * copias
    monto = tot_h * unit
    if permite_libros and tarifas["descuento_libro_pct"] > 0 and tot_h >= tarifas["umbral_descuento_hojas"]:
        monto = monto * (1.0 - tarifas["descuento_libro_pct"] / 100.0)
    monto = round(monto, 2)

    acabado = (request.form.get("acabado_impresion") or "").strip()
    nota_txt = (request.form.get("nota_cliente") or "").strip()[:120]
    partes_nota = [x for x in (acabado, nota_txt) if x and x.lower() != "normal"]
    nota_cliente = " · ".join(partes_nota)

    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO trabajos_nube (punto_id, cliente_nombre, cliente_telefono, archivo_nombre, archivo_ruta, hojas, copias, tipo_impresion, tamano_papel, paginas_seleccionadas, monto_cobrar, metodo_pago, submission_token, ip_cliente, nota_cliente) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (pid, cliente, tel, nombre, ruta, hojas, copias, tipo, tamano, rango, monto, metodo_pago, sub_token, ip_cli, nota_cliente),
            )
            tid = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()

    return jsonify({
        "ok": True,
        "trabajo_id": tid,
        "codigo_retiro": f"IY-{tid:04d}",
        "estado": "EN_COLA",
        "punto_id": pid,
        "monto_cobrar": monto,
        "hojas": hojas,
        "copias": copias,
    }), 201


@app_movil_bp.route("/api/app/trabajo/<int:trabajo_id>/estado", methods=["GET", "OPTIONS"])
def api_app_trabajo_estado(trabajo_id: int):
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            row = conn.execute(
                "SELECT id, punto_id, estado, monto_cobrar, archivo_nombre, submission_token, creado_en FROM trabajos_nube WHERE id = ?",
                (trabajo_id,),
            ).fetchone()
        finally:
            conn.close()

    if not row:
        return jsonify({"ok": False, "error": "Trabajo no encontrado."}), 404

    r = dict(row)
    est_raw = str(r.get("estado") or "PENDIENTE").upper()
    est_app = "EN_COLA" if est_raw == "PENDIENTE" else est_raw
    tok_req = (request.args.get("token") or "").strip()
    tok_db = (r.get("submission_token") or "").strip()
    autorizado = bool(tok_db and tok_req and hmac.compare_digest(tok_req, tok_db))
    resp = {
        "ok": True,
        "trabajo_id": int(r["id"]),
        "codigo_retiro": f"IY-{int(r['id']):04d}",
        "estado": est_app,
        "punto_id": r["punto_id"],
        "fecha_creacion": str(r.get("creado_en") or ""),
    }
    if autorizado:
        resp["monto_cobrar"] = float(r.get("monto_cobrar") or 0.0)
        resp["archivo_nombre"] = r.get("archivo_nombre") or ""
    return jsonify(resp)
