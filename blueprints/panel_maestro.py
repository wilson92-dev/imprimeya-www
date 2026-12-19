from flask import Blueprint
from nube_core import *

panel_maestro_bp = Blueprint("panel_maestro_bp", __name__)

@panel_maestro_bp.route("/")
@panel_maestro_bp.route("/login-maestro", methods=["GET", "POST"])
def login_maestro():
    error = None
    if request.method == "POST":
        ip = _ip_cliente_real()
        ok_rl, seg = _verificar_rate_limit_maestro(ip)
        if not ok_rl:
            return render_template("login_maestro.html", error=f"Demasiados intentos fallidos. Espera {max(1, seg // 60)} min."), 429
        if (request.form.get("usuario") or "").strip() == MAESTRO_USER and (request.form.get("password") or "") == MAESTRO_PASS:
            _limpiar_fallos_maestro(ip)
            session["maestro_autenticado"] = True
            return redirect(url_for("panel_maestro_bp.panel_maestro"))
        _registrar_fallo_maestro(ip)
        error = "Credenciales de Panel Maestro incorrectas."
    return render_template("login_maestro.html", error=error)


@panel_maestro_bp.route("/logout-maestro")
def logout_maestro():
    session.pop("maestro_autenticado", None)
    return redirect(url_for("panel_maestro_bp.login_maestro"))


