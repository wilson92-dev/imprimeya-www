from flask import Blueprint
from nube_core import *

api_puntos_bp = Blueprint("api_puntos_bp", __name__)

@api_puntos_bp.route("/api/auth/auto-registro", methods=["POST"])
def api_auth_auto_registro():
    data = request.get_json(silent=True) or {}
    nombre = (data.get("nombre_tienda") or data.get("nombre") or "").strip()[:80]
    tel_raw = (data.get("telefono_dueno") or "").strip()[:30]
    tel_norm = re.sub(r"\D", "", tel_raw)
    zona = (data.get("zona") or "").strip()[:80]
    direccion = (data.get("direccion") or "").strip()[:140]
    usuario = (data.get("usuario") or "").strip().lower()[:40]
    password = data.get("password") or ""
    pc_uuid = (data.get("pc_uuid") or "").strip()[:80]
    cod_promo = (data.get("codigo_promo") or "").strip().upper()[:30]

    if not nombre or not usuario or len(password) < 6 or len(tel_norm) < 7:
        return jsonify({"ok": False, "error": "Completa nombre del local, WhatsApp válido, usuario y contraseña (mín. 6 caracteres)."}), 400
    if usuario in {"admin", "administrador", "maestro", "admin-00"} or not re.match(r"^[a-z0-9._-]+$", usuario):
        return jsonify({"ok": False, "error": "Usuario inválido. Usa solo letras minúsculas, números, punto o guion."}), 400

    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            if conn.execute("SELECT 1 FROM puntos WHERE LOWER(usuario) = ?", (usuario,)).fetchone():
                return jsonify({"ok": False, "error": "Ese usuario ya existe. Elige otro."}), 409

            ya_bono = False
            pts_prev = conn.execute("SELECT pc_uuid, telefono_dueno FROM puntos").fetchall()
            for r_prev in pts_prev:
                rp = dict(r_prev)
                if pc_uuid and (rp.get("pc_uuid") or "").strip() == pc_uuid:
                    ya_bono = True
                    break
                t_prev = re.sub(r"\D", "", str(rp.get("telefono_dueno") or ""))
                if tel_norm and t_prev and (t_prev == tel_norm or t_prev.endswith(tel_norm[-8:]) or tel_norm.endswith(t_prev[-8:])):
                    ya_bono = True
                    break

            bono_inicial = 0.0 if ya_bono else 5.0
            nota_promo = "Bienvenida auto-registro" if not ya_bono else "Sin bono (PC o WhatsApp ya registrado)"
            if cod_promo:
                ok_pr, pr_res = _validar_promo(conn, cod_promo, "COMISION")
                if ok_pr and isinstance(pr_res, dict) and pr_res.get("tipo") == "BONO_BS" and not ya_bono:
                    bono_inicial = round(bono_inicial + float(pr_res.get("valor") or 0.0), 2)
                    conn.execute("UPDATE codigos_promo SET usos_actuales = usos_actuales + 1 WHERE id = ?", (pr_res["id"],))
                    nota_promo += f" + Promo {pr_res['codigo']}"
                elif not ok_pr:
                    return jsonify({"ok": False, "error": str(pr_res)}), 400

            max_num = 0
            for r_id in conn.execute("SELECT punto_id FROM puntos").fetchall():
                m_id = re.search(r"(\d+)$", str(dict(r_id).get("punto_id") or ""))
                if m_id:
                    max_num = max(max_num, int(m_id.group(1)))
            pid = f"PUNTO-{max_num + 1:02d}"
            api_tok = secrets.token_hex(16)
            pw_hash = generate_password_hash(password)
            tarifas_def = json.dumps({"precio_hoja": 0.5, "precio_color": 1.5, "precio_imagen": 1.5, "precio_imagen_grande": 3.0})

            conn.execute(
                """
                INSERT INTO puntos (
                    punto_id, nombre, usuario, password_hash, password_visible, estado, tipo_plan,
                    max_impresoras, saldo_pagado, credito_bono, credito_disponible, tarifas_json,
                    telefono_dueno, direccion, zona, api_token, pc_uuid
                ) VALUES (?, ?, ?, ?, ?, 'ACTIVO', 'COMISION', 1, 0.0, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, nombre, usuario, pw_hash, '', bono_inicial, bono_inicial, tarifas_def, tel_raw, direccion, zona, api_tok, pc_uuid),
            )
            if bono_inicial > 0:
                conn.execute(
                    "INSERT INTO movimientos_credito (punto_id, tipo, monto_pagado, bono_otorgado, nota) VALUES (?, 'BONO', 0.0, ?, ?)",
                    (pid, bono_inicial, nota_promo),
                )
            conn.commit()

            tok_tg = _obtener_cfg_maestro(conn, "telegram_bot_token")
            cid_tg = _obtener_cfg_maestro(conn, "telegram_chat_id")
            if tok_tg and cid_tg:
                import html
                e = html.escape
                _enviar_telegram_texto(
                    tok_tg, cid_tg,
                    f"🆕 <b>Nuevo Punto Auto-Registrado</b>\n"
                    f"• <b>Punto:</b> {e(pid)} — {e(nombre)}\n"
                    f"• <b>WhatsApp:</b> {e(tel_raw)}\n"
                    f"• <b>Zona:</b> {e(zona or '—')}\n"
                    f"• <b>Saldo inicial:</b> Bs {bono_inicial:.2f} ({e(nota_promo)})",
                )

            row_new = conn.execute("SELECT * FROM puntos WHERE punto_id = ?", (pid,)).fetchone()
            p_eval = _evaluar_vigencia_punto(conn, row_new)
            return jsonify({
                "ok": True,
                "punto_id": pid,
                "nombre": nombre,
                "tipo_plan": "COMISION",
                "max_impresoras": 1,
                "credito_disponible": bono_inicial,
                "saldo_pagado": 0.0,
                "credito_bono": bono_inicial,
                "comision_por_hoja_bs": float((p if "p" in locals() else row_new).get("comision_por_hoja_bs") or 0) or _comision_por_hoja(conn),
                "tarifas_json": tarifas_def,
                "api_token": api_tok,
                "estado": "ACTIVO",
                "aviso_expiracion": p_eval.get("aviso_expiracion"),
                "nota_bono": nota_promo,
            })
        finally:
            conn.close()


@api_puntos_bp.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    data = request.get_json(silent=True) or {}
    usuario = (data.get("usuario") or "").strip().lower()
    password = data.get("password") or ""
    if usuario in {"admin", "administrador", "maestro", "admin-00"}:
        return jsonify({"ok": False, "error": "Cuenta maestra bloqueada en puntos locales."}), 403
    clave_rl = f"login_punto:{_ip_cliente_real()}:{usuario}"
    permitido_rl, segs = _verificar_rate_limit_maestro(clave_rl)
    if not permitido_rl:
        return jsonify({"ok": False, "error": f"Demasiados intentos. Espera {segs}s."}), 429

    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            row = conn.execute("SELECT * FROM puntos WHERE LOWER(usuario) = ?", (usuario,)).fetchone()
            pw_h = (dict(row).get("password_hash") or "").strip() if row else ""
            pw_v = (dict(row).get("password_visible") or "").strip() if row else ""
            ok_pw = bool(row and ((pw_h and check_password_hash(pw_h, password)) or (not pw_h and pw_v and hmac.compare_digest(pw_v, password))))
            if ok_pw and not pw_h:
                conn.execute("UPDATE puntos SET password_hash = ?, password_visible = '' WHERE punto_id = ?", (generate_password_hash(password), row["punto_id"]))
                conn.commit()
            if not ok_pw:
                _registrar_fallo_maestro(clave_rl)
                return jsonify({"ok": False, "error": "Usuario o contraseña inválidos."}), 401
            _limpiar_fallos_maestro(clave_rl)
            p = _evaluar_vigencia_punto(conn, row)
            if not (p.get("api_token") or "").strip():
                tok_gen = secrets.token_hex(24)
                conn.execute("UPDATE puntos SET api_token = ? WHERE punto_id = ?", (tok_gen, p["punto_id"]))
                conn.commit()
                p["api_token"] = tok_gen
            if p["suspendido"]:
                return jsonify({"ok": False, "suspendido": True, "error": p["motivo_suspension"]}), 403
            return jsonify({
                "ok": True,
                "punto_id": p["punto_id"],
                "nombre": p["nombre"],
                "estado": p["estado"],
                "suspendido": False,
                "credito_disponible": float(p.get("credito_disponible") or 0.0),
                "comision_por_hoja_bs": float((p if "p" in locals() else row_new).get("comision_por_hoja_bs") or 0) or _comision_por_hoja(conn),
                "saldo_pagado": float(p.get("saldo_pagado") or 0.0),
                "credito_bono": float(p.get("credito_bono") or 0.0),
                "comision_por_hoja_bs": float(p.get("comision_por_hoja_bs") or 0) or _comision_por_hoja(conn),
                "tipo_plan": p["tipo_plan"] or "COMISION",
                "max_impresoras": int(p.get("max_impresoras") or 1),
                "sesion_version": int(p.get("sesion_version") or 1),
                "plan_inicio": p["plan_inicio"],
                "plan_expira": p["plan_expira"],
                "plan_costo_bs": p["plan_costo_bs"],
                "dias_restantes": p["dias_restantes"],
                "aviso_expiracion": p["aviso_expiracion"],
                    "api_token": p.get("api_token") or "",
                "ip_local": p.get("ip_local") or "",
                "puerto_local": int(p.get("puerto_local") or 5055),
            })
        finally:
            conn.close()


@api_puntos_bp.route("/api/punto/<punto_id>/heartbeat", methods=["POST"])
def api_punto_heartbeat(punto_id: str):
    pid = punto_id.strip().upper()
    data = request.get_json(silent=True) or {}
    impresora = (data.get("impresora_activa") or "").strip()
    ip_local = (data.get("ip_local") or "").strip()
    puerto_local = int(data.get("puerto_local") or 5055)
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            ok_tk, res_tk = _verificar_api_token_punto(conn, pid)
            if not ok_tk:
                return res_tk
            row = res_tk
            tarifas_in = data.get("tarifas")
            tarifas_str = json.dumps(tarifas_in, ensure_ascii=False) if isinstance(tarifas_in, dict) else None
            modo_oc = 1 if data.get("modo_ocupado") else 0
            ahora_ts = time.time()
            diag_payload = data.get("diagnostico")
            diag_json = json.dumps(diag_payload, ensure_ascii=False)[:12000] if isinstance(diag_payload, dict) else None
            conn.execute(
                "UPDATE puntos SET impresora_activa = COALESCE(NULLIF(?, ''), impresora_activa), ip_local = COALESCE(NULLIF(?, ''), ip_local), puerto_local = ?, tarifas_json = COALESCE(?, tarifas_json), modo_ocupado = ?, ultimo_latido = ?, tiene_duplex = ?, ultimo_diagnostico_json = COALESCE(?, ultimo_diagnostico_json) WHERE punto_id = ?",
                (impresora, ip_local, puerto_local, tarifas_str, modo_oc, ahora_ts, 1 if data.get("tiene_duplex") else 0, diag_json, pid),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM puntos WHERE punto_id = ?", (pid,)).fetchone()
            p = _evaluar_vigencia_punto(conn, row)
            return jsonify({
                "ok": True,
                "punto_id": pid,
                "estado": p["estado"],
                "suspendido": p["suspendido"],
                "motivo_suspension": p["motivo_suspension"],
                "credito_disponible": float(p.get("credito_disponible") or 0.0),
                "saldo_pagado": float(p.get("saldo_pagado") or 0.0),
                "credito_bono": float(p.get("credito_bono") or 0.0),
                "tipo_plan": p.get("tipo_plan") or "COMISION",
                "max_impresoras": int(p.get("max_impresoras") or 1),
                "sesion_version": int(p.get("sesion_version") or 1),
                "plan_inicio": p["plan_inicio"],
                "plan_expira": p["plan_expira"],
                "plan_costo_bs": p["plan_costo_bs"],
                "dias_restantes": p["dias_restantes"],
                "aviso_expiracion": p["aviso_expiracion"],
                "actualizacion": {
                    "version": _obtener_cfg_maestro(conn, "cliente_version_latest", ""),
                    "url": _obtener_cfg_maestro(conn, "cliente_url_instalador", ""),
                    "notas": _obtener_cfg_maestro(conn, "cliente_notas_version", ""),
                },
            })
        finally:
            conn.close()


@api_puntos_bp.route("/api/punto/<punto_id>/confirmar-impresion", methods=["POST"])
def api_confirmar_impresion(punto_id: str):
    pid = punto_id.strip().upper()
    data = request.get_json(silent=True) or {}
    hojas = max(1, int(data.get("hojas") or 1))
    copias = max(1, int(data.get("copias") or 1))
    hojas_totales = hojas * copias
    monto_cobrado = float(data.get("monto_cobrado") or 0.0)
    origen = (data.get("origen") or "portal_cautivo").strip()
    metodo_pago = (data.get("metodo_pago") or "efectivo").strip().lower()
    trabajo_nube_id = data.get("trabajo_nube_id")
    idem_key = (data.get("idempotency_key") or f"{pid}-{secrets.token_hex(8)}").strip()

    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            ok_tk, res_tk = _verificar_api_token_punto(conn, pid)
            if not ok_tk:
                return res_tk
            punto = res_tk

            es_suscripcion = str(punto["tipo_plan"] or "COMISION").startswith("SUSCRIPCION")
            com_u = float(punto.get("comision_por_hoja_bs") or 0) or _comision_por_hoja(conn)
            comision = 0.0 if es_suscripcion else round(hojas_totales * com_u, 2)

            if not conn.execute("SELECT id FROM comisiones_nube WHERE idempotency_key = ?", (idem_key,)).fetchone():
                ts_bo = datetime.now(TZ_BOLIVIA).strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    "INSERT INTO comisiones_nube (punto_id, idempotency_key, hojas_totales, monto_cobrado_punto, comision_movitek, origen, metodo_pago, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (pid, idem_key, hojas_totales, monto_cobrado, comision, origen, metodo_pago, ts_bo),
                )
                conn.execute(
                    """
                    UPDATE puntos
                    SET credito_disponible = CASE WHEN credito_disponible - ? < 0.0 THEN 0.0 ELSE credito_disponible - ? END,
                        total_hojas_impresas = total_hojas_impresas + ?,
                        total_cobrado_bs = total_cobrado_bs + ?,
                        comision_acumulada_bs = comision_acumulada_bs + ?
                    WHERE punto_id = ?
                    """,
                    (comision, comision, hojas_totales, monto_cobrado, comision, pid),
                )
            ruta_archivo_nube = None
            if trabajo_nube_id:
                row_tr = conn.execute("SELECT archivo_ruta FROM trabajos_nube WHERE id = ? AND punto_id = ?", (int(trabajo_nube_id), pid)).fetchone()
                if row_tr:
                    ruta_archivo_nube = row_tr["archivo_ruta"]
                conn.execute("UPDATE trabajos_nube SET estado = 'IMPRESO' WHERE id = ? AND punto_id = ?", (int(trabajo_nube_id), pid))
            conn.commit()
            act = conn.execute("SELECT credito_disponible FROM puntos WHERE punto_id = ?", (pid,)).fetchone()
            if ruta_archivo_nube and os.path.exists(ruta_archivo_nube):
                try:
                    os.remove(ruta_archivo_nube)
                except OSError:
                    pass
            return jsonify({"ok": True, "credito_disponible": float(act["credito_disponible"] or 0.0)})
        finally:
            conn.close()


@api_puntos_bp.route("/api/punto/<punto_id>/bloquear-ip", methods=["POST"])
def api_bloquear_ip_qr(punto_id: str):
    pid = punto_id.strip().upper()
    data = request.get_json(silent=True) or {}
    ip_obj = (data.get("ip_cliente") or "").strip()[:80]
    if not ip_obj:
        return jsonify({"ok": False, "error": "IP requerida"}), 400
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            ok_tk, res_tk = _verificar_api_token_punto(conn, pid)
            if not ok_tk:
                return res_tk
            conn.execute(
                "INSERT INTO bloqueos_qr (punto_id, ip_cliente, bloqueado_hasta, motivo) VALUES (?, ?, ?, ?)",
                (pid, ip_obj, time.time() + 86400, (data.get("motivo") or "Spam reportado")[:120]),
            )
            conn.commit()
        finally:
            conn.close()
    return jsonify({"ok": True})


@api_puntos_bp.route("/api/punto/<punto_id>/modo-estricto", methods=["POST"])
def api_modo_estricto(punto_id: str):
    pid = punto_id.strip().upper()
    data = request.get_json(silent=True) or {}
    activo = 1 if data.get("activo") else 0
    pin = (data.get("pin") or str(secrets.randbelow(900) + 100)).strip()[:10]
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            ok_tk, res_tk = _verificar_api_token_punto(conn, pid)
            if not ok_tk:
                return res_tk
            conn.execute("UPDATE puntos SET modo_estricto = ?, pin_estricto = ? WHERE punto_id = ?", (activo, pin, pid))
            conn.commit()
        finally:
            conn.close()
    return jsonify({"ok": True, "modo_estricto": bool(activo), "pin": pin})


@api_puntos_bp.route("/api/punto/<punto_id>/trabajos-pendientes")
def api_trabajos_pendientes(punto_id: str):
    pid = punto_id.strip().upper()
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            ok_tk, res_tk = _verificar_api_token_punto(conn, pid)
            if not ok_tk:
                return res_tk
            row_pt = res_tk
            p = _evaluar_vigencia_punto(conn, row_pt)
            if p["suspendido"]:
                return jsonify({"ok": False, "suspendido": True, "trabajos": []})
            try:
                limite_ts = (datetime.now() - timedelta(minutes=45)).strftime("%Y-%m-%d %H:%M:%S")
                conn.execute("DELETE FROM trabajos_nube WHERE punto_id = ? AND estado = 'PENDIENTE' AND creado_en < ?", (pid, limite_ts))
                conn.commit()
            except Exception:
                pass
            rows_raw = [dict(r) for r in conn.execute("SELECT * FROM trabajos_nube WHERE punto_id = ? AND estado = 'PENDIENTE' ORDER BY id ASC", (pid,)).fetchall()]
            rows = []
            ids_huerfanos = []
            lim_huerfano = (datetime.now() - timedelta(minutes=3)).strftime("%Y-%m-%d %H:%M:%S")
            for r in rows_raw:
                ruta_f = r.get("archivo_ruta") or ""
                if ruta_f and not os.path.exists(ruta_f) and str(r.get("creado_en") or "") < lim_huerfano:
                    ids_huerfanos.append(int(r["id"]))
                else:
                    rows.append(r)
            if ids_huerfanos:
                try:
                    for hid in ids_huerfanos:
                        conn.execute("UPDATE trabajos_nube SET estado = 'RECHAZADO' WHERE id = ? AND punto_id = ?", (hid, pid))
                    conn.commit()
                except Exception:
                    pass
            precalentar_lo = debe_precalentar_libreoffice(pid)
            if not rows and not precalentar_lo:
                return "", 204
            return jsonify({"ok": True, "trabajos": rows, "precalentar_libreoffice": precalentar_lo})
        finally:
            conn.close()


@api_puntos_bp.route("/api/punto/<punto_id>/trabajo/<int:trabajo_id>/eliminar", methods=["POST"])
def api_eliminar_trabajo(punto_id: str, trabajo_id: int):
    pid = punto_id.strip().upper()
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            ok_tk, res_tk = _verificar_api_token_punto(conn, pid)
            if not ok_tk:
                return res_tk
            row = conn.execute("SELECT archivo_ruta FROM trabajos_nube WHERE id = ? AND punto_id = ?", (trabajo_id, pid)).fetchone()
            conn.execute("UPDATE trabajos_nube SET estado = 'RECHAZADO' WHERE id = ? AND punto_id = ?", (trabajo_id, pid))
            conn.commit()
        finally:
            conn.close()
    if row and row["archivo_ruta"] and os.path.exists(row["archivo_ruta"]):
        try:
            os.remove(row["archivo_ruta"])
        except OSError:
            pass
    return jsonify({"ok": True})


@api_puntos_bp.route("/api/config-cobro", methods=["GET"])
def api_config_cobro():
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            qr_url = _obtener_cfg_maestro(conn, "qr_cobro_url", "")
            banco_info = _obtener_cfg_maestro(conn, "banco_info", "Transferencia QR Simple · MoviTek Bolivia")
            bonos = _obtener_bonos_vigentes(conn)
            pr_planes = _precios_planes(conn)
        finally:
            conn.close()
    return jsonify({
        "ok": True,
        "qr_cobro_url": qr_url,
        "banco_info": banco_info,
        "bonos": bonos,
        "precio_pro_bs": pr_planes["pro_final"],
        "precio_plus_bs": pr_planes["plus_final"],
        "precios_planes": pr_planes,
    })


@api_puntos_bp.route("/api/punto/<punto_id>/solicitar-pago", methods=["POST"])
def api_solicitar_pago(punto_id: str):
    pid = punto_id.strip().upper()
    data = request.get_json(silent=True) or {}
    tipo = (data.get("tipo_solicitud") or "RECARGA").strip().upper()
    if tipo not in ("RECARGA", "RENOVACION", "UPGRADE_PRO", "UPGRADE_PLUS"):
        tipo = "RECARGA"
    monto = max(1.0, float(data.get("monto_bs") or 20.0))
    dias = max(1, int(data.get("dias") or 30))
    ref = (data.get("referencia") or "").strip()[:120]

    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            ok_tk, res_tk = _verificar_api_token_punto(conn, pid)
            if not ok_tk:
                return res_tk
            row = res_tk
            p = dict(row)
            if tipo in ("RENOVACION", "UPGRADE_PRO", "UPGRADE_PLUS"):
                dias = 30
                if tipo == "UPGRADE_PLUS":
                    costo_fijo = _precio_plan(conn, "SUSCRIPCION_PLUS")
                elif tipo == "UPGRADE_PRO":
                    costo_fijo = _precio_plan(conn, "SUSCRIPCION_PRO")
                else:
                    costo_fijo = _precio_plan(conn, str(p.get("tipo_plan") or "SUSCRIPCION_PRO"))
                    if costo_fijo <= 0.0:
                        costo_fijo = float(p.get("plan_costo_bs") or 100.0)
                monto = round(costo_fijo * (dias / 30.0), 2) if dias >= 30 else costo_fijo
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO solicitudes_pago (punto_id, tipo_solicitud, monto_bs, dias, referencia, estado, pasarela_origen, creado_en) VALUES (?, ?, ?, ?, ?, 'PENDIENTE', 'QR_ESTATICO', ?)",
                (pid, tipo, monto, dias, ref, _ahora_bo_str()),
            )
            sol_id = cur.lastrowid
            conn.commit()
            _enviar_telegram_solicitud(conn, sol_id, p, tipo, monto, dias, ref)
        finally:
            conn.close()
    return jsonify({"ok": True, "solicitud_id": sol_id, "estado": "PENDIENTE"})


@api_puntos_bp.route("/api/punto/<punto_id>/solicitud-estado/<int:sol_id>", methods=["GET"])
def api_solicitud_estado(punto_id: str, sol_id: int):
    pid = punto_id.strip().upper()
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            ok_tk, res_tk = _verificar_api_token_punto(conn, pid)
            if not ok_tk:
                return res_tk
            row = conn.execute("SELECT id, estado, monto_bs, tipo_solicitud FROM solicitudes_pago WHERE id = ? AND punto_id = ?", (sol_id, pid)).fetchone()
            if not row:
                return jsonify({"ok": False, "error": "No encontrada"}), 404
            return jsonify({"ok": True, **dict(row)})
        finally:
            conn.close()


@api_puntos_bp.route("/api/punto/<punto_id>/reporte")
def api_punto_reporte(punto_id: str):
    pid = punto_id.strip().upper()
    periodo, desde, hasta = _resolver_rango_fechas(
        request.args.get("periodo") or "hoy",
        (request.args.get("desde") or "").strip(),
        (request.args.get("hasta") or "").strip(),
    )
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            ok_tk, res_tk = _verificar_api_token_punto(conn, pid)
            if not ok_tk:
                return res_tk
            if desde and hasta:
                rows = conn.execute(
                    "SELECT * FROM comisiones_nube WHERE punto_id = ? AND creado_en >= ? AND creado_en <= ? ORDER BY id DESC",
                    (pid, f"{desde} 00:00:00", f"{hasta} 23:59:59"),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM comisiones_nube WHERE punto_id = ? ORDER BY id DESC", (pid,)).fetchall()
        finally:
            conn.close()

    hojas_tot, cobrado_tot, efectivo_bs, qr_bs, pedidos = 0, 0.0, 0.0, 0.0, 0
    por_dia = {}
    for row_r in rows:
        r = dict(row_r)
        if not _fecha_en_rango(r.get("creado_en"), desde, hasta):
            continue
        h = int(r.get("hojas_totales") or 0)
        m = float(r.get("monto_cobrado_punto") or 0.0)
        mp = (r.get("metodo_pago") or "efectivo").lower()
        dia = str(r.get("creado_en"))[:10]
        hojas_tot += h
        cobrado_tot += m
        pedidos += 1
        if mp == "qr":
            qr_bs += m
        else:
            efectivo_bs += m
        d = por_dia.setdefault(dia, {"fecha": dia, "pedidos": 0, "hojas": 0, "cobrado_bs": 0.0})
        d["pedidos"] += 1
        d["hojas"] += h
        d["cobrado_bs"] = round(d["cobrado_bs"] + m, 2)

    return jsonify({
        "ok": True,
        "origen": "nube",
        "periodo": periodo,
        "desde": desde,
        "hasta": hasta,
        "pedidos": pedidos,
        "hojas": hojas_tot,
        "cobrado_bs": round(cobrado_tot, 2),
        "efectivo_bs": round(efectivo_bs, 2),
        "qr_bs": round(qr_bs, 2),
        "dias": sorted(por_dia.values(), key=lambda x: x["fecha"], reverse=True),
    })


@api_puntos_bp.route("/api/punto/<punto_id>/resumen-remoto")
def api_punto_resumen_remoto(punto_id: str):
    pid = punto_id.strip().upper()
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            ok_tk, res_tk = _verificar_api_token_punto(conn, pid)
            if not ok_tk:
                return res_tk
            p = _evaluar_vigencia_punto(conn, res_tk)
            hoy_pref = datetime.now().strftime("%Y-%m-%d")
            rows_hoy = conn.execute(
                "SELECT hojas_totales, monto_cobrado_punto, metodo_pago, creado_en FROM comisiones_nube WHERE punto_id = ? AND creado_en >= ? ORDER BY id DESC",
                (pid, f"{hoy_pref} 00:00:00"),
            ).fetchall()
            rows_ult = conn.execute(
                "SELECT hojas_totales, monto_cobrado_punto, metodo_pago, creado_en FROM comisiones_nube WHERE punto_id = ? ORDER BY id DESC LIMIT 10",
                (pid,),
            ).fetchall()
        finally:
            conn.close()

    com_hoja = round(float(p.get("comision_por_hoja_bs") or 0.0) or 0.20, 2)
    if com_hoja <= 0:
        com_hoja = 0.20
    cred_bs = float(p.get("credito_disponible") or 0.0)
    creditos_hojas = max(0, int((cred_bs + 1e-6) / com_hoja))

    pedidos_hoy, hojas_hoy, cobrado_hoy, ef_hoy, qr_hoy = 0, 0, 0.0, 0.0, 0.0
    for r in rows_hoy:
        d = dict(r)
        h = int(d.get("hojas_totales") or 0)
        m = float(d.get("monto_cobrado_punto") or 0.0)
        mp = (d.get("metodo_pago") or "efectivo").lower()
        pedidos_hoy += 1
        hojas_hoy += h
        cobrado_hoy += m
        if mp == "qr":
            qr_hoy += m
        else:
            ef_hoy += m

    ultimos = []
    for r in rows_ult:
        d = dict(r)
        ultimos.append({
            "hojas": int(d.get("hojas_totales") or 0),
            "monto": round(float(d.get("monto_cobrado_punto") or 0.0), 2),
            "metodo_pago": (d.get("metodo_pago") or "efectivo").lower(),
            "fecha": str(d.get("creado_en") or "")[:16],
        })

    en_linea = False
    ult_lat = str(p.get("ultimo_latido") or "")
    if ult_lat:
        try:
            dt_l = datetime.strptime(ult_lat[:19], "%Y-%m-%d %H:%M:%S")
            en_linea = (datetime.now() - dt_l).total_seconds() <= 90
        except Exception:
            en_linea = False

    return jsonify({
        "ok": True,
        "punto_id": pid,
        "nombre": p.get("nombre") or pid,
        "en_linea": en_linea,
        "ultimo_latido": ult_lat[:16] if ult_lat else "—",
        "tipo_plan": p.get("tipo_plan") or "COMISION",
        "estado": p.get("estado") or "ACTIVO",
        "suspendido": bool(p.get("suspendido")),
        "credito_disponible": round(cred_bs, 2),
        "comision_por_hoja_bs": com_hoja,
        "creditos_hojas": creditos_hojas,
        "plan_expira": p.get("plan_expira") or "",
        "dias_restantes": int(p.get("dias_restantes") or 0),
        "pedidos_hoy": pedidos_hoy,
        "hojas_hoy": hojas_hoy,
        "cobrado_hoy_bs": round(cobrado_hoy, 2),
        "efectivo_hoy_bs": round(ef_hoy, 2),
        "qr_hoy_bs": round(qr_hoy, 2),
        "ultimos": ultimos,
    })
