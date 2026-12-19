from flask import Blueprint
from nube_core import *

portal_qr_bp = Blueprint("portal_qr_bp", __name__)

@portal_qr_bp.route("/api/salud")
@portal_qr_bp.route("/health")
def api_salud():
    return jsonify({"ok": True, "servicio": "Imprime Ya Nube"})


@portal_qr_bp.route("/api/portal-bundle/plantillas")
def api_portal_plantillas():
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            return jsonify(_obtener_plantillas_activas(conn))
        finally:
            conn.close()


_CACHE_CATALOGO_PL = {"ts": 0.0, "data": {"categorias": [], "items": []}}


@portal_qr_bp.route("/api/plantillas-catalogo")
def api_plantillas_catalogo_nube():
    import json as _json_pl
    import urllib.request as _ureq_pl
    from urllib.parse import quote as _url_quote
    ahora = time.time()
    if (ahora - _CACHE_CATALOGO_PL["ts"]) < 180 and _CACHE_CATALOGO_PL["data"].get("items"):
        return jsonify(_CACHE_CATALOGO_PL["data"])
    gh_raw_base = "https://raw.githubusercontent.com/wilson92-dev/imprimeya-www/main"
    gh_tree_url = "https://api.github.com/repos/wilson92-dev/imprimeya-www/git/trees/main?recursive=1"
    try:
        req = _ureq_pl.Request(
            gh_tree_url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "ImprimeYa-MoviTek/2.63",
            },
        )
        with _ureq_pl.urlopen(req, timeout=8) as resp:
            status_code = getattr(resp, "status", 200)
            raw_body = resp.read().decode("utf-8", errors="replace")
        if status_code == 200:
            tree_data = _json_pl.loads(raw_body) or {}
            blobs = [
                b.get("path") for b in (tree_data.get("tree") or [])
                if isinstance(b, dict) and b.get("type") == "blob" and str(b.get("path") or "").startswith("plantillas/")
            ]
            exts_ok = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
            minis = {}
            for bp in blobs:
                low = bp.lower()
                stem, ext = os.path.splitext(low)
                if stem.endswith("_mini") and ext in (".png", ".jpg", ".jpeg", ".webp"):
                    minis[stem[:-5]] = bp
            cats_map = {}
            items_out = []
            for idx_it, bp in enumerate(blobs):
                low = bp.lower()
                stem_low, ext = os.path.splitext(low)
                if ext not in exts_ok or stem_low.endswith("_mini"):
                    continue
                partes = bp.split("/")
                cat_raw = partes[1] if len(partes) >= 3 else "Plantillas"
                cat_id = "".join(c for c in cat_raw.lower().replace(" ", "_") if c.isalnum() or c == "_") or "plantillas"
                cat_nom = cat_raw.replace("_", " ").replace("-", " ").strip()
                if cat_id not in cats_map:
                    cats_map[cat_id] = {"id": cat_id, "nombre": f"📁 {cat_nom}"}
                base_nom = os.path.splitext(os.path.basename(bp))[0]
                es_sugerido = ("_sugerido" in base_nom.lower()) or ("-sugerido" in base_nom.lower())
                nom_sin_sug = re.sub(r"([_-])sugerido", "", base_nom, flags=re.I)
                es_nb = nom_sin_sug.lower().endswith(("_bn", "_nb", "-bn", "-nb"))
                nom_limpio = nom_sin_sug
                for suf in ("_bn", "_nb", "-bn", "-nb"):
                    if nom_limpio.lower().endswith(suf):
                        nom_limpio = nom_limpio[:-len(suf)]
                        break
                nom_limpio = nom_limpio.replace("_", " ").replace("-", " ").strip() or "Plantilla"
                url_arc = f"{gh_raw_base}/{_url_quote(bp, safe='/')}"
                tipo_it = "pdf" if ext == ".pdf" else "img"
                mini_bp = minis.get(stem_low) or (minis.get(stem_low[:-3]) if es_nb else None)
                url_mini = f"{gh_raw_base}/{_url_quote(mini_bp, safe='/')}" if mini_bp else (url_arc if tipo_it == "img" else "")
                items_out.append({
                    "id": f"gh_{cat_id}_{idx_it}",
                    "nombre": nom_limpio,
                    "categoria": cat_id,
                    "tipo": tipo_it,
                    "color": "nb" if es_nb else "color",
                    "sugerido": es_sugerido,
                    "archivo": url_arc,
                    "miniatura": url_mini,
                })
            items_out.sort(key=lambda x: (0 if x.get("sugerido") else 1))
            res = {"categorias": list(cats_map.values()), "items": items_out}
            _CACHE_CATALOGO_PL["ts"] = ahora
            _CACHE_CATALOGO_PL["data"] = res
            return jsonify(res)
    except Exception:
        pass
    return jsonify(_CACHE_CATALOGO_PL["data"])


@portal_qr_bp.route("/api/portal-bundle/version")
def api_portal_bundle_version():
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            b = _calcular_bundle_portal(conn)
            return jsonify({"ok": True, "version": b["version"]})
        finally:
            conn.close()