@panel_maestro_bp.route("/panel-maestro", methods=["GET", "POST"])
@maestro_requerido
def panel_maestro():
    q = (request.args.get("q") or "").strip().lower()
    filtro = (request.args.get("filtro") or "todos").strip().lower()
    try:
        page = max(1, int(request.args.get("page") or 1))
    except ValueError:
        page = 1
    por_pagina = 25

    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            filas = conn.execute("SELECT * FROM puntos ORDER BY punto_id ASC").fetchall()
            todos = [_evaluar_vigencia_punto(conn, r) for r in filas]
            comision_basico_bs = round(sum(float(p.get("comision_acumulada_bs") or 0.0) for p in todos), 2)
            suscripciones_total_bs = round(sum(float(p.get("total_suscripcion_bs") or 0.0) for p in todos), 2)
            total_general_bs = round(comision_basico_bs + suscripciones_total_bs, 2)
            pagos_pendientes = conn.execute("SELECT COUNT(*) AS c FROM solicitudes_pago WHERE estado = 'PENDIENTE'").fetchone()["c"]
            pr_planes = _precios_planes(conn)
        finally:
            conn.close()

    total_puntos = len(todos)
    total_online = sum(1 for p in todos if p.get("en_linea"))
    total_alerta = sum(1 for p in todos if p.get("estado") != "ACTIVO" or (p.get("es_suscripcion") and p.get("dias_restantes") is not None and p.get("dias_restantes") <= 5))

    filtrados = []
    for p in todos:
        if q:
            haystack = f"{p.get('punto_id','')} {p.get('nombre','')} {p.get('usuario','')} {p.get('zona','')} {p.get('telefono_dueno','')}".lower()
            if q not in haystack:
                continue
        if filtro == "online" and not p.get("en_linea"):
            continue
        elif filtro == "por_vencer" and not (p.get("es_suscripcion") and p.get("dias_restantes") is not None and p.get("dias_restantes") <= 5):
            continue
        elif filtro == "suspendidos" and p.get("estado") == "ACTIVO":
            continue
        elif filtro == "basico" and p.get("es_suscripcion"):
            continue
        elif filtro == "pro" and p.get("tipo_plan") != "SUSCRIPCION_PRO":
            continue
        elif filtro == "plus" and p.get("tipo_plan") != "SUSCRIPCION_PLUS":
            continue
        filtrados.append(p)

    total_filtrados = len(filtrados)
    total_paginas = max(1, (total_filtrados + por_pagina - 1) // por_pagina)
    page = min(page, total_paginas)
    ini = (page - 1) * por_pagina
    puntos_pag = filtrados[ini:ini + por_pagina]

    return render_template(
        "panel_maestro.html",
        puntos=puntos_pag,
        comision_basico_bs=comision_basico_bs,
        suscripciones_total_bs=suscripciones_total_bs,
        total_general_bs=total_general_bs,
        q=request.args.get("q") or "",
        filtro=filtro,
        page=page,
        total_paginas=total_paginas,
        total_puntos=total_puntos,
        total_filtrados=total_filtrados,
        total_online=total_online,
        total_alerta=total_alerta,
        pagos_pendientes=pagos_pendientes,
        precios_planes=pr_planes,
        msg=request.args.get("msg"),
    )


@panel_maestro_bp.route("/panel-maestro/pagos", methods=["GET", "POST"])
@maestro_requerido
def panel_maestro_pagos():
    msg = request.args.get("msg") or ""
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            if request.method == "POST":
                accion = request.form.get("accion") or ""
                if accion == "config":
                    archivo = request.files.get("qr_archivo")
                    qr_url = (request.form.get("qr_cobro_url") or "").strip()
                    if archivo and archivo.filename:
                        raw_qr = archivo.read()
                        if raw_qr:
                            ext_q = os.path.splitext(archivo.filename)[1].lower().lstrip(".")
                            mime_q = "image/png" if ext_q == "png" else ("image/webp" if ext_q == "webp" else "image/jpeg")
                            qr_url = f"data:{mime_q};base64,{base64.b64encode(raw_qr).decode('ascii')}"
                    _guardar_cfg_maestro(conn, "qr_cobro_url", qr_url)
                    _guardar_cfg_maestro(conn, "banco_info", (request.form.get("banco_info") or "").strip())
                    _guardar_cfg_maestro(conn, "telegram_bot_token", (request.form.get("telegram_bot_token") or "").strip())
                    _guardar_cfg_maestro(conn, "telegram_chat_id", (request.form.get("telegram_chat_id") or "").strip())
                    _guardar_cfg_maestro(conn, "whatsapp_numero_publico", (request.form.get("whatsapp_numero_publico") or "").strip())
                    _guardar_cfg_maestro(conn, "whatsapp_phone_id", (request.form.get("whatsapp_phone_id") or "").strip())
                    _guardar_cfg_maestro(conn, "whatsapp_token", (request.form.get("whatsapp_token") or "").strip())
                    _guardar_cfg_maestro(conn, "whatsapp_verify_token", (request.form.get("whatsapp_verify_token") or "").strip())
                    _guardar_cfg_maestro(conn, "red_whatsapp", (request.form.get("red_whatsapp") or "").strip())
                    _guardar_cfg_maestro(conn, "red_tiktok", (request.form.get("red_tiktok") or "").strip())
                    _guardar_cfg_maestro(conn, "red_facebook", (request.form.get("red_facebook") or "").strip())
                    _guardar_cfg_maestro(conn, "red_instagram", (request.form.get("red_instagram") or "").strip())
                    _guardar_cfg_maestro(conn, "red_youtube", (request.form.get("red_youtube") or "").strip())
                    com_in = (request.form.get("comision_por_hoja_bs") or "").strip()
                    if com_in:
                        try:
                            _guardar_cfg_maestro(conn, "comision_por_hoja_bs", f"{max(0.01, float(com_in)):.2f}")
                        except ValueError:
                            pass
                    conn.commit()
                    tok = _obtener_cfg_maestro(conn, "telegram_bot_token")
                    if tok and request.form.get("activar_webhook"):
                        import urllib.request
                        wh_url = request.url_root.rstrip("/") + "/api/telegram/webhook"
                        if wh_url.startswith("http://") and "127.0.0.1" not in wh_url and "localhost" not in wh_url:
                            wh_url = "https://" + wh_url[7:]
                        try:
                            sec_tg = (_obtener_cfg_maestro(conn, "telegram_webhook_secret") or "").strip()
                            if not sec_tg:
                                sec_tg = secrets.token_hex(24)
                                _guardar_cfg_maestro(conn, "telegram_webhook_secret", sec_tg)
                                conn.commit()
                            req = urllib.request.Request(
                                f"https://api.telegram.org/bot{tok}/setWebhook",
                                data=json.dumps({"url": wh_url, "secret_token": sec_tg}).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                                method="POST",
                            )
                            with urllib.request.urlopen(req, timeout=8) as resp_wh:
                                res_wh = json.loads(resp_wh.read().decode("utf-8") or "{}")
                            _registrar_comandos_telegram(tok)
                            if res_wh.get("ok"):
                                msg = f"Configuración guardada y Webhook de Telegram activado ({wh_url})."
                            else:
                                msg = f"Configuración guardada, pero Telegram rechazó el Webhook: {res_wh.get('description', 'error')}"
                        except Exception as e:
                            msg = f"Configuración guardada, pero falló setWebhook: {e}"
                    else:
                        msg = "Configuración de cobro y Telegram guardada."
                elif accion == "probar_bot":
                    ok_t, msg_t = _enviar_telegram_solicitud(
                        conn, 0, {"punto_id": "PRUEBA", "nombre": "Test MoviTek", "telefono_dueno": "—"},
                        "PRUEBA", 50.0, 30, "Prueba de conexión Bot",
                    )
                    msg = ("✅ " + msg_t) if ok_t else ("❌ " + msg_t)
                elif accion == "precios_planes":
                    try:
                        p_pro = max(1.0, round(float(request.form.get("precio_pro_bs") or 100.0), 2))
                        d_pro = min(99.0, max(0.0, round(float(request.form.get("descuento_pro_pct") or 0.0), 2)))
                        p_plus = max(1.0, round(float(request.form.get("precio_plus_bs") or 200.0), 2))
                        d_plus = min(99.0, max(0.0, round(float(request.form.get("descuento_plus_pct") or 0.0), 2)))
                        _guardar_cfg_maestro(conn, "precio_pro_bs", f"{p_pro:.2f}")
                        _guardar_cfg_maestro(conn, "descuento_pro_pct", f"{d_pro:.1f}")
                        _guardar_cfg_maestro(conn, "precio_plus_bs", f"{p_plus:.2f}")
                        _guardar_cfg_maestro(conn, "descuento_plus_pct", f"{d_plus:.1f}")
                        conn.commit()
                        pr_n = _precios_planes(conn)
                        msg = f"✅ Precios actualizados: PRO Bs {pr_n['pro_final']:.2f} | PLUS Bs {pr_n['plus_final']:.2f}."
                    except ValueError:
                        msg = "❌ Valores inválidos para precios de planes."
                elif accion == "actualizacion_cliente":
                    ver_cli = (request.form.get("cliente_version_latest") or "").strip().lstrip("vV")
                    url_cli = (request.form.get("cliente_url_instalador") or "").strip()
                    not_cli = (request.form.get("cliente_notas_version") or "").strip()
                    if ver_cli and url_cli and not url_cli.startswith(("https://", "http://")):
                        msg = "❌ La URL del instalador debe iniciar con https:// o http://."
                    else:
                        _guardar_cfg_maestro(conn, "cliente_version_latest", ver_cli)
                        _guardar_cfg_maestro(conn, "cliente_url_instalador", url_cli)
                        _guardar_cfg_maestro(conn, "cliente_notas_version", not_cli)
                        conn.commit()
                        if ver_cli and url_cli:
                            msg = f"✅ Actualización OTA publicada: v{ver_cli}. Todos los puntos activos verán el botón de 1 clic."
                        else:
                            msg = "✅ Aviso de actualización OTA desactivado."
                elif accion == "bonos":
                    b_data = {
                        "b20": float(request.form.get("b20") or 5),
                        "b50": float(request.form.get("b50") or 8),
                        "b100": float(request.form.get("b100") or 10),
                        "b200": float(request.form.get("b200") or 12),
                        "promo_inicio": (request.form.get("promo_inicio") or "").strip(),
                        "promo_fin": (request.form.get("promo_fin") or "").strip(),
                        "p20": float(request.form.get("p20") or 10),
                        "p50": float(request.form.get("p50") or 15),
                        "p100": float(request.form.get("p100") or 20),
                        "p200": float(request.form.get("p200") or 25),
                    }
                    _guardar_cfg_maestro(conn, "bonos_basico_json", json.dumps(b_data))
                    conn.commit()
                    msg = "Reglas de bonos por fecha actualizadas."
                elif accion in ("aprobar", "rechazar"):
                    sol_id = int(request.form.get("sol_id") or 0)
                    _, msg = _resolver_solicitud_pago(conn, sol_id, accion == "aprobar", "PANEL_WEB")
            solicitudes = [dict(r) for r in conn.execute("SELECT * FROM solicitudes_pago ORDER BY id DESC LIMIT 100").fetchall()]
            cfg = {
                "qr_cobro_url": _obtener_cfg_maestro(conn, "qr_cobro_url", ""),
                "banco_info": _obtener_cfg_maestro(conn, "banco_info", "Transferencia QR Simple · MoviTek Bolivia"),
                "telegram_bot_token": _obtener_cfg_maestro(conn, "telegram_bot_token", ""),
                "telegram_chat_id": _obtener_cfg_maestro(conn, "telegram_chat_id", ""),
                "whatsapp_numero_publico": _obtener_cfg_maestro(conn, "whatsapp_numero_publico", ""),
                "whatsapp_phone_id": _obtener_cfg_maestro(conn, "whatsapp_phone_id", ""),
                "whatsapp_token": _obtener_cfg_maestro(conn, "whatsapp_token", ""),
                "whatsapp_verify_token": _obtener_cfg_maestro(conn, "whatsapp_verify_token", ""),
                "red_whatsapp": _obtener_cfg_maestro(conn, "red_whatsapp", ""),
                "red_tiktok": _obtener_cfg_maestro(conn, "red_tiktok", ""),
                "red_facebook": _obtener_cfg_maestro(conn, "red_facebook", ""),
                "red_instagram": _obtener_cfg_maestro(conn, "red_instagram", ""),
                "red_youtube": _obtener_cfg_maestro(conn, "red_youtube", ""),
                "comision_por_hoja_bs": f"{_comision_por_hoja(conn):.2f}",
                "cliente_version_latest": _obtener_cfg_maestro(conn, "cliente_version_latest", ""),
                "cliente_url_instalador": _obtener_cfg_maestro(conn, "cliente_url_instalador", ""),
                "cliente_notas_version": _obtener_cfg_maestro(conn, "cliente_notas_version", ""),
            }
            bonos_cfg = _obtener_bonos_vigentes(conn)
            pr_planes = _precios_planes(conn)
        finally:
            conn.close()
    return render_template("panel_pagos.html", solicitudes=solicitudes, cfg=cfg, bonos=bonos_cfg, precios_planes=pr_planes, msg=msg)


@panel_maestro_bp.route("/panel-maestro/punto/<punto_id>", methods=["GET", "POST"])
@maestro_requerido
def diagnostico_punto(punto_id: str):
    pid = punto_id.strip().upper()
    msg = request.args.get("msg") or ""
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            if request.method == "POST":
                accion_d = (request.form.get("accion") or "datos").strip()
                if accion_d == "reset_pass":
                    nueva_pw = (request.form.get("nueva_password") or "").strip()
                    if not nueva_pw:
                        nueva_pw = secrets.token_urlsafe(6)[:8]
                    if len(nueva_pw) < 6:
                        msg = "❌ La nueva contraseña debe tener al menos 6 caracteres."
                    else:
                        conn.execute(
                            "UPDATE puntos SET password_hash = ?, password_visible = '', sesion_version = COALESCE(sesion_version, 1) + 1 WHERE punto_id = ?",
                            (generate_password_hash(nueva_pw), pid),
                        )
                        conn.commit()
                        msg = f"🔑 Nueva contraseña generada para {pid}: {nueva_pw} (cópiala ahora y pásala al dueño; no se volverá a mostrar)."
                elif accion_d == "cambiar_tarifa":
                    try:
                        nueva_tar = max(0.01, round(float(request.form.get("comision_por_hoja_bs") or 0.20), 2))
                    except ValueError:
                        nueva_tar = 0.20
                    conn.execute(
                        "UPDATE puntos SET comision_por_hoja_bs = ? WHERE punto_id = ?",
                        (nueva_tar, pid),
                    )
                    conn.commit()
                    cr_5 = int((5.0 + 1e-6) / nueva_tar)
                    msg = f"✅ Tarifa de {pid} actualizada a Bs {nueva_tar:.2f}/hoja (Bs 5 = {cr_5} créditos)."
                elif accion_d == "cambiar_plan":
                    nuevo_plan = (request.form.get("tipo_plan") or "COMISION").strip().upper()
                    if nuevo_plan not in ("COMISION", "SUSCRIPCION_PRO", "SUSCRIPCION_PLUS"):
                        nuevo_plan = "COMISION"
                    dias_p = max(1, int(request.form.get("dias") or 30))
                    monto_p = max(0.0, float(request.form.get("monto_bs") or 0))
                    if nuevo_plan == "COMISION":
                        conn.execute(
                            "UPDATE puntos SET tipo_plan = 'COMISION', max_impresoras = 1, plan_costo_bs = 0.0, estado = 'ACTIVO' WHERE punto_id = ?",
                            (pid,),
                        )
                        conn.commit()
                        msg = f"✅ {pid} cambiado a Plan Básico (Comisión, 1 impresora)."
                    else:
                        max_imp_n = 10 if nuevo_plan == "SUSCRIPCION_PLUS" else 5
                        costo_n = monto_p if monto_p > 0 else _precio_plan(conn, nuevo_plan)
                        hoy_n = datetime.now()
                        ini_n = hoy_n.strftime("%Y-%m-%d")
                        exp_n = (hoy_n + timedelta(days=dias_p)).strftime("%Y-%m-%d")
                        conn.execute(
                            """
                            UPDATE puntos
                            SET tipo_plan = ?, max_impresoras = ?, plan_costo_bs = ?,
                                plan_inicio = ?, plan_expira = ?,
                                total_suscripcion_bs = COALESCE(total_suscripcion_bs, 0) + ?,
                                estado = 'ACTIVO'
                            WHERE punto_id = ?
                            """,
                            (nuevo_plan, max_imp_n, costo_n, ini_n, exp_n, monto_p, pid),
                        )
                        conn.execute(
                            "INSERT INTO pagos_suscripcion (punto_id, tipo_plan, monto_bs, dias, fecha_inicio, fecha_expira, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (pid, nuevo_plan, monto_p, dias_p, ini_n, exp_n, _ahora_bo_str()),
                        )
                        conn.commit()
                        nom_p = "Plus (10 imp.)" if nuevo_plan == "SUSCRIPCION_PLUS" else "Pro (5 imp.)"
                        msg = f"✅ {pid} pasado a Plan {nom_p} por {dias_p} días (vence {exp_n})."
                else:
                    conn.execute(
                        "UPDATE puntos SET nombre = ?, telefono_dueno = ?, direccion = ?, zona = ?, maps_url = ? WHERE punto_id = ?",
                        (
                            (request.form.get("nombre") or "").strip(),
                            (request.form.get("telefono_dueno") or "").strip(),
                            (request.form.get("direccion") or "").strip(),
                            (request.form.get("zona") or "").strip(),
                            (request.form.get("maps_url") or "").strip(),
                            pid,
                        ),
                    )
                    conn.commit()
                    msg = "Datos de ubicación y contacto actualizados."
            row = conn.execute("SELECT * FROM puntos WHERE punto_id = ?", (pid,)).fetchone()
            if not row:
                return redirect(url_for("panel_maestro_bp.panel_maestro", msg=f"Punto {pid} no encontrado."))
            p = _evaluar_vigencia_punto(conn, row)
            try:
                diag = json.loads(p.get("ultimo_diagnostico_json") or "{}")
            except Exception:
                diag = {}
            pr_planes = _precios_planes(conn)
        finally:
            conn.close()
    return render_template("panel_punto_detalle.html", p=p, diag=diag, precios_planes=pr_planes, msg=msg)


@panel_maestro_bp.route("/panel-maestro/puntos/crear", methods=["POST"])
@maestro_requerido
def crear_punto():
    pid = (request.form.get("punto_id") or "").strip().upper()
    nombre = (request.form.get("nombre") or pid).strip()
    usuario = (request.form.get("usuario") or "").strip().lower()
    password = request.form.get("password") or ""
    tipo_plan = (request.form.get("tipo_plan") or "COMISION").strip().upper()
    max_imp = 10 if tipo_plan == "SUSCRIPCION_PLUS" else (5 if tipo_plan == "SUSCRIPCION_PRO" else 1)
    if not pid or not usuario or not password or usuario in {"admin", "administrador"}:
        return redirect(url_for("panel_maestro_bp.panel_maestro", msg="Datos inválidos para crear punto."))

    es_sub = tipo_plan.startswith("SUSCRIPCION")
    raw_costo = (request.form.get("plan_costo_bs") or "").strip()
    raw_dias = (request.form.get("dias_plan") or "").strip()
    try:
        dias_plan = max(1, int(raw_dias)) if raw_dias != "" else 5
    except ValueError:
        dias_plan = 5
    es_prueba = es_sub and dias_plan <= 7

    hoy = _hoy_bo()
    plan_inicio = hoy.isoformat() if es_sub else ""
    plan_expira = (hoy + timedelta(days=dias_plan)).isoformat() if es_sub else ""
    saldo_ini = 0.0 if es_sub else 20.0

    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            costo_tarifa = _precio_plan(conn, tipo_plan) if es_sub else 0.0
            try:
                plan_costo = max(0.0, float(raw_costo)) if raw_costo != "" else costo_tarifa
            except ValueError:
                plan_costo = costo_tarifa
            total_sub = 0.0 if es_prueba else (plan_costo if es_sub else 0.0)
            conn.execute(
                """
                INSERT INTO puntos (
                    punto_id, nombre, usuario, password_hash, password_visible, estado,
                    tipo_plan, max_impresoras, saldo_pagado, credito_bono, credito_disponible,
                    plan_costo_bs, plan_inicio, plan_expira, total_suscripcion_bs,
                    telefono_dueno, direccion, zona, maps_url, api_token, comision_por_hoja_bs
                ) VALUES (?, ?, ?, ?, ?, 'ACTIVO', ?, ?, ?, 0.0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid, nombre, usuario, generate_password_hash(password), '',
                    tipo_plan, max_imp, saldo_ini, saldo_ini,
                    plan_costo if es_sub else 0.0, plan_inicio, plan_expira, total_sub,
                    (request.form.get("telefono_dueno") or "").strip(),
                    (request.form.get("direccion") or "").strip(),
                    (request.form.get("zona") or "").strip(),
                    (request.form.get("maps_url") or "").strip(),
                    secrets.token_hex(16),
                    max(0.01, float(request.form.get("comision_por_hoja_bs") or _comision_por_hoja(conn))),
                ),
            )
            if es_sub and not es_prueba and total_sub > 0:
                conn.execute(
                    "INSERT INTO pagos_suscripcion (punto_id, tipo_plan, monto_bs, dias, fecha_inicio, fecha_expira, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (pid, tipo_plan, total_sub, dias_plan, plan_inicio, plan_expira, _ahora_bo_str()),
                )
            conn.commit()
        finally:
            conn.close()
    return redirect(url_for("panel_maestro_bp.panel_maestro", msg=f"Punto {pid} ({tipo_plan}) creado con éxito."))


@panel_maestro_bp.route("/panel-maestro/puntos/<punto_id>/tarifa", methods=["POST"])
@maestro_requerido
def actualizar_tarifa_punto(punto_id: str):
    pid = punto_id.strip().upper()
    try:
        nueva_tar = max(0.01, round(float(request.form.get("comision_por_hoja_bs") or 0.20), 2))
    except ValueError:
        nueva_tar = 0.20
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            conn.execute("UPDATE puntos SET comision_por_hoja_bs = ? WHERE punto_id = ?", (nueva_tar, pid))
            conn.commit()
        finally:
            conn.close()
    cr_5 = int((5.0 + 1e-6) / nueva_tar)
    return redirect(url_for("panel_maestro_bp.panel_maestro", msg=f"Tarifa de {pid} actualizada a Bs {nueva_tar:.2f}/hoja (Bs 5 = {cr_5} créditos)."))


@panel_maestro_bp.route("/panel-maestro/recargar", methods=["POST"])
@maestro_requerido
def recargar_punto():
    pid = (request.form.get("punto_id") or "").strip().upper()
    monto = max(0.0, float(request.form.get("monto") or 0.0))
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            tasa_bono, bono = _calcular_bono_basico(conn, monto)
            total_credito = round(monto + bono, 2)
            row = conn.execute("SELECT tipo_plan, comision_por_hoja_bs FROM puntos WHERE punto_id = ?", (pid,)).fetchone()
            if not row:
                return redirect(url_for("panel_maestro_bp.panel_maestro", msg=f"Punto {pid} no encontrado."))
            if str(row["tipo_plan"] or "").upper().startswith("SUSCRIPCION"):
                return redirect(url_for("panel_maestro_bp.panel_maestro", msg=f"{pid} es plan Pro/Plus: no usa recargas, usa Renovar Plan."))
            conn.execute(
                "UPDATE puntos SET saldo_pagado = saldo_pagado + ?, credito_bono = credito_bono + ?, credito_disponible = credito_disponible + ? WHERE punto_id = ?",
                (monto, bono, total_credito, pid),
            )
            conn.execute(
                "INSERT INTO movimientos_credito (punto_id, tipo, monto_pagado, bono_otorgado, nota) VALUES (?, 'RECARGA', ?, ?, ?)",
                (pid, monto, bono, f"Bono {int(tasa_bono * 100)}%"),
            )
            conn.commit()
        finally:
            conn.close()
        com_pt = float(row["comision_por_hoja_bs"] or 0) or 0.20
    cr_eq = int(round(total_credito / com_pt))
    return redirect(url_for("panel_maestro_bp.panel_maestro", msg=f"Recarga Bs {monto:.2f} (+{cr_eq} créditos/hojas a Bs {com_pt:.2f}/hoja) aplicada a {pid}."))


@panel_maestro_bp.route("/panel-maestro/puntos/<punto_id>/eliminar", methods=["POST"])
@maestro_requerido
def eliminar_punto(punto_id: str):
    pid = punto_id.strip().upper()
    rutas_borrar = []
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            for r in conn.execute("SELECT archivo_ruta FROM trabajos_nube WHERE punto_id = ?", (pid,)).fetchall():
                if r["archivo_ruta"]:
                    rutas_borrar.append(r["archivo_ruta"])
            conn.execute("DELETE FROM trabajos_nube WHERE punto_id = ?", (pid,))
            conn.execute("DELETE FROM movimientos_credito WHERE punto_id = ?", (pid,))
            conn.execute("DELETE FROM comisiones_nube WHERE punto_id = ?", (pid,))
            conn.execute("DELETE FROM pagos_suscripcion WHERE punto_id = ?", (pid,))
            conn.execute("DELETE FROM puntos WHERE punto_id = ?", (pid,))
            conn.commit()
        finally:
            conn.close()
    for ruta in rutas_borrar:
        if os.path.exists(ruta):
            try:
                os.remove(ruta)
            except OSError:
                pass
    return redirect(url_for("panel_maestro_bp.panel_maestro", msg=f"Punto {pid} eliminado definitivamente."))


@panel_maestro_bp.route("/panel-maestro/puntos/<punto_id>/liberar-sesion", methods=["POST"])
@maestro_requerido
def liberar_sesion_punto(punto_id: str):
    pid = punto_id.strip().upper()
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            conn.execute("UPDATE puntos SET sesion_version = COALESCE(sesion_version, 1) + 1 WHERE punto_id = ?", (pid,))
            conn.commit()
        finally:
            conn.close()
    return redirect(url_for("panel_maestro_bp.panel_maestro", msg=f"Sesiones y dispositivos de {pid} liberados."))


@panel_maestro_bp.route("/panel-maestro/publicidad")
@maestro_requerido
def panel_publicidad():
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            campanas = [dict(r) for r in conn.execute("SELECT * FROM publicidad_nube ORDER BY id DESC").fetchall()]
        finally:
            conn.close()
    return render_template("panel_publicidad.html", campanas=campanas)


@panel_maestro_bp.route("/panel-maestro/publicidad/guardar", methods=["POST"])
@maestro_requerido
def guardar_publicidad():
    titulo = (request.form.get("titulo") or "").strip()
    mensaje = (request.form.get("mensaje") or "").strip()
    categoria = (request.form.get("categoria") or "General").strip()
    ubicacion = (request.form.get("ubicacion") or "TODOS").strip().upper()
    url_media = (request.form.get("url_media") or "").strip()
    archivo = request.files.get("archivo_media")
    if archivo and archivo.filename:
        nombre = secure_filename(archivo.filename)
        archivo.save(os.path.join(MEDIA_PUB_DIR, nombre))
        url_media = f"/static/media_pub/{nombre}"

    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            conn.execute(
                "INSERT INTO publicidad_nube (titulo, mensaje, categoria, ubicacion, url_media, html_custom, css_custom, js_custom, activa) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
                (titulo, mensaje, categoria, ubicacion, url_media, request.form.get("html_custom") or "", request.form.get("css_custom") or "", ""),
            )
            conn.commit()
        finally:
            conn.close()
    return redirect(url_for("panel_maestro_bp.panel_publicidad"))


@panel_maestro_bp.route("/panel-maestro/publicidad/<int:pub_id>/eliminar", methods=["POST"])
@maestro_requerido
def eliminar_publicidad(pub_id: int):
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            conn.execute("DELETE FROM publicidad_nube WHERE id = ?", (pub_id,))
            conn.commit()
        finally:
            conn.close()
    return redirect(url_for("panel_maestro_bp.panel_publicidad"))


@panel_maestro_bp.route("/panel-maestro/plantillas")
@maestro_requerido
def panel_plantillas():
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            plantillas = [dict(r) for r in conn.execute("SELECT * FROM plantillas_nube ORDER BY por_hoja ASC, id ASC").fetchall()]
        finally:
            conn.close()
    return render_template("panel_plantillas.html", plantillas=plantillas, msg=request.args.get("msg"))


@panel_maestro_bp.route("/panel-maestro/plantillas/guardar", methods=["POST"])
@maestro_requerido
def guardar_plantilla():
    codigo = (request.form.get("codigo") or "").strip().lower().replace(" ", "_")
    nombre = (request.form.get("nombre") or "").strip()
    filas = max(1, min(8, int(request.form.get("filas") or 1)))
    columnas = max(1, min(8, int(request.form.get("columnas") or 1)))
    por_hoja = filas * columnas
    orientacion = "horizontal" if (request.form.get("orientacion") or "").strip().lower() == "horizontal" else "vertical"
    margen = max(0.0, min(20.0, float(request.form.get("margen_pct") or 4.0)))
    espacio = max(0.0, min(15.0, float(request.form.get("espacio_pct") or 3.0)))
    if not codigo or not nombre:
        return redirect(url_for("panel_maestro_bp.panel_plantillas", msg="Código y nombre son obligatorios."))
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            conn.execute(
                """
                INSERT INTO plantillas_nube (codigo, nombre, filas, columnas, por_hoja, orientacion, margen_pct, espacio_pct, activa)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(codigo) DO UPDATE SET
                    nombre = excluded.nombre, filas = excluded.filas, columnas = excluded.columnas,
                    por_hoja = excluded.por_hoja, orientacion = excluded.orientacion,
                    margen_pct = excluded.margen_pct, espacio_pct = excluded.espacio_pct, activa = 1
                """,
                (codigo, nombre, filas, columnas, por_hoja, orientacion, margen, espacio),
            )
            conn.commit()
        finally:
            conn.close()
    return redirect(url_for("panel_maestro_bp.panel_plantillas", msg=f"Plantilla '{nombre}' guardada y lista para sincronizar."))


@panel_maestro_bp.route("/panel-maestro/plantillas/<int:tpl_id>/eliminar", methods=["POST"])
@maestro_requerido
def eliminar_plantilla(tpl_id: int):
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            conn.execute("DELETE FROM plantillas_nube WHERE id = ?", (tpl_id,))
            conn.commit()
        finally:
            conn.close()
    return redirect(url_for("panel_maestro_bp.panel_plantillas", msg="Plantilla eliminada."))


@panel_maestro_bp.route("/api/maestro/puntos-estado")
@maestro_requerido
def api_maestro_puntos_estado():
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            filas = conn.execute("SELECT * FROM puntos ORDER BY punto_id ASC").fetchall()
            out = []
            for r in filas:
                p = _evaluar_vigencia_punto(conn, r)
                out.append({
                    "punto_id": p["punto_id"],
                    "en_linea": bool(p["en_linea"]),
                    "ip_local": p.get("ip_local") or "",
                    "estado": p["estado"],
                })
            return jsonify({"ok": True, "puntos": out})
        finally:
            conn.close()


@panel_maestro_bp.route("/panel-maestro/reportes")
@maestro_requerido
def panel_reportes():
    periodo, desde, hasta = _resolver_rango_fechas(
        request.args.get("periodo") or "hoy",
        (request.args.get("desde") or "").strip(),
        (request.args.get("hasta") or "").strip(),
    )
    plan_filtro = (request.args.get("plan") or "TODOS").strip().upper()
    punto_filtro = (request.args.get("punto_id") or "").strip().upper()
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            resumen, detalle, total_puntos = _construir_reporte_maestro(conn, periodo, desde, hasta, plan_filtro, punto_filtro)
        finally:
            conn.close()
    return render_template(
        "panel_reportes.html",
        periodo=periodo, desde=desde, hasta=hasta,
        plan_filtro=plan_filtro, punto_filtro=punto_filtro,
        resumen=resumen, detalle_puntos=detalle, total_puntos=total_puntos,
    )


@panel_maestro_bp.route("/panel-maestro/reportes.csv")
@maestro_requerido
def panel_reportes_csv():
    periodo, desde, hasta = _resolver_rango_fechas(
        request.args.get("periodo") or "hoy",
        (request.args.get("desde") or "").strip(),
        (request.args.get("hasta") or "").strip(),
    )
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            resumen, detalle, _ = _construir_reporte_maestro(conn, periodo, desde, hasta, (request.args.get("plan") or "TODOS"), (request.args.get("punto_id") or ""))
        finally:
            conn.close()
    lineas = ["Punto,Nombre,Hojas,Cobrado Tienda (Bs),Comision MoviTek (Bs),Suscripcion MoviTek (Bs),Total MoviTek (Bs)"]
    for d in detalle:
        tot = d["comision_bs"] + d["suscripcion_bs"]
        lineas.append(f'{d["punto_id"]},"{d["nombre"]}",{d["hojas"]},{d["ventas_bs"]:.2f},{d["comision_bs"]:.2f},{d["suscripcion_bs"]:.2f},{tot:.2f}')
    lineas.append(f'TOTAL GENERAL,,{resumen["hojas"]},{resumen["ventas_tiendas_bs"]:.2f},{resumen["comisiones_bs"]:.2f},{resumen["suscripciones_bs"]:.2f},{resumen["total_movitek_bs"]:.2f}')
    csv_data = "\n".join(lineas)
    d_clean = re.sub(r"[^0-9-]", "", str(desde or ""))[:10]
    h_clean = re.sub(r"[^0-9-]", "", str(hasta or ""))[:10]
    return Response(csv_data, mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename=reporte_movitek_{d_clean}_{h_clean}.csv"})


