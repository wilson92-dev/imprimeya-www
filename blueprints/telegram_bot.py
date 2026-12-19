import shlex
import datetime as _dt
import html
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from flask import Blueprint, jsonify, request

from nube_core import (
    NUBE_DB_LOCK,
    TZ_BOLIVIA,
    _calcular_bono_basico,
    _precios_planes,
    _precio_plan,
    _construir_reporte_maestro,
    _enviar_telegram_texto,
    _guardar_cfg_maestro,
    _ahora_bo_str, _hoy_bo,
    _obtener_cfg_maestro,
    _parse_fecha,
    _resolver_rango_fechas,
    _resolver_solicitud_pago,
    _validar_promo,
    get_nube_db,
)

telegram_bp = Blueprint("telegram_bp", __name__)
_MONITOR_INICIADO = False
_MONITOR_LOCK = threading.Lock()


def _normalizar_tel_bo(tel_raw: str) -> str:
    dig = re.sub(r"\D", "", str(tel_raw or ""))
    if len(dig) == 8 and dig[0] in ("6", "7"):
        return "591" + dig
    return dig


def _enviar_recordatorio_dueno(conn, pid_q: str) -> tuple[bool, str, str]:
    row = conn.execute(
        "SELECT punto_id, nombre, tipo_plan, credito_disponible, plan_expira, telefono_dueno FROM puntos WHERE UPPER(punto_id) = ?",
        (pid_q.upper(),),
    ).fetchone()
    if not row:
        return False, f"❌ No encontré el punto {pid_q.upper()}.", ""
    p = dict(row)
    tel_wa = _normalizar_tel_bo(p.get("telefono_dueno") or "")
    if len(tel_wa) < 8:
        return False, f"⚠️ {p['punto_id']} no tiene un WhatsApp de dueño válido.", ""

    pl = str(p.get("tipo_plan") or "COMISION")
    if pl.startswith("SUSCRIPCION"):
        txt_wa = (
            f"Hola! Te escribimos de MoviTek (Imprime Ya) respecto a tu punto {p['punto_id']} ({p['nombre']}). "
            f"Tu plan {pl} vence el {p.get('plan_expira') or 'próximamente'}. "
            f"Avísanos si deseas renovarlo para seguir operando sin interrupciones."
        )
    else:
        sal = float(p.get("credito_disponible") or 0.0)
        txt_wa = (
            f"Hola! Te escribimos de MoviTek (Imprime Ya) respecto a tu punto {p['punto_id']} ({p['nombre']}). "
            f"Tu saldo de impresión actual es Bs {sal:.2f}. "
            f"Puedes recargar desde tu panel o por aquí para no quedarte sin crédito."
        )

    wa_link = f"https://wa.me/{tel_wa}?text={urllib.parse.quote(txt_wa)}"
    tok_wa = (_obtener_cfg_maestro(conn, "whatsapp_token") or "").strip()
    phone_id = (_obtener_cfg_maestro(conn, "whatsapp_phone_id") or "").strip()
    if tok_wa and phone_id:
        try:
            req = urllib.request.Request(
                f"https://graph.facebook.com/v20.0/{phone_id}/messages",
                data=json.dumps({
                    "messaging_product": "whatsapp",
                    "to": tel_wa,
                    "type": "text",
                    "text": {"body": txt_wa},
                }).encode("utf-8"),
                headers={"Authorization": f"Bearer {tok_wa}", "Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=8)
            return True, f"📲 Recordatorio enviado por WhatsApp a {p['punto_id']} (+{tel_wa}).", wa_link
        except Exception:
            pass
    return False, f"💬 WhatsApp API no configurado o no disponible; usa el enlace directo para {p['punto_id']}.", wa_link


def _procesar_comando_telegram(texto_cmd: str, chat_id) -> None:
    e = html.escape
    partes = (texto_cmd or "").strip().split()
    if not partes:
        return
    cmd = partes[0].lower().split("@")[0]
    arg = partes[1].strip() if len(partes) > 1 else ""

    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            token = _obtener_cfg_maestro(conn, "telegram_bot_token")
            admin_chat = (_obtener_cfg_maestro(conn, "telegram_chat_id") or "").strip()
            if not token:
                return
            if admin_chat and str(chat_id) != str(admin_chat):
                _enviar_telegram_texto(token, chat_id, "⛔ Acceso restringido al administrador de MoviTek.")
                return

            hoy_d = _hoy_bo()
            hoy_iso = hoy_d.isoformat()
            ahora_ts = time.time()

            if cmd in ("/start", "/ayuda", "ayuda", "/help"):
                msg = (
                    "🤖 <b>Bot MoviTek — Imprime Ya</b>\n\n"
                    "<b>Consultas:</b>\n"
                    "• /resumen — Resumen de hoy, ventas y pendientes\n"
                    "• /reporte <code>hoy|semana|mes</code> — Finanzas MoviTek\n"
                    "• /puntos — Estado online/offline de tus puntos\n"
                    "• /punto <code>PUNTO-01</code> — Detalle de un punto\n"
                    "• /pendientes — Solicitudes de recarga/plan por aprobar\n"
                    "• /vencimientos — Planes por vencer (&le;5 días) o saldo bajo\n\n"
                    "<b>Control rápido:</b>\n"
                    "• /recargar <code>PUNTO-01 50</code> — Cargar saldo Bs → créditos (+bono)\n"
                    "• /tarifa <code>PUNTO-01 0.20</code> — Editar Bs/hoja (o <code>GLOBAL 0.20</code>)\n"
                    "• /precios | /precio <code>PRO 120 [DESC%]</code> — Ver/editar precios PRO/PLUS\n"
                    "• /registrar <code>PUNTO-07 \"Local\" user clave PRO [MONTO]</code> — Crear punto\n"
                    "• /renovar <code>PUNTO-01 [PRO|PLUS] [DIAS] [BS]</code> — Renovar plan\n"
                    "• /suspender <code>PUNTO-01</code> | /activar <code>PUNTO-01</code>\n"
                    "• /liberar <code>PUNTO-01</code> — Liberar sesiones de PC\n"
                    "• /limpiar <code>PUNTO-01</code> — Limpiar cola nube pendiente\n"
                    "• /recordar <code>PUNTO-01</code> — Enviar recordatorio WhatsApp\n\n"
                    "<b>Cupones:</b>\n"
                    "• /promo <code>COD 10 BS COMISION</code> — Crear código promo\n"
                    "• /promos — Ver códigos activos\n"
                    "• /desactivar_promo <code>COD</code> — Apagar código"
                )
                _enviar_telegram_texto(token, chat_id, msg)
                return

            if cmd in ("/resumen", "/hoy"):
                per, d1, d2 = _resolver_rango_fechas("hoy", "", "")
                res, _, tot_pts = _construir_reporte_maestro(conn, per, d1, d2)
                pts = [dict(r) for r in conn.execute("SELECT ultimo_latido FROM puntos").fetchall()]
                onl = sum(1 for p in pts if float(p.get("ultimo_latido") or 0) > 0 and (ahora_ts - float(p.get("ultimo_latido") or 0)) <= 90)
                pend_sol = conn.execute("SELECT COUNT(*) AS c FROM solicitudes_pago WHERE estado = 'PENDIENTE'").fetchone()["c"]
                msg = (
                    f"📊 <b>Resumen MoviTek ({e(hoy_iso)})</b>\n"
                    f"• <b>Puntos:</b> {tot_pts} totales (🟢 {onl} online · 🔴 {max(0, tot_pts - onl)} offline)\n"
                    f"• <b>Hojas hoy:</b> {res['hojas']}\n"
                    f"• <b>Ventas tiendas:</b> Bs {res['ventas_tiendas_bs']:.2f}\n"
                    f"• <b>Comisiones hoy:</b> Bs {res['comisiones_bs']:.2f}\n"
                    f"• <b>Suscripciones hoy:</b> Bs {res['suscripciones_bs']:.2f}\n"
                    f"• <b>Total MoviTek hoy:</b> <b>Bs {res['total_movitek_bs']:.2f}</b>\n"
                    f"• <b>Pagos pendientes:</b> {pend_sol}"
                )
                _enviar_telegram_texto(token, chat_id, msg)
                return

            if cmd == "/reporte":
                p_arg = arg.lower() if arg.lower() in ("hoy", "semana", "mes", "anio") else "hoy"
                per, d1, d2 = _resolver_rango_fechas(p_arg, "", "")
                res, det, _ = _construir_reporte_maestro(conn, per, d1, d2)
                top = sorted(det, key=lambda x: x["comision_bs"] + x["suscripcion_bs"], reverse=True)[:5]
                lineas_top = "\n".join(
                    f"  {i+1}. {e(x['punto_id'])}: {x['hojas']}h · MoviTek Bs {(x['comision_bs']+x['suscripcion_bs']):.2f}"
                    for i, x in enumerate(top) if (x["hojas"] > 0 or x["suscripcion_bs"] > 0)
                ) or "  Sin movimientos en este período."
                msg = (
                    f"📈 <b>Reporte MoviTek ({e(p_arg.upper())}: {e(d1)} al {e(d2)})</b>\n"
                    f"• <b>Hojas:</b> {res['hojas']}\n"
                    f"• <b>Ventas tiendas:</b> Bs {res['ventas_tiendas_bs']:.2f}\n"
                    f"• <b>Comisiones:</b> Bs {res['comisiones_bs']:.2f}\n"
                    f"• <b>Suscripciones:</b> Bs {res['suscripciones_bs']:.2f}\n"
                    f"• <b>Total MoviTek:</b> <b>Bs {res['total_movitek_bs']:.2f}</b>\n\n"
                    f"🏆 <b>Top puntos:</b>\n{lineas_top}"
                )
                _enviar_telegram_texto(token, chat_id, msg)
                return

            if cmd == "/puntos":
                pts = [dict(r) for r in conn.execute("SELECT punto_id, nombre, tipo_plan, credito_disponible, plan_expira, ultimo_latido, estado FROM puntos ORDER BY punto_id ASC LIMIT 25").fetchall()]
                if not pts:
                    _enviar_telegram_texto(token, chat_id, "No hay puntos registrados aún.")
                    return
                lines = []
                for p in pts:
                    lat = float(p.get("ultimo_latido") or 0)
                    onl = bool(lat > 0 and (ahora_ts - lat) <= 90)
                    ico = "🟢" if onl else "🔴"
                    pl = str(p.get("tipo_plan") or "COMISION")
                    if pl.startswith("SUSCRIPCION"):
                        info = f"{pl} (vence {p.get('plan_expira') or '—'})"
                    else:
                        info = f"Básico (Bs {float(p.get('credito_disponible') or 0):.2f})"
                    lines.append(f"{ico} <b>{e(p['punto_id'])}</b> · {e(p['nombre'])} — {e(info)}")
                _enviar_telegram_texto(token, chat_id, "🖨 <b>Puntos Imprime Ya</b>\n\n" + "\n".join(lines))
                return

            if cmd == "/punto":
                pid_q = arg.upper()
                if not pid_q:
                    _enviar_telegram_texto(token, chat_id, "Uso: <code>/punto PUNTO-01</code>")
                    return
                row = conn.execute("SELECT * FROM puntos WHERE UPPER(punto_id) = ?", (pid_q,)).fetchone()
                if not row:
                    _enviar_telegram_texto(token, chat_id, f"❌ No encontré el punto <b>{e(pid_q)}</b>.")
                    return
                p = dict(row)
                lat = float(p.get("ultimo_latido") or 0)
                onl = bool(lat > 0 and (ahora_ts - lat) <= 90)
                pend_t = conn.execute("SELECT COUNT(*) AS c FROM trabajos_nube WHERE punto_id = ? AND estado = 'PENDIENTE'", (p["punto_id"],)).fetchone()["c"]
                com_pt = round(float(p.get("comision_por_hoja_bs") or 0.0) or _comision_por_hoja(conn) or 0.20, 2)
                cred_bs = float(p.get("credito_disponible") or 0.0)
                cred_hojas = max(0, int((cred_bs + 1e-6) / max(0.01, com_pt)))
                msg = (
                    f"{'🟢' if onl else '🔴'} <b>{e(p['punto_id'])} — {e(p['nombre'])}</b>\n"
                    f"• <b>Estado:</b> {e(p.get('estado') or 'ACTIVO')} | {'En línea' if onl else 'Sin señal'}\n"
                    f"• <b>Plan:</b> {e(p.get('tipo_plan') or 'COMISION')} (Bs {com_pt:.2f}/hoja)\n"
                    f"• <b>Crédito:</b> <b>{cred_hojas} créditos</b> (Bs {cred_bs:.2f}) | <b>Vence:</b> {e(str(p.get('plan_expira') or '—'))}\n"
                    f"• <b>Hojas totales:</b> {int(p.get('total_hojas_impresas') or 0)} | <b>Ventas:</b> Bs {float(p.get('total_cobrado_bs') or 0):.2f}\n"
                    f"• <b>Cola nube pendiente:</b> {pend_t}\n"
                    f"• <b>Dueño:</b> {e(str(p.get('telefono_dueno') or '—'))} | <b>Zona:</b> {e(str(p.get('zona') or '—'))}"
                )
                _enviar_telegram_texto(token, chat_id, msg)
                return

            if cmd == "/pendientes":
                sols = [dict(r) for r in conn.execute("SELECT * FROM solicitudes_pago WHERE estado = 'PENDIENTE' ORDER BY id ASC LIMIT 10").fetchall()]
                if not sols:
                    _enviar_telegram_texto(token, chat_id, "✅ No hay solicitudes de pago pendientes.")
                    return
                for s in sols:
                    txt_s = (
                        f"💳 <b>Solicitud #{s['id']}</b>\n"
                        f"• <b>Punto:</b> {e(str(s['punto_id']))}\n"
                        f"• <b>Tipo:</b> {e(str(s['tipo_solicitud']))} — Bs {float(s['monto_bs'] or 0):.2f}\n"
                        f"• <b>Ref:</b> {e(str(s.get('referencia') or '—'))}"
                    )
                    kb = {"inline_keyboard": [[
                        {"text": "✅ Aprobar", "callback_data": f"aprobar:{s['id']}"},
                        {"text": "❌ Rechazar", "callback_data": f"rechazar:{s['id']}"},
                    ]]}
                    _enviar_telegram_texto(token, chat_id, txt_s, kb)
                return

            if cmd == "/vencimientos":
                pts = [dict(r) for r in conn.execute("SELECT punto_id, nombre, tipo_plan, credito_disponible, plan_expira, telefono_dueno FROM puntos WHERE estado = 'ACTIVO' ORDER BY punto_id ASC").fetchall()]
                alertas = []
                botones = []
                for p in pts:
                    pl = str(p.get("tipo_plan") or "COMISION")
                    if pl.startswith("SUSCRIPCION"):
                        dt_exp = _parse_fecha(p.get("plan_expira") or "")
                        if dt_exp:
                            dias = (dt_exp - hoy_d).days
                            if dias <= 5:
                                alertas.append(f"⏳ <b>{e(p['punto_id'])}</b> ({e(p['nombre'])}) — vence en <b>{dias} día(s)</b> ({e(str(p.get('plan_expira')))}) · Tel: {e(str(p.get('telefono_dueno') or '—'))}")
                                botones.append([{"text": f"📲 Recordar a {p['punto_id']}", "callback_data": f"recordar:{p['punto_id']}"}])
                    else:
                        sal = float(p.get("credito_disponible") or 0.0)
                        if sal <= 5.0:
                            alertas.append(f"💸 <b>{e(p['punto_id'])}</b> ({e(p['nombre'])}) — saldo bajo <b>Bs {sal:.2f}</b> · Tel: {e(str(p.get('telefono_dueno') or '—'))}")
                            botones.append([{"text": f"📲 Recordar a {p['punto_id']}", "callback_data": f"recordar:{p['punto_id']}"}])
                if not alertas:
                    _enviar_telegram_texto(token, chat_id, "✅ Todos los puntos tienen saldo y vigencia al día.")
                else:
                    kb_v = {"inline_keyboard": botones[:10]} if botones else None
                    _enviar_telegram_texto(token, chat_id, "⚠️ <b>Alertas de Vencimiento y Saldo</b>\n\n" + "\n".join(alertas[:25]), kb_v)
                return

            if cmd == "/recargar":
                if len(partes) < 3:
                    _enviar_telegram_texto(token, chat_id, "Uso: <code>/recargar PUNTO-01 50</code>")
                    return
                pid_q = arg.upper()
                try:
                    monto = float(partes[2])
                except ValueError:
                    _enviar_telegram_texto(token, chat_id, "❌ El monto debe ser numérico (ej. 50).")
                    return
                if monto <= 0:
                    _enviar_telegram_texto(token, chat_id, "❌ El monto debe ser mayor a 0.")
                    return
                row = conn.execute("SELECT punto_id, nombre, tipo_plan, credito_disponible, comision_por_hoja_bs FROM puntos WHERE UPPER(punto_id) = ?", (pid_q,)).fetchone()
                if not row:
                    _enviar_telegram_texto(token, chat_id, f"❌ No encontré el punto <b>{e(pid_q)}</b>.")
                    return
                if str(row["tipo_plan"] or "").upper().startswith("SUSCRIPCION"):
                    _enviar_telegram_texto(token, chat_id, f"⚠️ <b>{e(row['punto_id'])}</b> tiene plan {e(row['tipo_plan'])}. Usa <code>/renovar {e(row['punto_id'])} 30</code>.")
                    return
                com_pt = round(float(row["comision_por_hoja_bs"] or 0.0) or _comision_por_hoja(conn) or 0.20, 2)
                if com_pt <= 0:
                    com_pt = 0.20
                tasa_bono, bono = _calcular_bono_basico(conn, monto)
                tot_cred = round(monto + bono, 2)
                conn.execute(
                    "UPDATE puntos SET saldo_pagado = saldo_pagado + ?, credito_bono = credito_bono + ?, credito_disponible = credito_disponible + ? WHERE punto_id = ?",
                    (monto, bono, tot_cred, row["punto_id"]),
                )
                conn.execute(
                    "INSERT INTO movimientos_credito (punto_id, tipo, monto_pagado, bono_otorgado, nota) VALUES (?, 'RECARGA', ?, ?, ?)",
                    (row["punto_id"], monto, bono, f"Telegram Bono {int(tasa_bono * 100)}%"),
                )
                conn.commit()
                nuevo_sal = float(row["credito_disponible"] or 0.0) + tot_cred
                cr_sumados = max(0, int((tot_cred + 1e-6) / com_pt))
                cr_totales = max(0, int((nuevo_sal + 1e-6) / com_pt))
                _enviar_telegram_texto(
                    token, chat_id,
                    f"✅ <b>Recarga aplicada a {e(row['punto_id'])}</b>\n"
                    f"• <b>Pagado:</b> Bs {monto:.2f} | <b>Bono:</b> +Bs {bono:.2f}\n"
                    f"• <b>Créditos agregados:</b> <b>+{cr_sumados} créditos</b> (a Bs {com_pt:.2f}/hoja)\n"
                    f"• <b>Nuevo saldo:</b> <b>{cr_totales} créditos</b> (Bs {nuevo_sal:.2f})",
                )
                return

            if cmd in ("/tarifa", "/comision"):
                if len(partes) < 3:
                    _enviar_telegram_texto(token, chat_id, "Uso: <code>/tarifa PUNTO-01 0.20</code> o <code>/tarifa GLOBAL 0.20</code>")
                    return
                pid_q = arg.upper()
                try:
                    nueva_tar = round(float(partes[2].replace(",", ".")), 2)
                except ValueError:
                    _enviar_telegram_texto(token, chat_id, "❌ La tarifa debe ser numérica (ej. 0.20).")
                    return
                if nueva_tar < 0.01:
                    _enviar_telegram_texto(token, chat_id, "❌ La tarifa mínima es Bs 0.01.")
                    return
                cr_5 = int((5.0 + 1e-6) / nueva_tar)
                if pid_q == "GLOBAL":
                    _guardar_cfg_maestro(conn, "comision_por_hoja_bs", f"{nueva_tar:.2f}")
                    _enviar_telegram_texto(
                        token, chat_id,
                        f"✅ <b>Tarifa global por defecto actualizada</b>\n"
                        f"• <b>Nuevo precio:</b> Bs {nueva_tar:.2f}/hoja (Bs 5 = {cr_5} créditos)"
                    )
                    return
                row = conn.execute("SELECT punto_id, credito_disponible FROM puntos WHERE UPPER(punto_id) = ?", (pid_q,)).fetchone()
                if not row:
                    _enviar_telegram_texto(token, chat_id, f"❌ No encontré el punto <b>{e(pid_q)}</b>.")
                    return
                conn.execute("UPDATE puntos SET comision_por_hoja_bs = ? WHERE punto_id = ?", (nueva_tar, row["punto_id"]))
                conn.commit()
                sal_act = float(row["credito_disponible"] or 0.0)
                cr_act = max(0, int((sal_act + 1e-6) / nueva_tar))
                _enviar_telegram_texto(
                    token, chat_id,
                    f"✅ <b>Tarifa actualizada para {e(row['punto_id'])}</b>\n"
                    f"• <b>Precio por hoja:</b> Bs {nueva_tar:.2f} (Bs 5 = {cr_5} créditos)\n"
                    f"• <b>Saldo actual:</b> <b>{cr_act} créditos</b> (Bs {sal_act:.2f})"
                )
                return

            if cmd in ("/precios", "/precio"):
                pr_act = _precios_planes(conn)
                if len(partes) < 3:
                    _enviar_telegram_texto(
                        token, chat_id,
                        "💼 <b>Precios actuales de Planes (editables)</b>\n"
                        f"• <b>PRO (5 imp):</b> Base Bs {pr_act['pro_base']:.2f} | Dcto {pr_act['pro_desc_pct']:.1f}% → <b>Bs {pr_act['pro_final']:.2f}/mes</b>\n"
                        f"• <b>PLUS (10 imp):</b> Base Bs {pr_act['plus_base']:.2f} | Dcto {pr_act['plus_desc_pct']:.1f}% → <b>Bs {pr_act['plus_final']:.2f}/mes</b>\n\n"
                        "Para cambiar: <code>/precio PRO 120</code> o con descuento <code>/precio PRO 120 15</code>"
                    )
                    return
                pl_key = partes[1].strip().upper()
                if pl_key not in ("PRO", "PLUS"):
                    _enviar_telegram_texto(token, chat_id, "Uso: <code>/precio PRO 120 [DESC%]</code> o <code>/precio PLUS 220 [DESC%]</code>")
                    return
                try:
                    nuevo_p = max(1.0, round(float(partes[2].replace(",", ".")), 2))
                except ValueError:
                    _enviar_telegram_texto(token, chat_id, "❌ El monto debe ser numérico (ej. 120).")
                    return
                desc_p = None
                if len(partes) > 3:
                    try:
                        desc_p = min(99.0, max(0.0, round(float(partes[3].replace(",", ".")), 1)))
                    except ValueError:
                        desc_p = None
                if pl_key == "PRO":
                    _guardar_cfg_maestro(conn, "precio_pro_bs", f"{nuevo_p:.2f}")
                    if desc_p is not None:
                        _guardar_cfg_maestro(conn, "descuento_pro_pct", f"{desc_p:.1f}")
                else:
                    _guardar_cfg_maestro(conn, "precio_plus_bs", f"{nuevo_p:.2f}")
                    if desc_p is not None:
                        _guardar_cfg_maestro(conn, "descuento_plus_pct", f"{desc_p:.1f}")
                conn.commit()
                pr_n = _precios_planes(conn)
                fin_v = pr_n["pro_final"] if pl_key == "PRO" else pr_n["plus_final"]
                desc_v = pr_n["pro_desc_pct"] if pl_key == "PRO" else pr_n["plus_desc_pct"]
                _enviar_telegram_texto(
                    token, chat_id,
                    f"✅ <b>Plan {pl_key} actualizado</b>\n"
                    f"• <b>Base:</b> Bs {nuevo_p:.2f} | <b>Dcto:</b> {desc_v:.1f}%\n"
                    f"• <b>Precio final visible en paneles:</b> <b>Bs {fin_v:.2f}/mes</b>"
                )
                return

            if cmd in ("/registrar", "/nuevo"):
                try:
                    args_r = shlex.split(texto_cmd)
                except ValueError:
                    args_r = partes
                if len(args_r) < 5:
                    _enviar_telegram_texto(
                        token, chat_id,
                        "Uso: <code>/registrar PUNTO-07 \"Libreria Central\" user7 clave7 [COMISION|PRO|PLUS] [MONTO_BS] [DIAS]</code>"
                    )
                    return
                pid_n = args_r[1].strip().upper()
                nom_n = args_r[2].strip()
                usr_n = args_r[3].strip().lower()
                pw_n = args_r[4].strip()
                pl_arg = args_r[5].strip().upper() if len(args_r) > 5 else "COMISION"
                if pl_arg in ("PRO", "SUSCRIPCION_PRO"):
                    tipo_n, max_i = "SUSCRIPCION_PRO", 5
                elif pl_arg in ("PLUS", "SUSCRIPCION_PLUS"):
                    tipo_n, max_i = "SUSCRIPCION_PLUS", 10
                else:
                    tipo_n, max_i = "COMISION", 1
                es_sub_n = tipo_n.startswith("SUSCRIPCION")
                precio_def_n = _precio_plan(conn, tipo_n) if es_sub_n else 20.0
                monto_n = precio_def_n
                if len(args_r) > 6:
                    try:
                        monto_n = max(0.0, round(float(args_r[6].replace(",", ".")), 2))
                    except ValueError:
                        monto_n = precio_def_n
                dias_n = (5 if monto_n <= 0 else 30) if es_sub_n else 0
                if len(args_r) > 7 and es_sub_n:
                    try:
                        dias_n = max(1, int(args_r[7]))
                    except ValueError:
                        pass
                tel_n = args_r[8].strip() if len(args_r) > 8 else ""
                if not pid_n or not usr_n or len(pw_n) < 4 or usr_n in {"admin", "administrador"}:
                    _enviar_telegram_texto(token, chat_id, "❌ Datos inválidos (clave mín. 4 caracteres).")
                    return
                existe_n = conn.execute("SELECT 1 FROM puntos WHERE UPPER(punto_id) = ? OR LOWER(usuario) = ?", (pid_n, usr_n)).fetchone()
                if existe_n:
                    _enviar_telegram_texto(token, chat_id, f"⚠️ Ya existe un punto con ID <b>{e(pid_n)}</b> o usuario <b>{e(usr_n)}</b>.")
                    return
                ini_n = hoy_d.isoformat() if es_sub_n else ""
                exp_n = (hoy_d + timedelta(days=dias_n)).isoformat() if es_sub_n else ""
                saldo_ini_n = 0.0 if es_sub_n else monto_n
                com_hoja_n = _comision_por_hoja(conn) or 0.20
                tok_n = secrets.token_hex(24)
                conn.execute(
                    """
                    INSERT INTO puntos (
                        punto_id, nombre, usuario, password_hash, password_visible,
                        tipo_plan, max_impresoras, saldo_pagado, credito_bono, credito_disponible,
                        plan_costo_bs, plan_inicio, plan_expira, total_suscripcion_bs,
                        telefono_dueno, direccion, zona, maps_url, api_token, comision_por_hoja_bs
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?, ?, ?, ?, '', '', '', ?, ?)
                    """,
                    (
                        pid_n, nom_n, usr_n, generate_password_hash(pw_n), "",
                        tipo_n, max_i, saldo_ini_n, saldo_ini_n,
                        monto_n if es_sub_n else 0.0, ini_n, exp_n, monto_n if es_sub_n else 0.0,
                        tel_n, tok_n, com_hoja_n,
                    ),
                )
                if es_sub_n and monto_n > 0:
                    conn.execute(
                        "INSERT INTO pagos_suscripcion (punto_id, tipo_plan, monto_bs, dias, fecha_inicio, fecha_expira, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (pid_n, tipo_n, monto_n, dias_n, ini_n, exp_n, _ahora_bo_str()),
                    )
                conn.commit()
                if es_sub_n:
                    det_p = f"Plan {tipo_n} · Cobrado: <b>Bs {monto_n:.2f}</b> ({dias_n} días, vence {exp_n})"
                else:
                    cr_ini = int((saldo_ini_n + 1e-6) / max(0.01, com_hoja_n))
                    det_p = f"Plan Básico · Saldo: <b>{cr_ini} créditos</b> (Bs {saldo_ini_n:.2f} a Bs {com_hoja_n:.2f}/h)"
                _enviar_telegram_texto(
                    token, chat_id,
                    f"✅ <b>Punto registrado: {e(pid_n)}</b>\n"
                    f"• <b>Local:</b> {e(nom_n)}\n"
                    f"• <b>Usuario:</b> <code>{e(usr_n)}</code> | <b>Clave:</b> <code>{e(pw_n)}</code>\n"
                    f"• {det_p}"
                )
                return

            if cmd == "/renovar":
                if len(partes) < 2 or not arg:
                    _enviar_telegram_texto(token, chat_id, "Uso: <code>/renovar PUNTO-01 [PRO|PLUS] [DIAS] [MONTO_BS]</code>")
                    return
                pid_q = arg.upper()
                row = conn.execute("SELECT * FROM puntos WHERE UPPER(punto_id) = ?", (pid_q,)).fetchone()
                if not row:
                    _enviar_telegram_texto(token, chat_id, f"❌ No encontré el punto <b>{e(pid_q)}</b>.")
                    return
                p = dict(row)
                idx = 2
                plan_dest = str(p.get("tipo_plan") or "COMISION").upper()
                max_imp = int(p.get("max_impresoras") or 1)
                if len(partes) > idx and partes[idx].upper() in ("PRO", "PLUS"):
                    pl_tag = partes[idx].upper()
                    plan_dest = f"SUSCRIPCION_{pl_tag}"
                    max_imp = 5 if pl_tag == "PRO" else 10
                    idx += 1
                elif not plan_dest.startswith("SUSCRIPCION"):
                    plan_dest = "SUSCRIPCION_PRO"
                    max_imp = 5

                dias = 30
                if len(partes) > idx:
                    try:
                        dias = max(1, int(partes[idx]))
                        idx += 1
                    except ValueError:
                        pass
                monto_def = _precio_plan(conn, plan_dest)
                if float(p.get("plan_costo_bs") or 0) > 0 and p.get("tipo_plan") == plan_dest:
                    monto_def = float(p.get("plan_costo_bs"))
                monto_bs = monto_def
                if len(partes) > idx:
                    try:
                        monto_bs = max(0.0, float(partes[idx]))
                    except ValueError:
                        pass

                exp_actual = str(p.get("plan_expira") or "").strip()
                inicio = str(p.get("plan_inicio") or "").strip()
                base_fecha = hoy_d
                if exp_actual:
                    dt_prev = _parse_fecha(exp_actual)
                    if dt_prev and dt_prev >= hoy_d:
                        base_fecha = dt_prev
                if not inicio or base_fecha == hoy_d:
                    inicio = hoy_iso
                nueva_exp = (base_fecha + _dt.timedelta(days=dias)).isoformat()

                conn.execute(
                    """
                    UPDATE puntos
                    SET estado = 'ACTIVO',
                        tipo_plan = ?,
                        max_impresoras = ?,
                        plan_costo_bs = ?,
                        plan_inicio = ?,
                        plan_expira = ?,
                        total_suscripcion_bs = COALESCE(total_suscripcion_bs, 0.0) + ?
                    WHERE punto_id = ?
                    """,
                    (plan_dest, max_imp, monto_bs, inicio, nueva_exp, monto_bs, p["punto_id"]),
                )
                conn.execute(
                    "INSERT INTO pagos_suscripcion (punto_id, tipo_plan, monto_bs, dias, fecha_inicio, fecha_expira, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (p["punto_id"], plan_dest, monto_bs, dias, inicio, nueva_exp, _ahora_bo_str()),
                )
                conn.commit()
                _enviar_telegram_texto(
                    token, chat_id,
                    f"✅ <b>Plan renovado: {e(p['punto_id'])}</b>\n"
                    f"• <b>Plan:</b> {e(plan_dest)} ({max_imp} imp.)\n"
                    f"• <b>Monto:</b> Bs {monto_bs:.2f} (+{dias} días)\n"
                    f"• <b>Vence el:</b> <b>{e(nueva_exp)}</b>",
                )
                return

            if cmd in ("/suspender", "/activar"):
                if not arg:
                    _enviar_telegram_texto(token, chat_id, f"Uso: <code>{cmd} PUNTO-01</code>")
                    return
                pid_q = arg.upper()
                row = conn.execute("SELECT punto_id, estado, tipo_plan, plan_expira FROM puntos WHERE UPPER(punto_id) = ?", (pid_q,)).fetchone()
                if not row:
                    _enviar_telegram_texto(token, chat_id, f"❌ No encontré el punto <b>{e(pid_q)}</b>.")
                    return
                nuevo_est = "SUSPENDIDO" if cmd == "/suspender" else "ACTIVO"
                if nuevo_est == "ACTIVO" and str(row["tipo_plan"] or "").startswith("SUSCRIPCION") and row["plan_expira"]:
                    dt_e = _parse_fecha(row["plan_expira"])
                    if dt_e and dt_e < hoy_d:
                        _enviar_telegram_texto(token, chat_id, f"⚠️ <b>{e(row['punto_id'])}</b> tiene el plan vencido ({e(str(row['plan_expira']))}). Usa <code>/renovar {e(row['punto_id'])} 30</code>.")
                        return
                conn.execute("UPDATE puntos SET estado = ? WHERE punto_id = ?", (nuevo_est, row["punto_id"]))
                conn.commit()
                _enviar_telegram_texto(token, chat_id, f"{'🛑' if nuevo_est == 'SUSPENDIDO' else '🟢'} <b>{e(row['punto_id'])}</b> pasó a estado <b>{nuevo_est}</b>.")
                return

            if cmd == "/liberar":
                if not arg:
                    _enviar_telegram_texto(token, chat_id, "Uso: <code>/liberar PUNTO-01</code>")
                    return
                pid_q = arg.upper()
                row = conn.execute("SELECT punto_id FROM puntos WHERE UPPER(punto_id) = ?", (pid_q,)).fetchone()
                if not row:
                    _enviar_telegram_texto(token, chat_id, f"❌ No encontré el punto <b>{e(pid_q)}</b>.")
                    return
                conn.execute("UPDATE puntos SET sesion_version = COALESCE(sesion_version, 1) + 1 WHERE punto_id = ?", (row["punto_id"],))
                conn.commit()
                _enviar_telegram_texto(token, chat_id, f"🔓 Sesiones de dispositivos liberadas para <b>{e(row['punto_id'])}</b>.")
                return

            if cmd == "/limpiar":
                if not arg:
                    _enviar_telegram_texto(token, chat_id, "Uso: <code>/limpiar PUNTO-01</code>")
                    return
                pid_q = arg.upper()
                row = conn.execute("SELECT punto_id FROM puntos WHERE UPPER(punto_id) = ?", (pid_q,)).fetchone()
                if not row:
                    _enviar_telegram_texto(token, chat_id, f"❌ No encontré el punto <b>{e(pid_q)}</b>.")
                    return
                pends = conn.execute("SELECT id, archivo_ruta FROM trabajos_nube WHERE punto_id = ? AND estado = 'PENDIENTE'", (row["punto_id"],)).fetchall()
                cnt = 0
                for t in pends:
                    ruta = dict(t).get("archivo_ruta")
                    if ruta and os.path.exists(ruta):
                        try:
                            os.remove(ruta)
                        except OSError:
                            pass
                    cnt += 1
                conn.execute("DELETE FROM trabajos_nube WHERE punto_id = ? AND estado = 'PENDIENTE'", (row["punto_id"],))
                conn.commit()
                _enviar_telegram_texto(token, chat_id, f"🧹 Cola nube de <b>{e(row['punto_id'])}</b> limpiada ({cnt} trabajo(s) pendiente(s) eliminado(s)).")
                return

            if cmd == "/recordar":
                if not arg:
                    _enviar_telegram_texto(token, chat_id, "Uso: <code>/recordar PUNTO-01</code>")
                    return
                ok_w, msg_w, link_w = _enviar_recordatorio_dueno(conn, arg)
                kb_w = {"inline_keyboard": [[{"text": "📲 Abrir chat en WhatsApp", "url": link_w}]]} if (not ok_w and link_w) else None
                _enviar_telegram_texto(token, chat_id, msg_w, kb_w)
                return

            if cmd == "/promo":
                if len(partes) < 3:
                    _enviar_telegram_texto(
                        token, chat_id,
                        "Uso: <code>/promo CODIGO VALOR [BS|PCT] [TODOS|COMISION|PRO|PLUS] [USOS] [DIAS]</code>\n"
                        "Ej: <code>/promo FUNDADOR 30 PCT PRO 20 15</code>\n"
                        "Ej: <code>/promo REGALO10 10 BS COMISION 50 30</code>",
                    )
                    return
                cod_p = re.sub(r"[^A-Z0-9_-]", "", partes[1].upper())
                try:
                    val_p = max(0.5, float(partes[2]))
                except ValueError:
                    _enviar_telegram_texto(token, chat_id, "❌ El valor debe ser numérico (ej. 30 o 10).")
                    return
                tipo_p = "DESC_PCT" if (len(partes) > 3 and partes[3].upper() in ("PCT", "%", "DESC")) else "BONO_BS"
                plan_p = partes[4].upper() if len(partes) > 4 and partes[4].upper() in ("TODOS", "COMISION", "PRO", "PLUS") else "TODOS"
                usos_p = int(partes[5]) if (len(partes) > 5 and partes[5].isdigit()) else 50
                dias_p = int(partes[6]) if (len(partes) > 6 and partes[6].isdigit()) else 30
                exp_p = (hoy_d + _dt.timedelta(days=max(1, dias_p))).isoformat()
                conn.execute(
                    "INSERT INTO codigos_promo (codigo, tipo, valor, plan_aplicable, max_usos, usos_actuales, expira, activo) VALUES (?, ?, ?, ?, ?, 0, ?, 1) "
                    "ON CONFLICT(codigo) DO UPDATE SET tipo=excluded.tipo, valor=excluded.valor, plan_aplicable=excluded.plan_aplicable, max_usos=excluded.max_usos, expira=excluded.expira, activo=1",
                    (cod_p, tipo_p, val_p, plan_p, max(1, usos_p), exp_p),
                )
                conn.commit()
                desc_txt = f"{val_p:.0f}% de descuento" if tipo_p == "DESC_PCT" else f"+Bs {val_p:.2f} de saldo extra"
                _enviar_telegram_texto(
                    token, chat_id,
                    f"🎟️ <b>Código Promo Creado:</b> <code>{e(cod_p)}</code>\n"
                    f"• <b>Beneficio:</b> {e(desc_txt)} ({e(plan_p)})\n"
                    f"• <b>Usos máx:</b> {usos_p} | <b>Vence:</b> {e(exp_p)}",
                )
                return

            if cmd == "/promos":
                rows_pr = [dict(r) for r in conn.execute("SELECT * FROM codigos_promo WHERE activo = 1 ORDER BY id DESC LIMIT 20").fetchall()]
                if not rows_pr:
                    _enviar_telegram_texto(token, chat_id, "No hay códigos promocionales activos.")
                    return
                lns = []
                for pr in rows_pr:
                    b = f"{float(pr['valor']):.0f}% desc" if pr["tipo"] == "DESC_PCT" else f"+Bs {float(pr['valor']):.2f}"
                    lns.append(f"🎟️ <code>{e(pr['codigo'])}</code> — {e(b)} ({e(pr['plan_aplicable'])}) · {pr['usos_actuales']}/{pr['max_usos']} · vence {e(str(pr['expira'] or '—'))}")
                _enviar_telegram_texto(token, chat_id, "🎁 <b>Códigos Promocionales Activos</b>\n\n" + "\n".join(lns))
                return

            if cmd == "/desactivar_promo" and arg:
                cod_d = re.sub(r"[^A-Z0-9_-]", "", arg.upper())
                conn.execute("UPDATE codigos_promo SET activo = 0 WHERE UPPER(codigo) = ?", (cod_d,))
                conn.commit()
                _enviar_telegram_texto(token, chat_id, f"🛑 Código <code>{e(cod_d)}</code> desactivado.")
                return

            _enviar_telegram_texto(token, chat_id, "Comando no reconocido. Escribe /ayuda para ver las opciones.")
        finally:
            conn.close()


@telegram_bp.route("/api/telegram/webhook", methods=["POST"])
def api_telegram_webhook():
    with NUBE_DB_LOCK:
        conn_s = get_nube_db()
        try:
            sec_tg = (_obtener_cfg_maestro(conn_s, "telegram_webhook_secret") or "").strip()
        finally:
            conn_s.close()
    if not sec_tg and not os.environ.get("IMPRIMEYA_DEV"):
        return jsonify({"ok": False, "error": "Webhook secret no configurado"}), 403
    if sec_tg:
        hdr_sec = (request.headers.get("X-Telegram-Bot-Api-Secret-Token") or "").strip()
        if not hmac_compare(hdr_sec, sec_tg):
            return jsonify({"ok": False}), 403
    upd = request.get_json(silent=True) or {}
    msg_in = upd.get("message")
    if msg_in and msg_in.get("text"):
        chat_in = (msg_in.get("chat") or {}).get("id")
        if chat_in is not None:
            _procesar_comando_telegram(msg_in.get("text"), chat_in)
        return jsonify({"ok": True})
    cb = upd.get("callback_query")
    if not cb:
        return jsonify({"ok": True})
    data_cb = (cb.get("data") or "").strip()
    cb_id = cb.get("id")
    msg_obj = cb.get("message") or {}
    chat_id = (msg_obj.get("chat") or {}).get("id")
    message_id = msg_obj.get("message_id")
    if ":" not in data_cb:
        return jsonify({"ok": True})
    accion, val_str = data_cb.split(":", 1)

    if accion == "recordar":
        with NUBE_DB_LOCK:
            conn = get_nube_db()
            try:
                chat_admin = (_obtener_cfg_maestro(conn, "telegram_chat_id") or "").strip()
                if not chat_admin or str(chat_id or "") != str(chat_admin):
                    return jsonify({"ok": False}), 403
                token = _obtener_cfg_maestro(conn, "telegram_bot_token")
                ok_w, msg_w, link_w = _enviar_recordatorio_dueno(conn, val_str)
            finally:
                conn.close()
        if token and cb_id:
            try:
                req1 = urllib.request.Request(
                    f"https://api.telegram.org/bot{token}/answerCallbackQuery",
                    data=json.dumps({"callback_query_id": cb_id, "text": msg_w[:180]}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(req1, timeout=4)
                if not ok_w and link_w and chat_id:
                    kb_w = {"inline_keyboard": [[{"text": f"📲 Enviar WhatsApp a {val_str.upper()}", "url": link_w}]]}
                    _enviar_telegram_texto(token, chat_id, msg_w, kb_w)
            except Exception:
                pass
        return jsonify({"ok": True})

    try:
        sol_id = int(val_str)
    except ValueError:
        return jsonify({"ok": True})

    aprobar = accion == "aprobar"
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            chat_admin = (_obtener_cfg_maestro(conn, "telegram_chat_id") or "").strip()
            if not chat_admin or str(chat_id or "") != str(chat_admin):
                return jsonify({"ok": False}), 403
            ok_r, resp_txt = _resolver_solicitud_pago(conn, sol_id, aprobar, "TELEGRAM")
            token = _obtener_cfg_maestro(conn, "telegram_bot_token")
        finally:
            conn.close()

    if token and cb_id:
        try:
            req1 = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/answerCallbackQuery",
                data=json.dumps({"callback_query_id": cb_id, "text": resp_txt[:180]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req1, timeout=4)
            if ok_r and chat_id and message_id:
                nuevo_txt = (msg_obj.get("text") or "") + f"\n\n{'✅ APROBADA' if aprobar else '❌ RECHAZADA'}"
                req2 = urllib.request.Request(
                    f"https://api.telegram.org/bot{token}/editMessageText",
                    data=json.dumps({"chat_id": chat_id, "message_id": message_id, "text": nuevo_txt}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(req2, timeout=4)
        except Exception:
            pass
    return jsonify({"ok": True})


def hmac_compare(a: str, b: str) -> bool:
    import hmac
    return hmac.compare_digest(a, b)


def _ciclo_monitor_telegram():
    time.sleep(15)
    while True:
        try:
            ahora_bo = _dt.datetime.now(TZ_BOLIVIA)
            hoy_d = ahora_bo.date()
            hoy_iso = hoy_d.isoformat()
            ahora_ts = time.time()
            with NUBE_DB_LOCK:
                conn = get_nube_db()
                try:
                    token = (_obtener_cfg_maestro(conn, "telegram_bot_token") or "").strip()
                    chat_id = (_obtener_cfg_maestro(conn, "telegram_chat_id") or "").strip()
                    if token and chat_id:
                        e = html.escape
                        # 1. Cierre diario automático (>= 21:00 hora Bolivia)
                        ult_cierre = (_obtener_cfg_maestro(conn, "tg_ultimo_cierre_fecha") or "").strip()
                        if ahora_bo.hour >= 21 and ult_cierre != hoy_iso:
                            _guardar_cfg_maestro(conn, "tg_ultimo_cierre_fecha", hoy_iso)
                            conn.commit()
                            per, d1, d2 = _resolver_rango_fechas("hoy", "", "")
                            res, _, tot_pts = _construir_reporte_maestro(conn, per, d1, d2)
                            pts_all = [dict(r) for r in conn.execute("SELECT punto_id, nombre, tipo_plan, credito_disponible, plan_expira, ultimo_latido FROM puntos WHERE estado = 'ACTIVO'").fetchall()]
                            onl = sum(1 for p in pts_all if float(p.get("ultimo_latido") or 0) > 0 and (ahora_ts - float(p.get("ultimo_latido") or 0)) <= 90)
                            alertas = []
                            for p in pts_all:
                                pl = str(p.get("tipo_plan") or "COMISION")
                                if pl.startswith("SUSCRIPCION"):
                                    dt_e = _parse_fecha(p.get("plan_expira") or "")
                                    if dt_e and (dt_e - hoy_d).days <= 3:
                                        alertas.append(f"⏳ {e(p['punto_id'])} vence en {(dt_e - hoy_d).days}d")
                                elif float(p.get("credito_disponible") or 0.0) <= 5.0:
                                    alertas.append(f"💸 {e(p['punto_id'])} saldo Bs {float(p.get('credito_disponible') or 0):.2f}")
                            msg_cierre = (
                                f"🌙 <b>Cierre Diario Automático ({e(hoy_iso)})</b>\n"
                                f"• <b>Puntos activos:</b> {tot_pts} (🟢 {onl} online)\n"
                                f"• <b>Hojas hoy:</b> {res['hojas']}\n"
                                f"• <b>Ventas tiendas:</b> Bs {res['ventas_tiendas_bs']:.2f}\n"
                                f"• <b>Ingresos MoviTek:</b> <b>Bs {res['total_movitek_bs']:.2f}</b>"
                            )
                            if alertas:
                                msg_cierre += "\n\n⚠️ <b>Atención mañana:</b>\n" + "\n".join(f"• {a}" for a in alertas[:10])
                            _enviar_telegram_texto(token, chat_id, msg_cierre)

                        # 2. Alerta de tiendas caídas en horario comercial (08:00 - 22:00)
                        if 8 <= ahora_bo.hour < 22:
                            raw_caidos = (_obtener_cfg_maestro(conn, "tg_alerta_caidos_json") or "{}").strip()
                            try:
                                caidos = json.loads(raw_caidos)
                                if not isinstance(caidos, dict):
                                    caidos = {}
                            except Exception:
                                caidos = {}
                            cambio = False
                            pts_act = [dict(r) for r in conn.execute("SELECT punto_id, nombre, ultimo_latido FROM puntos WHERE estado = 'ACTIVO'").fetchall()]
                            for p in pts_act:
                                pid = p["punto_id"]
                                lat = float(p.get("ultimo_latido") or 0)
                                if lat <= 0:
                                    continue
                                diff = ahora_ts - lat
                                if diff > 600 and pid not in caidos:
                                    caidos[pid] = int(ahora_ts)
                                    cambio = True
                                    mins = int(diff // 60)
                                    _enviar_telegram_texto(
                                        token, chat_id,
                                        f"🔴 <b>Punto sin señal: {e(pid)}</b> ({e(p['nombre'])})\n"
                                        f"• Lleva ~{mins} min sin latido.",
                                    )
                                elif diff <= 90 and pid in caidos:
                                    caidos.pop(pid, None)
                                    cambio = True
                                    _enviar_telegram_texto(
                                        token, chat_id,
                                        f"🟢 <b>Punto reconectado: {e(pid)}</b> ({e(p['nombre'])})",
                                    )
                            if cambio:
                                _guardar_cfg_maestro(conn, "tg_alerta_caidos_json", json.dumps(caidos))
                                conn.commit()
                finally:
                    conn.close()
        except Exception:
            pass
        time.sleep(120)


def iniciar_monitor_telegram():
    global _MONITOR_INICIADO
    if os.environ.get("IMPRIMEYA_NO_MONITOR"):
        return
    with _MONITOR_LOCK:
        if _MONITOR_INICIADO:
            return
        _MONITOR_INICIADO = True
        t = threading.Thread(target=_ciclo_monitor_telegram, daemon=True, name="tg-monitor")
        t.start()