@portal_qr_bp.route("/api/portal-bundle/archivos")
def api_portal_bundle_archivos():
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            b = _calcular_bundle_portal(conn)
            return jsonify({"ok": True, **b})
        finally:
            conn.close()


def _contar_hojas_bytes_nube(raw: bytes, filename: str, rango: str = "") -> int:
    import zipfile as _zf
    import xml.etree.ElementTree as _ET

    ext = os.path.splitext(filename or "")[1].lower()
    total = 1
    if ext == ".pdf":
        try:
            import fitz
            doc = fitz.open(stream=raw, filetype="pdf")
            total = max(1, len(doc))
            doc.close()
        except Exception:
            try:
                from pypdf import PdfReader
                total = max(1, len(PdfReader(io.BytesIO(raw)).pages))
            except Exception:
                total = 1
    elif ext == ".docx":
        try:
            with _zf.ZipFile(io.BytesIO(raw)) as zf:
                p_app = 0
                if "docProps/app.xml" in zf.namelist():
                    root_app = _ET.fromstring(zf.read("docProps/app.xml"))
                    for el in root_app.iter():
                        if el.tag.endswith("Pages") and el.text and el.text.strip().isdigit():
                            p_app = int(el.text.strip())
                            break
                p_breaks, chars_txt = 0, 0
                if "word/document.xml" in zf.namelist():
                    root_doc = _ET.fromstring(zf.read("word/document.xml"))
                    br_cnt = 0
                    for el in root_doc.iter():
                        if el.tag.endswith("lastRenderedPageBreak"):
                            br_cnt += 1
                        elif el.tag.endswith("br") and any(k.endswith("type") and v == "page" for k, v in el.attrib.items()):
                            br_cnt += 1
                        elif el.tag.endswith("t") and el.text:
                            chars_txt += len(el.text)
                    p_breaks = br_cnt + 1 if br_cnt > 0 else 0
                p_est = max(1, (chars_txt + 2199) // 2200) if chars_txt > 0 else 1
                total = max(1, p_app, p_breaks, p_est if p_app <= 1 and p_breaks <= 1 else 1)
        except Exception:
            total = 1
    elif ext == ".xlsx":
        try:
            with _zf.ZipFile(io.BytesIO(raw)) as zf:
                sheets = [n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
                tot_xl = 0
                for sh in sheets:
                    root_sh = _ET.fromstring(zf.read(sh))
                    rows_cnt = sum(1 for el in root_sh.iter() if el.tag.endswith("}row") or el.tag == "row")
                    brk_cnt = sum(1 for el in root_sh.iter() if el.tag.endswith("}brk") or el.tag == "brk")
                    if rows_cnt > 0:
                        tot_xl += max(1, brk_cnt + 1, (rows_cnt + 44) // 45)
                total = max(1, tot_xl)
        except Exception:
            total = 1
    elif ext == ".txt":
        try:
            lineas = raw.decode("utf-8", errors="ignore").count("\n") + 1
            total = max(1, (lineas + 54) // 55)
        except Exception:
            total = 1

    hojas = total
    if rango:
        paginas = set()
        for part in rango.split(","):
            part = part.strip()
            if "-" in part:
                try:
                    a, b = [int(x.strip()) for x in part.split("-", 1)]
                    for n in range(max(1, min(a, b)), min(total, max(a, b)) + 1):
                        paginas.add(n)
                except Exception:
                    pass
            elif part.isdigit():
                n = int(part)
                if 1 <= n <= total:
                    paginas.add(n)
        if paginas:
            hojas = len(paginas)
    return max(1, int(hojas))


@portal_qr_bp.route("/api/nube/contar-hojas", methods=["POST"])
def api_nube_contar_hojas():
    archivo = request.files.get("archivo")
    rango = (request.form.get("paginas_seleccionadas") or "").strip()
    if not archivo or not archivo.filename:
        return jsonify({"ok": True, "hojas": 1})
    pid_c = (request.form.get("punto_id") or "").strip().upper()
    ext_c = os.path.splitext(archivo.filename)[1].lower()
    if pid_c and ext_c in OFFICE_EXTS_PRECALENTAR and not (os.environ.get("GOTENBERG_URL") or "").strip():
        marcar_precalentar_libreoffice(pid_c, 120)
    hojas = _contar_hojas_bytes_nube(archivo.read(), archivo.filename, rango)
    return jsonify({"ok": True, "hojas": hojas})


def _parsear_rango_nube(rango: str, total: int) -> list[int]:
    if not rango or not str(rango).strip():
        return list(range(1, total + 1))
    sel = set()
    for parte in str(rango).split(","):
        p = parte.strip()
        if not p:
            continue
        if "-" in p:
            try:
                a, b = p.split("-", 1)
                ini, fin = max(1, int(a.strip())), min(total, int(b.strip()))
                if ini <= fin:
                    sel.update(range(ini, fin + 1))
            except Exception:
                pass
        else:
            try:
                n = int(p)
                if 1 <= n <= total:
                    sel.add(n)
            except Exception:
                pass
    return sorted(sel) if sel else list(range(1, total + 1))


def _convertir_office_gotenberg(ruta_archivo: str, nombre_orig: str) -> tuple[str | None, str | None]:
    url_got = (os.environ.get("GOTENBERG_URL") or "").strip().rstrip("/")
    if not url_got:
        return None, None
    try:
        import requests
    except Exception:
        return None, None
    try:
        with open(ruta_archivo, "rb") as f_in:
            resp = requests.post(
                f"{url_got}/forms/libreoffice/convert",
                files={"files": (nombre_orig, f_in)},
                timeout=7.0,
            )
        if resp.status_code == 200 and resp.content and resp.content[:4] == b"%PDF":
            base_pdf = os.path.splitext(nombre_orig)[0] + ".pdf"
            ruta_pdf = os.path.splitext(ruta_archivo)[0] + "_conv.pdf"
            with open(ruta_pdf, "wb") as f_out:
                f_out.write(resp.content)
            return ruta_pdf, base_pdf
    except Exception:
        pass
    return None, None


def _clasificar_pil_rgb(im_rgb, tipo_elegido: str, tarifas: dict) -> tuple[str, float, float]:
    """Devuelve (categoria, precio_unitario, cobertura_pct) para una imagen RGB reducida."""
    import io as _io
    w, h = im_rgb.size
    tot_px = max(1, w * h)
    pxs = im_rgb.getdata()
    no_blancos = 0
    con_color = 0
    for r, g, b in pxs:
        if r < 242 or g < 242 or b < 242:
            no_blancos += 1
            if max(abs(r - g), abs(g - b), abs(r - b)) > 22:
                con_color += 1
    cob_pct = round((no_blancos / tot_px) * 100.0, 1)
    color_pct = (con_color / tot_px) * 100.0
    p_bn = float(tarifas.get("precio_hoja") or 0.50)
    p_col = float(tarifas.get("precio_color") or 1.50)
    p_img = float(tarifas.get("precio_imagen") or 2.00)
    p_img_g = float(tarifas.get("precio_imagen_grande") or 3.50)
    p_img_nb = float(tarifas.get("precio_imagen_nb") or p_bn)
    p_img_g_nb = float(tarifas.get("precio_imagen_grande_nb") or 1.00)

    ti = (tipo_elegido or "nb").strip().lower()
    if ti == "nb":
        if cob_pct >= 38.0 and p_img_g_nb > p_bn:
            return "Imagen B/N (alta tinta)", p_img_g_nb, cob_pct
        return "Texto B/N", p_bn, cob_pct
    if ti in ("imagen_nb", "imagen_grande_nb"):
        if cob_pct >= 32.0:
            return "Imagen Grande B/N", p_img_g_nb, cob_pct
        return "Imagen B/N", p_img_nb, cob_pct
    if ti in ("imagen", "imagen_grande"):
        if cob_pct < 12.0:
            if color_pct < 0.8:
                return "Texto B/N", p_bn, cob_pct
            return "Color ligero", (p_col if p_col < p_img else p_img), cob_pct
        if color_pct < 0.8:
            return ("Imagen Grande B/N", p_img_g_nb, cob_pct) if cob_pct >= 32.0 else ("Imagen B/N", p_img_nb, cob_pct)
        return ("Imagen Grande Color", p_img_g, cob_pct) if cob_pct >= 32.0 else ("Imagen Color", p_img, cob_pct)
    # ti == "color" (auto por página: cobra B/N si la hoja no tiene color real)
    if color_pct < 0.8:
        if cob_pct >= 38.0 and p_img_g_nb > p_bn:
            return "Imagen B/N (alta tinta)", p_img_g_nb, cob_pct
        return "Texto B/N", p_bn, cob_pct
    if cob_pct >= 38.0 and p_img_g > p_col:
        return "Color / Imagen Grande", p_img_g, cob_pct
    return "A Color", p_col, cob_pct


def _analizar_y_cotizar_nube(
    ruta: str,
    nombre: str,
    ext_a: str,
    tipo: str,
    hojas_fallback: int,
    copias: int,
    rango: str,
    modo_paginas: str,
    nota_cliente: str,
    tarifas: dict,
    permite_libros: bool,
) -> dict:
    from PIL import Image, ImageOps

    copias_n = max(1, int(copias or 1))
    paginas_det = []
    metodo = "estimado"
    estimado = False

    if ext_a == ".pdf":
        try:
            import fitz
            doc = fitz.open(ruta)
            try:
                tot_pdf = len(doc)
                pags = _parsear_rango_nube(rango, tot_pdf)
                mp = (modo_paginas or "").strip().lower()
                nt_low = (nota_cliente or "").strip().lower()
                if not rango:
                    if mp == "impares" or (not mp and "solo páginas impares" in nt_low):
                        pags = [p for p in pags if p % 2 == 1]
                    elif mp == "pares" or (not mp and "solo páginas pares" in nt_low):
                        pags = [p for p in pags if p % 2 == 0]
                if not pags:
                    pags = [1]
                mat = fitz.Matrix(22.0 / 72.0, 22.0 / 72.0)
                for pnum in pags:
                    pix = doc[pnum - 1].get_pixmap(matrix=mat, alpha=False)
                    im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    cat, unit, cob = _clasificar_pil_rgb(im, tipo, tarifas)
                    paginas_det.append({"pag": pnum, "cat": cat, "unit": round(unit, 2), "cob": cob})
                metodo = "pymupdf"
            finally:
                doc.close()
        except Exception:
            paginas_det = []
    elif ext_a in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
        try:
            with Image.open(ruta) as im_o:
                try:
                    im_r = ImageOps.exif_transpose(im_o)
                except Exception:
                    im_r = im_o
                im_r = im_r.convert("RGB")
                im_r.thumbnail((120, 120))
                cat, unit, cob = _clasificar_pil_rgb(im_r, tipo, tarifas)
                paginas_det.append({"pag": 1, "cat": cat, "unit": round(unit, 2), "cob": cob})
                metodo = "pillow"
        except Exception:
            paginas_det = []
    elif ext_a in (".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".rtf"):
        estimado = True

    if not paginas_det:
        unit_fb = (
            tarifas["precio_color"] if tipo == "color" else (
                tarifas["precio_imagen"] if tipo == "imagen" else (
                    tarifas["precio_imagen_grande"] if tipo == "imagen_grande" else (
                        tarifas["precio_imagen_nb"] if tipo == "imagen_nb" else (
                            tarifas["precio_imagen_grande_nb"] if tipo == "imagen_grande_nb" else tarifas["precio_hoja"]
                        )
                    )
                )
            )
        )
        cat_fb = "A Color" if tipo == "color" else ("Imagen" if "imagen" in tipo else "Texto B/N")
        h_n = max(1, int(hojas_fallback or 1))
        for pnum in range(1, h_n + 1):
            paginas_det.append({"pag": pnum, "cat": cat_fb, "unit": round(float(unit_fb), 2), "cob": 0.0})

    hojas_reales = len(paginas_det)
    tot_h = hojas_reales * copias_n
    grupos = {}
    subtotal_bruto = 0.0
    for d in paginas_det:
        k = (d["cat"], d["unit"])
        grupos[k] = grupos.get(k, 0) + 1
        subtotal_bruto += d["unit"] * copias_n

    items = []
    for (cat, unit), cant_h in grupos.items():
        cant_tot = cant_h * copias_n
        items.append({
            "label": cat,
            "hojas": cant_h,
            "copias": copias_n,
            "total_hojas": cant_tot,
            "unit": round(unit, 2),
            "subtotal": round(cant_tot * unit, 2),
        })

    desc_pct = 0.0
    desc_monto = 0.0
    monto_final = subtotal_bruto
    if permite_libros and float(tarifas.get("descuento_libro_pct") or 0) > 0 and tot_h >= int(tarifas.get("umbral_descuento_hojas") or 100):
        desc_pct = float(tarifas["descuento_libro_pct"])
        desc_monto = round(subtotal_bruto * (desc_pct / 100.0), 2)
        monto_final = subtotal_bruto - desc_monto
    monto_final = round(max(0.0, monto_final), 2)

    return {
        "hojas": hojas_reales,
        "monto": monto_final,
        "estimado": estimado,
        "metodo_analisis": metodo,
        "items": items,
        "descuento_pct": desc_pct,
        "descuento_monto": desc_monto,
        "paginas": paginas_det[:60],
    }


@portal_qr_bp.route("/qr/<punto_id>", methods=["GET", "POST"])
def portal_qr_nube(punto_id: str):
    pid = punto_id.strip().upper()
    if request.method == "POST":
        return (
            "<!doctype html><html lang='es'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<body style='font-family:Segoe UI,sans-serif;background:#f1f5f9;display:flex;align-items:center;justify-content:center;min-height:100vh;padding:20px;'>"
            "<div style='background:#fff;padding:24px;border-radius:14px;max-width:420px;text-align:center;'>"
            "<h2 style='margin:0 0 8px;color:#0f172a;'>Sesión QR requerida</h2>"
            "<p style='color:#475569;font-size:14px;'>Por seguridad, escanea nuevamente el código QR en el mostrador antes de enviar.</p>"
            "</div></body></html>",
            410,
            {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
        )
    if not request.args.get("enviado") and not request.args.get("cotizacion") and not request.args.get("confirmado_otro") and not request.args.get("s"):
        exp_ts = int(time.time()) + 1200
        tok = _firmar_ticket_qr(pid, exp_ts)
        wa_m = (request.args.get("wa_media") or "").strip()
        wa_l = (request.args.get("wa_lote") or "").strip()
        qs_wa = f"?wa_lote={wa_l}" if wa_l else (f"?wa_media={wa_m}" if wa_m else "")
        dest_u = f"/qr/{pid}/s/{tok}" + qs_wa
        resp = redirect(dest_u, code=302)
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return resp
    return _manejar_portal_qr(pid, None)


@portal_qr_bp.route("/qr/<punto_id>/s/<ticket>", methods=["GET", "POST"])
def portal_qr_sesion_nube(punto_id: str, ticket: str):
    pid = punto_id.strip().upper()
    if not _validar_ticket_qr(pid, ticket):
        return (
            "<!doctype html><html lang='es'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<body style='font-family:Segoe UI,sans-serif;background:#f1f5f9;display:flex;align-items:center;justify-content:center;min-height:100vh;padding:20px;'>"
            "<div style='background:#fff;padding:24px;border-radius:14px;max-width:420px;text-align:center;box-shadow:0 6px 20px rgba(0,0,0,0.08);'>"
            "<h2 style='margin:0 0 8px;color:#0f172a;'>Sesión QR finalizada</h2>"
            "<p style='color:#475569;font-size:14px;'>Por seguridad, este enlace temporal ya venció. Escanea nuevamente el código QR físico en el mostrador.</p>"
            "</div></body></html>",
            410,
            {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
        )
    return _manejar_portal_qr(pid, ticket)


@portal_qr_bp.route("/qr/<punto_id>/confirmar/<int:tid>", methods=["POST"])
@portal_qr_bp.route("/qr/<punto_id>/s/<ticket>/confirmar/<int:tid>", methods=["POST"])
def confirmar_cotizacion_qr(punto_id: str, tid: int, ticket: str | None = None):
    pid = punto_id.strip().upper()
    modo = (request.form.get("modo") or "unico").strip().lower()
    es_ajax = (request.form.get("ajax") == "1") or (request.headers.get("X-Requested-With") == "XMLHttpRequest")
    ticket_ok = bool(ticket and _validar_ticket_qr(pid, ticket))
    base_u = f"/qr/{pid}/s/{ticket}" if ticket_ok else f"/qr/{pid}?s=1"
    sep = "&" if "?" in base_u else "?"
    encontrado = False
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            row = conn.execute("SELECT id, estado FROM trabajos_nube WHERE id = ? AND punto_id = ?", (tid, pid)).fetchone()
            if row:
                encontrado = True
                if row["estado"] in ("COTIZANDO", "PENDIENTE"):
                    conn.execute("UPDATE trabajos_nube SET estado = 'PENDIENTE' WHERE id = ? AND punto_id = ?", (tid, pid))
                    conn.commit()
        finally:
            conn.close()
    if not encontrado:
        dest = f"/qr/{pid}"
        return jsonify({"ok": False, "redirect": dest}) if es_ajax else redirect(dest, code=302)
    dest = f"{base_u}{sep}confirmado_otro={tid}" if modo == "otro" else f"{base_u}{sep}enviado=1&tid={tid}"
    return jsonify({"ok": True, "redirect": dest}) if es_ajax else redirect(dest, code=303)


@portal_qr_bp.route("/qr/<punto_id>/cancelar-cotizacion/<int:tid>", methods=["POST"])
@portal_qr_bp.route("/qr/<punto_id>/s/<ticket>/cancelar-cotizacion/<int:tid>", methods=["POST"])
def cancelar_cotizacion_qr(punto_id: str, tid: int, ticket: str | None = None):
    pid = punto_id.strip().upper()
    es_ajax = (request.form.get("ajax") == "1") or (request.headers.get("X-Requested-With") == "XMLHttpRequest")
    ticket_ok = bool(ticket and _validar_ticket_qr(pid, ticket))
    base_u = f"/qr/{pid}/s/{ticket}" if ticket_ok else f"/qr/{pid}"
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            row = conn.execute("SELECT archivo_ruta, estado FROM trabajos_nube WHERE id = ? AND punto_id = ?", (tid, pid)).fetchone()
            if row and row["estado"] == "COTIZANDO":
                ruta_f = row["archivo_ruta"]
                conn.execute("DELETE FROM trabajos_nube WHERE id = ? AND punto_id = ?", (tid, pid))
                conn.commit()
                if ruta_f and os.path.exists(ruta_f):
                    try:
                        os.remove(ruta_f)
                    except Exception:
                        pass
        finally:
            conn.close()
    return jsonify({"ok": True, "redirect": base_u}) if es_ajax else redirect(base_u, code=303)


def _manejar_portal_qr(punto_id: str, ticket: str | None):
    pid = punto_id.strip().upper()
    with NUBE_DB_LOCK:
        conn = get_nube_db()
        try:
            row = conn.execute("SELECT * FROM puntos WHERE punto_id = ?", (pid,)).fetchone()
            if not row:
                return "Punto no encontrado", 404
            punto = _evaluar_vigencia_punto(conn, row)
            plantillas = _obtener_plantillas_activas(conn)
            pubs = [dict(r) for r in conn.execute("SELECT * FROM publicidad_nube WHERE activa = 1 ORDER BY id DESC").fetchall()]
            pub_match = [r for r in pubs if (r.get("ubicacion") or "TODOS").upper() in ("TODOS", "IMPRESION")]
            publicidad = pub_match[0] if pub_match else {"titulo": "Imprime Ya · MoviTek", "mensaje": "Envía tu archivo y paga en caja (Efectivo o QR).", "url_media": ""}
            wa_num_pub = (_obtener_cfg_maestro(conn, "whatsapp_numero_publico") or "").strip().lstrip("+")
            wa_prefill = None
            wa_l_tok = (request.args.get("wa_lote") or "").strip()
            wa_m_tok = (request.args.get("wa_media") or "").strip()
            wrows = []
            if wa_l_tok:
                wrows = conn.execute(
                    "SELECT * FROM whatsapp_media_temp WHERE lote_id = ? AND punto_id = ? AND expira_ts >= ? ORDER BY creado_en ASC",
                    (wa_l_tok, pid, time.time()),
                ).fetchall()
            elif wa_m_tok:
                r_un = conn.execute(
                    "SELECT * FROM whatsapp_media_temp WHERE token = ? AND punto_id = ? AND expira_ts >= ?",
                    (wa_m_tok, pid, time.time()),
                ).fetchone()
                if r_un:
                    wrows = [r_un]
            if wrows:
                first_w = dict(wrows[0])
                wa_prefill = {
                    "nombre": first_w.get("cliente_nombre") or "Cliente WA",
                    "telefono": first_w.get("cliente_telefono") or "",
                    "fotos": [
                        {
                            "archivo_nombre": dict(wr).get("archivo_nombre") or "foto.jpg",
                            "media_url": f"/api/whatsapp/media/{dict(wr)['token']}",
                        }
                        for wr in wrows[:20]
                    ],
                }
        finally:
            conn.close()

    try:
        tarifas_raw = json.loads(punto.get("tarifas_json") or "{}")
    except Exception:
        tarifas_raw = {}
    tarifas = {
        "precio_hoja": float(tarifas_raw.get("precio_hoja") or 0.50),
        "precio_color": float(tarifas_raw.get("precio_color") or 1.50),
        "precio_imagen": float(tarifas_raw.get("precio_imagen") or 2.00),
        "precio_imagen_grande": float(tarifas_raw.get("precio_imagen_grande") or 3.50),
        "precio_imagen_nb": float(tarifas_raw.get("precio_imagen_nb") or tarifas_raw.get("precio_hoja") or 0.50),
        "precio_imagen_grande_nb": float(tarifas_raw.get("precio_imagen_grande_nb") or tarifas_raw.get("precio_hoja") or 0.50),
        "umbral_descuento_hojas": int(tarifas_raw.get("umbral_descuento_hojas") or 150),
        "descuento_libro_pct": float(tarifas_raw.get("descuento_libro_pct") or 0.0),
    }
    permite_libros = str(punto.get("tipo_plan") or "").upper().startswith("SUSCRIPCION")
    limites = {"plan": punto.get("tipo_plan") or "COMISION", "permite_libros": permite_libros}
    post_url = f"/qr/{pid}/s/{ticket}" if ticket else f"/qr/{pid}"
    css_url = url_for("static", filename="css/portal_qr.css")

    if punto["suspendido"]:
        return render_template(
            "portal_qr.html",
            punto_id=pid, nombre_punto=punto["nombre"], tarifas=tarifas, limites=limites,
            plantillas=plantillas, publicidad=publicidad, post_url=post_url,
            css_portal_url=css_url, contar_hojas_url="/api/nube/contar-hojas", tiene_duplex=bool(int(punto.get("tiene_duplex") or 0)),
            enviado=False, suspendido=True, resumen=None, error=None,
        ), 403

    pausado_msg = None
    if int(punto.get("modo_ocupado") or 0) == 1:
        pausado_msg = "El mostrador está temporalmente ocupado (cambiando papel/tinta o en pausa). Intenta de nuevo en unos minutos."
    elif float(punto.get("ultimo_latido") or 0.0) > 0 and (time.time() - float(punto.get("ultimo_latido") or 0.0)) > 240:
        pausado_msg = "El sistema de impresión de este local está apagado o sin conexión en este momento."

    if pausado_msg:
        return render_template(
            "portal_qr.html",
            punto_id=pid, nombre_punto=punto["nombre"], tarifas=tarifas, limites=limites,
            plantillas=plantillas, publicidad=publicidad, post_url=post_url,
            css_portal_url=css_url, contar_hojas_url="/api/nube/contar-hojas", tiene_duplex=bool(int(punto.get("tiene_duplex") or 0)),
            enviado=False, suspendido=False, pausado_msg=pausado_msg, resumen=None, error=None,
        ), 200

    if request.method == "POST":
        ip_cli = _ip_cliente_real()
        with NUBE_DB_LOCK:
            conn_chk = get_nube_db()
            try:
                bloq = conn_chk.execute(
                    "SELECT id FROM bloqueos_qr WHERE punto_id = ? AND ip_cliente = ? AND bloqueado_hasta > ?",
                    (pid, ip_cli, time.time()),
                ).fetchone()
                if bloq:
                    return "Acceso bloqueado temporalmente en este punto.", 403
                pend_ip = conn_chk.execute(
                    "SELECT COUNT(*) AS c FROM trabajos_nube WHERE punto_id = ? AND ip_cliente = ? AND estado = 'PENDIENTE'",
                    (pid, ip_cli),
                ).fetchone()["c"]
                if pend_ip >= 2:
                    return render_template(
                        "portal_qr.html",
                        punto_id=pid, nombre_punto=punto["nombre"], tarifas=tarifas, limites=limites,
                        plantillas=plantillas, publicidad=publicidad, post_url=post_url,
                        css_portal_url=css_url, contar_hojas_url="/api/nube/contar-hojas", tiene_duplex=bool(int(punto.get("tiene_duplex") or 0)),
                        enviado=False, suspendido=False, pausado_msg=None, resumen=None,
                        error="Ya tienes 2 pedidos pendientes en cola. Espera a que te atiendan antes de enviar otro.",
                    ), 429
            finally:
                conn_chk.close()
        cliente = (request.form.get("cliente_nombre") or "Cliente QR").strip()[:80]
        tel = (request.form.get("cliente_telefono") or "").strip()[:30]
        tipo = (request.form.get("tipo_impresion") or "nb").strip().lower()
        tamano = (request.form.get("tamano_papel") or "carta").strip().lower()
        rango = (request.form.get("paginas_seleccionadas") or "").strip()[:40]
        metodo_pago = (request.form.get("metodo_pago") or "efectivo").strip().lower()
        if metodo_pago not in ("efectivo", "qr"):
            metodo_pago = "efectivo"
        sub_token = (request.form.get("submission_token") or "").strip()[:80]
        if sub_token:
            with NUBE_DB_LOCK:
                conn = get_nube_db()
                try:
                    dup = conn.execute("SELECT id, estado FROM trabajos_nube WHERE punto_id = ? AND submission_token = ?", (pid, sub_token)).fetchone()
                    if dup:
                        dest_dup = f"{post_url}?cotizacion=1&tid={dup['id']}" if dup["estado"] == "COTIZANDO" else f"{post_url}?enviado=1&tid={dup['id']}"
                        if (request.form.get("ajax") == "1") or (request.headers.get("X-Requested-With") == "XMLHttpRequest"):
                            return jsonify({"ok": True, "redirect": dest_dup})
                        return redirect(dest_dup, code=303)
                finally:
                    conn.close()
        try:
            copias = max(1, min(100, int(request.form.get("copias") or 1)))
        except (ValueError, TypeError):
            copias = 1
        try:
            hojas = max(1, int(request.form.get("hojas_estimadas") or 1))
        except (ValueError, TypeError):
            hojas = 1
        img_b64 = (request.form.get("imagen_editada_base64") or "").strip()
        imgs_json = (request.form.get("imagenes_editadas_json") or "").strip()

        max_mb = 250 if permite_libros else 25
        max_bytes = max_mb * 1024 * 1024
        nombre, ruta = None, None
        if imgs_json:
            if len(imgs_json.encode("utf-8", errors="ignore")) > max_bytes * 2:
                return f"El conjunto de imágenes supera el límite de {max_mb} MB.", 413
            nombre = secure_filename(f"{cliente}_hojas.pdf") or "imagenes.pdf"
            ruta = os.path.join(ARCHIVOS_NUBE_DIR, f"{pid}_{secrets.token_hex(4)}_{nombre}")
            cant_p = _armar_pdf_multi_hojas(imgs_json, ruta)
            if cant_p:
                hojas = cant_p
            else:
                ruta = None
        if not ruta and img_b64 and "," in img_b64:
            try:
                raw = base64.b64decode(img_b64.split(",", 1)[1])
                if len(raw) > max_bytes:
                    return f"La imagen supera el límite de {max_mb} MB para este punto.", 413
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
            if archivo and archivo.filename:
                ext_a = os.path.splitext(archivo.filename)[1].lower()
                if ext_a not in EXTENSIONES_PERMITIDAS:
                    return "Formato de archivo no permitido.", 400
                archivo.stream.seek(0, 2)
                tam_a = archivo.stream.tell()
                archivo.stream.seek(0)
                if tam_a > max_bytes:
                    return f"El archivo supera el límite de {max_mb} MB para este punto.", 413
                nombre = secure_filename(archivo.filename) or f"archivo{ext_a}"
                ruta = os.path.join(ARCHIVOS_NUBE_DIR, f"{pid}_{secrets.token_hex(4)}_{nombre}")
                archivo.save(ruta)
                if ext_a in (".pdf", ".docx", ".xlsx", ".txt"):
                    try:
                        with open(ruta, "rb") as _f_doc:
                            hojas = _contar_hojas_bytes_nube(_f_doc.read(), nombre, rango)
                    except Exception:
                        pass
                if not rango:
                    _mpag = (request.form.get("modo_paginas") or "").strip().lower()
                    _nt_low = (request.form.get("nota_cliente") or "").strip().lower()
                    if _mpag == "impares" or (not _mpag and "solo páginas impares" in _nt_low):
                        hojas = max(1, (int(hojas) + 1) // 2)
                    elif _mpag == "pares" or (not _mpag and "solo páginas pares" in _nt_low):
                        hojas = max(1, int(hojas) // 2)
                # .heic se conserva en nube y lo convierte cliente_local para ahorrar RAM en Render

        if ruta and nombre:
            ext_final = os.path.splitext(nombre)[1].lower()
            if ext_final in (".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".rtf"):
                ruta_conv, nombre_conv = _convertir_office_gotenberg(ruta, nombre)
                if ruta_conv and nombre_conv:
                    try:
                        os.remove(ruta)
                    except Exception:
                        pass
                    ruta, nombre = ruta_conv, nombre_conv
                    ext_final = ".pdf"
            if ext_final in OFFICE_EXTS_PRECALENTAR:
                marcar_precalentar_libreoffice(pid, 120)

            mpag_form = (request.form.get("modo_paginas") or "").strip().lower()
            nota_raw_form = (request.form.get("nota_cliente") or "").strip()
            cot_res = _analizar_y_cotizar_nube(
                ruta=ruta,
                nombre=nombre,
                ext_a=ext_final,
                tipo=tipo,
                hojas_fallback=hojas,
                copias=copias,
                rango=rango,
                modo_paginas=mpag_form,
                nota_cliente=nota_raw_form,
                tarifas=tarifas,
                permite_libros=permite_libros,
            )
            hojas = int(cot_res["hojas"])
            monto = float(cot_res["monto"])
            desglose_str = json.dumps(cot_res, ensure_ascii=False)
            accion_previa = (request.form.get("accion_previa") or "directo").strip().lower()
            estado_inicial = "COTIZANDO" if accion_previa == "cotizar" else "PENDIENTE"

            with NUBE_DB_LOCK:
                conn = get_nube_db()
                try:
                    acabado = (request.form.get("acabado_impresion") or "").strip()
                    nota_txt = nota_raw_form[:120]
                    partes_nota = [x for x in (acabado, nota_txt) if x and x.lower() != "normal"]
                    nota_cliente = " · ".join(partes_nota)
                    cur = conn.cursor()
                    cur.execute(
                        "INSERT INTO trabajos_nube (punto_id, cliente_nombre, cliente_telefono, archivo_nombre, archivo_ruta, hojas, copias, tipo_impresion, tamano_papel, paginas_seleccionadas, monto_cobrar, metodo_pago, submission_token, ip_cliente, nota_cliente, sesion_cliente_id, estado, desglose_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (pid, cliente, tel, nombre, ruta, hojas, copias, tipo, tamano, rango, monto, metodo_pago, sub_token, _ip_cliente_real(), nota_cliente, (request.form.get("sesion_cliente_id") or "").strip()[:64], estado_inicial, desglose_str),
                    )
                    tid = cur.lastrowid
                    try:
                        limpiar_cotizaciones_abandonadas(conn, horas=2)
                    except Exception:
                        pass
                    conn.commit()
                finally:
                    conn.close()
            dest_ok = f"{post_url}?cotizacion=1&tid={tid}" if estado_inicial == "COTIZANDO" else f"{post_url}?enviado=1&tid={tid}"
            if (request.form.get("ajax") == "1") or (request.headers.get("X-Requested-With") == "XMLHttpRequest"):
                return jsonify({
                    "ok": True,
                    "estado": estado_inicial,
                    "tid": tid,
                    "redirect": dest_ok,
                    "confirmar_url": f"{post_url}/confirmar/{tid}",
                    "cancelar_url": f"{post_url}/cancelar-cotizacion/{tid}",
                    "resumen": {
                        "cliente_nombre": cliente,
                        "archivo_nombre": nombre,
                        "hojas": hojas,
                        "copias": copias,
                        "tamano_papel": tamano,
                        "monto_cobrar": monto,
                        "metodo_pago": metodo_pago,
                    },
                    "desglose": cot_res,
                })
            return redirect(dest_ok, code=303)

    enviado = request.args.get("enviado") == "1"
    cotizacion = request.args.get("cotizacion") == "1"
    confirmado_otro = request.args.get("confirmado_otro", type=int)
    tid = request.args.get("tid", type=int)
    resumen = None
    desglose = None
    if (enviado or cotizacion) and tid:
        with NUBE_DB_LOCK:
            conn = get_nube_db()
            try:
                r = conn.execute("SELECT * FROM trabajos_nube WHERE id = ? AND punto_id = ?", (tid, pid)).fetchone()
                if r:
                    resumen = dict(r)
                    try:
                        desglose = json.loads(resumen.get("desglose_json") or "{}")
                    except Exception:
                        desglose = {}
                else:
                    enviado = False
                    cotizacion = False
            finally:
                conn.close()

    return render_template(
        "portal_qr.html",
        punto_id=pid, nombre_punto=punto["nombre"], tarifas=tarifas, limites=limites,
        plantillas=plantillas, publicidad=publicidad, post_url=post_url,
        css_portal_url=css_url, contar_hojas_url="/api/nube/contar-hojas", tiene_duplex=bool(int(punto.get("tiene_duplex") or 0)),
        enviado=enviado, cotizacion=cotizacion, confirmado_otro=confirmado_otro,
        suspendido=False, trabajo_id=tid, resumen=resumen, desglose=desglose, error=None,
        wa_numero_publico=wa_num_pub, wa_prefill=wa_prefill,
    )


