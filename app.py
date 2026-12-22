import streamlit as st
import pandas as pd
import psycopg2
from sqlalchemy import create_engine
import hashlib
import hmac
import io
import re
import time
import uuid
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as _xml_escape
from datetime import datetime, date, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

def D(valor) -> Decimal:
    """Convierte cualquier valor a Decimal exacto a 2 centavos (ROUND_HALF_UP)."""
    if valor is None or valor == "":
        return Decimal("0.00")
    return Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
import html as _html
import calendar as _calendar

try:
    from pypdf import PdfReader
except ImportError:
    try:
        from PyPDF2 import PdfReader
    except ImportError:
        PdfReader = None

from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, KeepTogether
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

# ==========================================
# CONFIGURACIÓN GENERAL STREAMLIT
# ==========================================
st.set_page_config(
    page_title="Servicios Contables Matgoz - ERP Corporativo",
    page_icon="💼",
    layout="wide",
    initial_sidebar_state="expanded"
)

st.markdown("""
    <style>
    .main-title { color: #1E3A8A; font-weight: 700; margin-bottom: 0px; }
    .stMetric { background-color: #F8FAFC; padding: 12px; border-radius: 10px; border: 1px solid #E2E8F0; }
    div[data-testid="stExpander"] { border: 1px solid #E2E8F0; border-radius: 8px; }
    </style>
""", unsafe_allow_html=True)

# ==========================================
# CONEXIÓN A SUPABASE (POSTGRESQL) CON POOL DE CONEXIONES
# ==========================================
@st.cache_resource
def get_engine():
    db_url = st.secrets.get("DATABASE_URL")
    if not db_url:
        st.error("No se encontró la variable DATABASE_URL en los Secrets de Streamlit.")
        st.stop()
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql+psycopg2://", 1)
    elif db_url.startswith("postgresql+psycopg://"):
        db_url = db_url.replace("postgresql+psycopg://", "postgresql+psycopg2://", 1)
    elif db_url.startswith("postgresql://"):
        db_url = db_url.replace("postgresql://", "postgresql+psycopg2://", 1)
    return create_engine(
        db_url,
        pool_size=3,
        max_overflow=2,
        pool_pre_ping=True,
        pool_recycle=300
    )
def get_db_connection():
    return get_engine().raw_connection()

_PBKDF2_ITER = 200_000

def hash_password(password):
    """Hash con sal (PBKDF2-HMAC-SHA256). Formato: pbkdf2$iteraciones$sal$hash"""
    sal = uuid.uuid4().hex[:16]
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), sal.encode(), _PBKDF2_ITER).hex()
    return f"pbkdf2${_PBKDF2_ITER}${sal}${dk}"

def hash_legacy(password):
    return hashlib.sha256(password.encode()).hexdigest()

def verificar_password(guardado, password):
    """Devuelve (coincide, requiere_actualizar). Acepta hashes antiguos SHA-256 y los migra al iniciar sesión."""
    guardado = str(guardado or "")
    if guardado.startswith("pbkdf2$"):
        try:
            _, it, sal, dk = guardado.split("$")
            calc = hashlib.pbkdf2_hmac("sha256", password.encode(), sal.encode(), int(it)).hex()
            return hmac.compare_digest(calc, dk), False
        except Exception:
            return False, False
    ok = hmac.compare_digest(guardado, hash_legacy(password))
    return ok, ok

def num_seguro(v):
    try:
        x = float(v)
        return 0.0 if x != x else x
    except Exception:
        return 0.0

def hoy_gt():
    """Fecha actual en Guatemala (UTC-6, sin horario de verano). Evita que el servidor en UTC adelante el día."""
    return datetime.now(timezone(timedelta(hours=-6))).date()

# Estructura contable formal (ordenada por código):
# 1 Activo (1.1 Corriente, 1.2 No Corriente) · 2 Pasivo (2.1 Corriente, 2.2 No Corriente) · 3 Patrimonio / Capital
# 4 Ingresos · 5 Costos (5.1 Costo de Ventas) · 6 Gastos (6.1 Gastos de Operación)
NOMENCLATURA_BASE = [
    ("1.1.01.01", "Caja General (Efectivo)", "Activo"),
    ("1.1.01.02", "Bancos", "Activo"),
    ("1.1.01.03", "Tarjetas de Crédito / Débito por Cobrar", "Activo"),
    ("1.1.02.01", "Clientes / Cuentas por Cobrar", "Activo"),
    ("1.1.03.01", "IVA por Cobrar (Crédito Fiscal)", "Activo"),
    ("1.1.03.02", "ISR Retenido por Acreditar", "Activo"),
    ("1.1.03.03", "Constancias de Retención IVA Recibidas", "Activo"),
    ("1.1.04.01", "Inventario de Mercaderías", "Activo"),
    ("1.2.01.01", "Mobiliario y Equipo", "Activo"),
    ("1.2.01.02", "Vehículos", "Activo"),
    ("2.1.01.01", "Proveedores / Cuentas por Pagar", "Pasivo"),
    ("2.1.01.02", "Tarjetas de Crédito Corporativas por Pagar", "Pasivo"),
    ("2.1.02.01", "IVA por Pagar (Débito Fiscal)", "Pasivo"),
    ("2.1.03.01", "Retenciones ISR por Pagar", "Pasivo"),
    ("2.1.03.02", "Retenciones IVA por Pagar", "Pasivo"),
    ("2.1.03.99", "Provisión ISR por Pagar", "Pasivo"),
    ("2.2.01.01", "Préstamos Bancarios a Largo Plazo", "Pasivo"),
    ("3.1.01.01", "Capital Autorizado", "Capital"),
    ("3.1.01.02", "(-) Capital por Suscribir", "Capital"),
    ("3.1.01.03", "Capital Suscrito", "Capital"),
    ("3.1.01.04", "(-) Capital por Pagar (Accionistas)", "Capital"),
    ("3.1.01.05", "Capital Pagado", "Capital"),
    ("3.1.02.01", "Reserva Legal (5%)", "Capital"),
    ("3.1.02.02", "Resultados Acumulados", "Capital"),
    ("3.2.01.01", "Utilidad Líquida / Distribuible del Ejercicio", "Capital"),
    ("4.1.01.01", "Ventas de Mercaderías", "Ingreso"),
    ("4.1.01.02", "Servicios Contables y Profesionales", "Ingreso"),
    ("4.1.01.03", "Servicios de Transporte y Fletes", "Ingreso"),
    ("4.2.01.01", "Otros Ingresos", "Ingreso"),
    ("5.1.01.01", "Costo de Ventas", "Costo"),
    ("6.1.01.01", "Sueldos y Prestaciones", "Gasto"),
    ("6.1.01.02", "Honorarios Profesionales", "Gasto"),
    ("6.1.01.03", "Alquileres", "Gasto"),
    ("6.1.01.04", "Combustibles", "Gasto"),
    ("6.1.01.05", "Compras Directas a Gasto", "Gasto"),
    ("6.1.01.99", "Gastos Generales", "Gasto"),
    ("6.2.01.01", "Intereses y Gastos Financieros", "Gasto"),
    ("6.2.01.02", "Otros Gastos", "Gasto"),
]
TIPO_POR_GRUPO = {"1": "Activo", "2": "Pasivo", "3": "Capital", "4": "Ingreso", "5": "Costo", "6": "Gasto"}
GRUPOS_CUENTA = {"1": "1. Activo", "2": "2. Pasivo", "3": "3. Patrimonio / Capital", "4": "4. Ingresos", "5": "5. Costos", "6": "6. Gastos"}
SUBGRUPOS_CUENTA = {"1.1": "1.1 Activo Corriente", "1.2": "1.2 Activo No Corriente", "2.1": "2.1 Pasivo Corriente",
                    "2.2": "2.2 Pasivo No Corriente", "3.1": "3.1 Capital", "3.2": "3.2 Resultados", "4.1": "4.1 Ingresos Operacionales",
                    "4.2": "4.2 Otros Ingresos", "5.1": "5.1 Costo de Ventas", "6.1": "6.1 Gastos de Operación",
                    "6.2": "6.2 Otros Gastos y Gastos Financieros"}

def orden_codigo(codigo):
    """Clave de orden natural por código contable (1.1.01.01 < 1.1.01.02 < 1.2... < 2...)."""
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in str(codigo).split("."))

def grupo_cuenta(codigo):
    cod = str(codigo)
    return GRUPOS_CUENTA.get(cod[:1], "Otros"), SUBGRUPOS_CUENTA.get(".".join(cod.split(".")[:2]), ".".join(cod.split(".")[:2]))

def seccion_er(codigo, tipo):
    """Sección del Estado de Resultados: ING ingresos operacionales, OIN otros ingresos (4.2), COS costo de ventas,
    GAS gastos de operación u OGA otros gastos / gastos financieros (6.2)."""
    cod = str(codigo)
    if tipo == "Ingreso":
        return "OIN" if cod.startswith("4.2") else "ING"
    if tipo == "Costo" or cod.startswith("5.1.01"):
        return "COS"
    return "OGA" if cod.startswith("6.2") else "GAS"

@st.cache_data(ttl=600, show_spinner=False)
def sembrar_nomenclatura_inicial(empresa_id):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM nomenclatura WHERE empresa_id = %s", (str(empresa_id),))
    if c.fetchone()[0] == 0:
        for cod, nom, t in NOMENCLATURA_BASE:
            c.execute("INSERT INTO nomenclatura (empresa_id, codigo, nombre, tipo) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                      (str(empresa_id), cod, nom, t))
        conn.commit()
    conn.close()
    return True

def completar_nomenclatura(empresa_id):
    """Agrega solo las cuentas de la estructura formal que la empresa aún no tiene. Devuelve cuántas agregó."""
    conn = get_db_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT codigo FROM nomenclatura WHERE empresa_id = %s", (str(empresa_id),))
        existentes = {r[0] for r in c.fetchall()}
        nuevas = [(cod, nom, t) for cod, nom, t in NOMENCLATURA_BASE if cod not in existentes]
        for cod, nom, t in nuevas:
            c.execute("INSERT INTO nomenclatura (empresa_id, codigo, nombre, tipo) VALUES (%s, %s, %s, %s)", (str(empresa_id), cod, nom, t))
        conn.commit()
        conn.close()
        st.cache_data.clear()
        return len(nuevas)
    except Exception:
        try:
            conn.rollback()
            conn.close()
        except Exception:
            pass
        raise

def vista_previa_migracion(empresa_id):
    """Cuenta lo que modificaría la migración a la estructura formal (sin cambiar nada)."""
    emp = str(empresa_id)
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT codigo, nombre FROM nomenclatura WHERE empresa_id = %s AND codigo LIKE %s ORDER BY codigo", (emp, "5.1.02.%"))
    cuentas = c.fetchall()
    c.execute("SELECT COUNT(*) FROM libro_diario WHERE empresa_id = %s AND codigo_cuenta LIKE %s", (emp, "5.1.02.%"))
    lineas = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM libro_diario WHERE empresa_id = %s AND codigo_cuenta = %s AND concepto LIKE %s", (emp, "5.1.01.01", "Factura Compra%"))
    compras = c.fetchone()[0]
    c.execute("SELECT codigo FROM nomenclatura WHERE empresa_id = %s", (emp,))
    existentes = {r[0] for r in c.fetchall()}
    conn.close()
    faltan = [cod for cod, _, _ in NOMENCLATURA_BASE if cod not in existentes]
    return {"cuentas_gasto": cuentas, "lineas_gasto": lineas, "lineas_compras_5101": compras, "faltantes": faltan}

def migrar_nomenclatura(empresa_id, reclasificar_compras=True):
    """Lleva la nomenclatura de la empresa a la estructura formal:
    gastos 5.1.02.xx -> 6.1.01.xx, 5.1.01.01 -> Costo de Ventas (tipo Costo) y completa las cuentas faltantes.
    Actualiza nomenclatura, libro_diario y facturas.cuenta_nomenclatura de esa empresa."""
    emp = str(empresa_id)
    res = {"renumeradas": [], "omitidas": [], "lineas_diario": 0, "facturas": 0, "compras_reclasificadas": 0, "cuentas_nuevas": 0}
    conn = None
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT codigo FROM nomenclatura WHERE empresa_id = %s", (emp,))
        existentes = {r[0] for r in c.fetchall()}
        # 1) Gastos antiguos 5.1.02.xx -> 6.1.01.xx
        for cod in sorted(x for x in existentes if x.startswith("5.1.02.")):
            nuevo = "6.1.01." + cod[len("5.1.02."):]
            if nuevo in existentes:
                res["omitidas"].append(f"{cod} (ya existe {nuevo})")
                continue
            c.execute("UPDATE nomenclatura SET codigo = %s WHERE empresa_id = %s AND codigo = %s", (nuevo, emp, cod))
            c.execute("UPDATE libro_diario SET codigo_cuenta = %s WHERE empresa_id = %s AND codigo_cuenta = %s", (nuevo, emp, cod))
            res["lineas_diario"] += max(c.rowcount, 0)
            c.execute("UPDATE facturas SET cuenta_nomenclatura = REPLACE(cuenta_nomenclatura, %s, %s) WHERE empresa_id = %s AND cuenta_nomenclatura LIKE %s",
                      (cod, nuevo, emp, cod + "%"))
            res["facturas"] += max(c.rowcount, 0)
            existentes.discard(cod)
            existentes.add(nuevo)
            res["renumeradas"].append(f"{cod} → {nuevo}")
        # 2) 5.1.01.01 pasa a ser exclusivamente Costo de Ventas
        if "5.1.01.01" in existentes:
            if reclasificar_compras:
                if "6.1.01.05" not in existentes:
                    c.execute("INSERT INTO nomenclatura (empresa_id, codigo, nombre, tipo) VALUES (%s, %s, %s, %s)", (emp, "6.1.01.05", "Compras Directas a Gasto", "Gasto"))
                    existentes.add("6.1.01.05")
                    res["cuentas_nuevas"] += 1
                c.execute("UPDATE libro_diario SET codigo_cuenta = %s, nombre_cuenta = %s WHERE empresa_id = %s AND codigo_cuenta = %s AND concepto LIKE %s",
                          ("6.1.01.05", "Compras Directas a Gasto", emp, "5.1.01.01", "Factura Compra%"))
                res["compras_reclasificadas"] = max(c.rowcount, 0)
                c.execute("UPDATE facturas SET cuenta_nomenclatura = %s WHERE empresa_id = %s AND tipo = %s AND cuenta_nomenclatura LIKE %s",
                          ("6.1.01.05 - Compras Directas a Gasto", emp, "COMPRA", "5.1.01.01%"))
            c.execute("UPDATE nomenclatura SET nombre = %s, tipo = %s WHERE empresa_id = %s AND codigo = %s", ("Costo de Ventas", "Costo", emp, "5.1.01.01"))
            c.execute("UPDATE libro_diario SET nombre_cuenta = %s WHERE empresa_id = %s AND codigo_cuenta = %s", ("Costo de Ventas", emp, "5.1.01.01"))
        # 3) Completar las cuentas faltantes de la estructura formal
        for cod, nom, t in NOMENCLATURA_BASE:
            if cod not in existentes:
                c.execute("INSERT INTO nomenclatura (empresa_id, codigo, nombre, tipo) VALUES (%s, %s, %s, %s)", (emp, cod, nom, t))
                existentes.add(cod)
                res["cuentas_nuevas"] += 1
        conn.commit()
        conn.close()
        st.cache_data.clear()
        return res
    except Exception:
        try:
            if conn:
                conn.rollback()
                conn.close()
        except Exception:
            pass
        raise
def aplicar_compensacion_iva_balance(df_activos, df_pasivos):
    iva_cob = D(df_activos.loc[df_activos["codigo"].astype(str) == "1.1.03.01", "Saldo"].sum())
    iva_pag = D(df_pasivos.loc[df_pasivos["codigo"].astype(str) == "2.1.02.01", "Saldo"].sum())
    comp = min(max(iva_cob, Decimal("0.00")), max(iva_pag, Decimal("0.00")))
    if comp > Decimal("0.00"):
        df_activos = df_activos.copy()
        df_pasivos = df_pasivos.copy()
        df_activos.loc[df_activos["codigo"].astype(str) == "1.1.03.01", "Saldo"] = float(iva_cob - comp)
        df_pasivos.loc[df_pasivos["codigo"].astype(str) == "2.1.02.01", "Saldo"] = float(iva_pag - comp)
        df_activos = df_activos[df_activos["Saldo"].abs() >= 0.01]
        df_pasivos = df_pasivos[df_pasivos["Saldo"].abs() >= 0.01]
    return df_activos, df_pasivos
def calcular_impuesto_renta(regimen_empresa, total_ingresos, utilidad_antes_impuestos, tipo_contribuyente="S. A."):
    """
    Fuente única de verdad con Decimal para ISR, Reserva Legal (5%) y Utilidad Líquida.
    """
    ing = D(total_ingresos)
    uai = D(utilidad_antes_impuestos)
    impuesto = Decimal("0.00")
    tasa_desc = "0%"
    regimen_str = str(regimen_empresa)

    reg_low = regimen_str.lower()
    if "pequeño contribuyente" in reg_low or "pequeno contribuyente" in reg_low:
        impuesto = (ing * Decimal("0.05")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        tasa_desc = "5% Pequeño Contribuyente"
    elif "opcional simplificado" in reg_low:
        if ing <= Decimal("30000.00"):
            impuesto = (ing * Decimal("0.05")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            tasa_desc = "5% Régimen Opcional"
        else:
            excedente = ing - Decimal("30000.00")
            impuesto = (Decimal("1500.00") + excedente * Decimal("0.07")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            tasa_desc = "5% y 7% s/ Excedente"
    elif "utilidades" in reg_low or "25%" in reg_low:
        if uai > Decimal("0.00"):
            impuesto = (uai * Decimal("0.25")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            tasa_desc = "25% s/ Utilidad Neta"
        else:
            tasa_desc = "25% (Pérdida Fiscal)"
    utilidad_despues_isr = (uai - impuesto).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    es_sa = "S. A." in str(tipo_contribuyente).upper() or "SOCIEDAD ANÓNIMA" in str(tipo_contribuyente).upper()
    if es_sa and utilidad_despues_isr > Decimal("0.00"):
        reserva_legal = (utilidad_despues_isr * Decimal("0.05")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        reserva_legal = Decimal("0.00")

    ganancia_neta = (utilidad_despues_isr - reserva_legal).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(impuesto), float(ganancia_neta), tasa_desc, float(reserva_legal), float(utilidad_despues_isr)

# ==========================================
# CÁLCULO DE RETENCIONES (COMPRAS Y VENTAS)
# ==========================================
LIMITE_RETENCION_ISR = 2800.0   # umbral sugerido por la aplicación para activar la retención de ISR

def calc_isr(base, tipo):
    """Retención ISR sobre la base imponible. Devuelve (tasa, monto).
    '7% Excedente': 5% hasta Q30,000 y 7% sobre el excedente (nunca negativo)."""
    t = str(tipo)
    base = float(base or 0.0)
    if base <= 0 or "No Aplica" in t:
        return 0.0, 0.0
    if "10%" in t:
        return 0.10, round(base * 0.10, 2)
    if "7%" in t:
        if base <= 30000.0:
            return 0.05, round(base * 0.05, 2)
        return 0.07, round(1500.0 + (base - 30000.0) * 0.07, 2)
    if "5%" in t:
        return 0.05, round(base * 0.05, 2)
    return 0.0, 0.0

def calc_iva_retenido(iva, tipo):
    """Retención de IVA sobre el IVA de la factura. Devuelve (tasa, monto)."""
    t = str(tipo)
    iva = float(iva or 0.0)
    if iva <= 0 or "No Aplica" in t:
        return 0.0, 0.0
    if "100%" in t:
        tasa = 1.0
    elif "25%" in t:
        tasa = 0.25
    elif "15%" in t:
        tasa = 0.15
    else:
        return 0.0, 0.0
    return tasa, round(iva * tasa, 2)

def calcular_retenciones(total, subtotal, iva, aplica_isr, tipo_isr, aplica_iva, tipo_iva):
    """Devuelve dict con tasas, montos y líquido a pagar (total - retenciones)."""
    t_isr, m_isr = calc_isr(subtotal, tipo_isr) if aplica_isr else (0.0, 0.0)
    t_iva, m_iva = calc_iva_retenido(iva, tipo_iva) if aplica_iva else (0.0, 0.0)
    liq = round(float(total) - m_isr - m_iva, 2)
    return {"t_isr": t_isr, "m_isr": m_isr, "t_iva": t_iva, "m_iva": m_iva, "liq": liq}

# ---- BEGIN HELPERS DTE ----
# ==========================================
# EXTRACTOR DE DATOS FEL SAT GUATEMALA (PDF y XML)
# ==========================================
_AMT = r"(\d{1,3}(?:,\d{3})+\.\d{2}|\d+\.\d{2})"
_UUID = r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"
_MESES = {"ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8,
          "sep": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12}

def _limpiar_nit(valor):
    v = re.sub(r"[\s\-]", "", str(valor or "")).upper()
    return "CF" if v in ("CF", "C/F") else v

def _a_float(s):
    return float(str(s).replace(",", ""))

def _parse_fecha(s):
    s = str(s or "")
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except Exception:
            pass
    m = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", s)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except Exception:
            pass
    m = re.search(r"(\d{1,2})\s*(?:de)?[\s\-/]*([A-Za-zÁÉÍÓÚáéíóú]{3,10})\.?[\s\-/,]*(?:de)?[\s\-/]*(\d{4})", s)
    if m:
        mes_txt = (m.group(2).lower().replace("á", "a").replace("é", "e").replace("í", "i")
                   .replace("ó", "o").replace("ú", "u"))[:3]
        mes = _MESES.get(mes_txt)
        if mes:
            try:
                return date(int(m.group(3)), mes, int(m.group(1)))
            except Exception:
                pass
    return None

def _linea_tras_etiqueta(texto, patron_etiqueta):
    """Devuelve el valor que sigue a una etiqueta: en la misma línea o, si está vacía, en la siguiente."""
    m = re.search(patron_etiqueta + r"[ \t]*[:\.\-]?[ \t]*([^\n\r]*)", texto, re.I)
    if not m:
        return ""
    val = m.group(1).strip()
    if not val:
        for linea in texto[m.end():].splitlines():
            if linea.strip():
                val = linea.strip()
                break
    return val

def _limpiar_nombre(val):
    val = re.split(
        r"\s{3,}|\s+(?:NIT|Nombre|Serie|Fecha|N[uú]mero|Direcci[oó]n|Correo|Tel[eé]fono|Firma|Certificador|Documento|Autorizaci[oó]n)\b",
        str(val or ""), flags=re.I)[0]
    val = val.strip(" :-\t")
    if not val or re.fullmatch(r"[\d\-\sKk/]+", val):
        return ""
    if " " not in val and len(val) >= 28 and re.fullmatch(r"[A-Za-z0-9+/=_\-]+", val):
        return ""
    return val

def _extraer_total(texto):
    m = list(re.finditer(r"Gran\s+Total[^0-9]{0,60}" + _AMT, texto, re.I))
    if m:
        return _a_float(m[-1].group(1))
    m = list(re.finditer(r"Total\s+(?:General|a\s+Pagar)[^0-9]{0,40}" + _AMT, texto, re.I))
    if m:
        return _a_float(m[-1].group(1))
    m = list(re.finditer(r"\bTOTAL(?:ES)?\b(?!\s*(?:IVA|impuestos?|descuentos?|exentos?|gravados?|sin|de\s+(?:IVA|impuestos?|descuentos?)))[^0-9\n]{0,30}" + _AMT,
                         texto, re.I))
    if m:
        return max(_a_float(x.group(1)) for x in m)
    return 0.0

def _extraer_firma(texto):
    """Firma electrónica del PDF FEL: texto largo (hex/base64) que sigue a la etiqueta; nunca se mezcla con el DTE ni la serie."""
    m = re.search(r"Firma\s+Electr[oó]nica[\s:\.\-]*", texto, re.I)
    if not m:
        return ""
    partes = []
    for linea in texto[m.end():m.end() + 2000].splitlines():
        l = linea.strip()
        if not l:
            if partes:
                break
            continue
        tokens = l.split()
        if all(re.fullmatch(r"[A-Za-z0-9+/=_\-]{12,}", t) for t in tokens):
            partes.append("".join(tokens))
        else:
            if not partes and tokens and re.fullmatch(r"[A-Za-z0-9+/=_\-]{20,}", tokens[0]):
                partes.append(tokens[0])
            break
    firma = "".join(partes)
    return firma[:600] if len(firma) >= 20 else ""

def _numero_dte(texto, serie_val=""):
    """Número de DTE (ej. 2085965517). Nunca devuelve el número de autorización (UUID) ni la firma."""
    for patron in (r"N[uú]mero\s+(?:de\s+)?DTE[\s:\.\-#]*([0-9]{5,})",
                   r"N[uú]mero\s+de\s+Factura[\s:\.\-#]*([0-9]{5,})",
                   r"\bDTE\b[\s:\.\-#]*(?:No\.?|N[°º]|N[uú]mero)?[\s:\.\-#]*([0-9]{7,})"):
        m = re.search(patron, texto, re.I)
        if m:
            return m.group(1)
    if serie_val:
        i = texto.find(serie_val)
        if i >= 0:
            cerca = texto[max(0, i - 120): i + len(serie_val) + 160]
            m = re.search(r"(?<![0-9A-Za-z\-])([0-9]{9,12})(?![0-9A-Za-z\-])", cerca)
            if m:
                return m.group(1)
    return ""

def _parse_texto_dte(texto):
    datos = {"numero_dte": "", "numero_dte_corto": "", "numero_autorizacion": "", "serie": "", "fecha": None,
             "emisor_nombre": "", "emisor_nit": "", "receptor_nombre": "", "receptor_nit": "",
             "total": 0.0, "iva_doc": None, "es_pequeno": False, "origen": "pdf", "firma_electronica": ""}

    if re.search(r"Peque[ñn]o\s+Contribuyente|no\s+genera\s+derecho\s+a\s+cr[eé]dito\s+fiscal", texto, re.I):
        datos["es_pequeno"] = True

    m = re.search(r"Autorizaci[oó]n[\s:\.\-]*(?:N[uú]mero\s*)?(" + _UUID + ")", texto, re.I) or re.search("(" + _UUID + ")", texto)
    if m:
        datos["numero_autorizacion"] = m.group(1).upper()

    m = re.search(r"\bSerie\b[\s:\.\-]*([A-Fa-f0-9]{6,})", texto, re.I)
    if m:
        datos["serie"] = m.group(1).upper()

    datos["numero_dte"] = _numero_dte(texto, datos["serie"])
    datos["numero_dte_corto"] = datos["numero_dte"]

    fecha_txt = _linea_tras_etiqueta(texto, r"Fecha(?:\s+y\s+hora)?\s+de\s+emisi[oó]n")
    datos["fecha"] = _parse_fecha(fecha_txt) or _parse_fecha(texto)

    m = re.search(r"N\.?\s*I\.?\s*T\.?\s*(?:del\s+)?Emisor[\s:\.\-]*([0-9]+-?[0-9Kk]?)", texto, re.I)
    if m:
        datos["emisor_nit"] = _limpiar_nit(m.group(1))
    m = re.search(r"(?:N\.?\s*I\.?\s*T\.?|ID)\s*(?:del\s+)?Receptor[\s:\.\-]*(C\s*/?\s*F\b|[0-9]+-?[0-9Kk]?)", texto, re.I)
    if m:
        datos["receptor_nit"] = _limpiar_nit(m.group(1))

    for et in (r"Nombre\s+(?:del\s+)?Emisor", r"Raz[oó]n\s+Social\s+(?:del\s+)?Emisor", r"\bEmisor\b"):
        val = _limpiar_nombre(_linea_tras_etiqueta(texto, et))
        if val:
            datos["emisor_nombre"] = val
            break
    for et in (r"Nombre\s+(?:del\s+)?Receptor", r"Raz[oó]n\s+Social\s+(?:del\s+)?Receptor", r"\bReceptor\b"):
        val = _limpiar_nombre(_linea_tras_etiqueta(texto, et))
        if val:
            datos["receptor_nombre"] = val
            break
    if datos["receptor_nit"] == "CF":
        datos["receptor_nombre"] = "CONSUMIDOR FINAL"

    datos["total"] = _extraer_total(texto)
    datos["firma_electronica"] = _extraer_firma(texto)
    if datos["numero_dte"] and datos["numero_dte"] in (datos["firma_electronica"], datos["numero_autorizacion"]):
        datos["numero_dte"] = ""
    if datos["firma_electronica"] and datos["firma_electronica"] == datos["numero_autorizacion"]:
        datos["firma_electronica"] = ""
    datos["numero_dte_corto"] = datos["numero_dte"]
    datos["idp_doc"] = 0.0
    datos["idp_mencionado"] = bool(re.search(r"\bIDP\b|Distribuci[oó]n\s+de\s+Petr[oó]leo|\bPETR[OÓ]LEO\b", texto, re.I))
    datos["texto"] = texto
    datos["faltantes"] = [n for n, k in (("Número DTE", "numero_dte"), ("Fecha", "fecha"), ("NIT emisor", "emisor_nit"),
                                          ("Nombre emisor", "emisor_nombre"), ("Total", "total")) if not datos.get(k)]
    return datos

def _extraer_datos_pdf(data):
    if not PdfReader:
        return {"_error": "No está instalada la librería pypdf. Agrega 'pypdf' a requirements.txt."}
    try:
        lector = PdfReader(io.BytesIO(data))
        if getattr(lector, "is_encrypted", False):
            try:
                lector.decrypt("")
            except Exception:
                return {"_error": "El PDF está protegido con contraseña."}
        intentos = []
        for modo in (None, "layout"):
            try:
                if modo:
                    txt = "\n".join((p.extract_text(extraction_mode=modo) or "") for p in lector.pages)
                else:
                    txt = "\n".join((p.extract_text() or "") for p in lector.pages)
            except Exception:
                continue
            if txt.strip():
                intentos.append(_parse_texto_dte(txt))
        if not intentos:
            return {"_error": "El PDF no contiene texto legible (parece una imagen o escaneo). Usa el PDF/XML original que emite la SAT o ingresa los datos manualmente."}
        return min(intentos, key=lambda d: len(d["faltantes"]))
    except Exception as e:
        return {"_error": f"No se pudo leer el PDF: {e}"}

def _extraer_datos_xml(data):
    low = data[:4000].lower()
    if b"<!doctype" in low or b"<!entity" in low:
        return {"_error": "XML rechazado por seguridad (contiene DOCTYPE/ENTITY)."}
    try:
        root = ET.fromstring(data)
    except Exception as e:
        return {"_error": f"No se pudo leer el XML: {e}"}

    def local(tag):
        return tag.split("}")[-1]

    def primero(nombre):
        for el in root.iter():
            if local(el.tag) == nombre:
                return el
        return None

    datos = {"numero_dte": "", "numero_dte_corto": "", "numero_autorizacion": "", "serie": "", "fecha": None,
             "emisor_nombre": "", "emisor_nit": "", "receptor_nombre": "", "receptor_nit": "",
             "total": 0.0, "iva_doc": None, "es_pequeno": False, "origen": "xml", "texto": ""}
    gen = primero("DatosGenerales")
    if gen is not None:
        datos["fecha"] = _parse_fecha(gen.attrib.get("FechaHoraEmision", ""))
    em = primero("Emisor")
    if em is not None:
        datos["emisor_nit"] = _limpiar_nit(em.attrib.get("NITEmisor", ""))
        datos["emisor_nombre"] = (em.attrib.get("NombreEmisor") or em.attrib.get("NombreComercial") or "").strip()
        datos["es_pequeno"] = str(em.attrib.get("AfiliacionIVA", "")).upper().startswith("PEQ")
    rc = primero("Receptor")
    if rc is not None:
        datos["receptor_nit"] = _limpiar_nit(rc.attrib.get("IDReceptor", ""))
        datos["receptor_nombre"] = (rc.attrib.get("NombreReceptor") or "").strip()
        if datos["receptor_nit"] == "CF":
            datos["receptor_nombre"] = "CONSUMIDOR FINAL"
    na = primero("NumeroAutorizacion")
    if na is not None:
        datos["numero_autorizacion"] = (na.text or "").strip().upper()
        datos["numero_dte"] = str(na.attrib.get("Numero", "")).strip()
        datos["numero_dte_corto"] = datos["numero_dte"]
        datos["serie"] = na.attrib.get("Serie", "")
    gt = primero("GranTotal")
    if gt is not None and (gt.text or "").strip():
        try:
            datos["total"] = _a_float(gt.text.strip())
        except Exception:
            pass
    datos["idp_doc"] = 0.0
    for el in root.iter():
        if local(el.tag) == "TotalImpuesto":
            nombre_imp = str(el.attrib.get("NombreCorto", "")).upper()
            try:
                monto_imp = _a_float(el.attrib.get("TotalMontoImpuesto", "0"))
            except Exception:
                continue
            if nombre_imp == "IVA":
                datos["iva_doc"] = monto_imp
            elif nombre_imp.startswith("PETR") or nombre_imp.startswith("IDP"):
                datos["idp_doc"] += monto_imp
    datos["idp_mencionado"] = datos["idp_doc"] > 0
    firmas = [(el.text or "").strip().replace("\n", "").replace(" ", "") for el in root.iter() if local(el.tag) == "SignatureValue"]
    datos["firma_electronica"] = (firmas[-1] if firmas else "")[:600]
    datos["faltantes"] = [n for n, k in (("Número DTE", "numero_dte"), ("Fecha", "fecha"), ("NIT emisor", "emisor_nit"),
                                          ("Nombre emisor", "emisor_nombre"), ("Total", "total")) if not datos.get(k)]
    return datos

def extraer_datos_dte_bytes(data, nombre=""):
    inicio = data.lstrip()[:1]
    if str(nombre).lower().endswith(".xml") or inicio == b"<":
        return _extraer_datos_xml(data)
    return _extraer_datos_pdf(data)

def extraer_datos_dte_sat(archivo):
    """Compatibilidad: recibe el archivo subido en Streamlit (PDF o XML) y devuelve los datos leídos."""
    try:
        data = archivo.getvalue()
    except AttributeError:
        data = archivo.read()
    return extraer_datos_dte_bytes(data, getattr(archivo, "name", ""))
# ---- END HELPERS DTE ----

extraer_datos_pdf_fel = extraer_datos_dte_sat

@st.cache_data(show_spinner=False)
def extraer_cache(data, nombre):
    return extraer_datos_dte_bytes(data, nombre)

def cargar_dte_ui(titulo, key):
    """Muestra el cargador de PDF/XML FEL, lee los datos y devuelve (datos, firma_del_archivo)."""
    pre, sig = {}, "manual"
    archivo = st.file_uploader(titulo, type=["pdf", "xml"], key=key)
    if archivo is not None:
        sig = f"{archivo.name}_{archivo.size}"
        pre = extraer_cache(archivo.getvalue(), archivo.name)
        if pre.get("_error"):
            st.error(f"❌ {pre['_error']}")
            pre = {}
        else:
            if pre.get("numero_dte") or pre.get("total"):
                st.success(f"✅ Documento leído ({pre.get('origen', 'pdf').upper()}): DTE {pre.get('numero_dte') or 's/n'} — Total Q {pre.get('total', 0.0):,.2f}")
            if pre.get("faltantes"):
                st.warning("No se pudo leer: " + ", ".join(pre["faltantes"]) + ". Complétalos manualmente en el formulario.")
            with st.expander("🔍 Diagnóstico de lectura del documento"):
                st.json({k: str(v) for k, v in pre.items() if k not in ("texto", "faltantes")})
                if pre.get("texto"):
                    st.text_area("Texto leído del PDF", pre["texto"][:5000], height=220, key=f"diag_{key}_{sig}")
    return pre, sig

@st.cache_data(ttl=120, show_spinner=False)
def leer_productos(empresa_id=None):
    cols = ["id", "codigo", "descripcion", "existencia", "costo_promedio", "precio_venta"]
    try:
        df = pd.read_sql_query(
            "SELECT id, codigo, descripcion, existencia, costo_promedio, precio_venta FROM productos ORDER BY codigo ASC",
            get_engine()
        )
        for col in ("existencia", "costo_promedio", "precio_venta"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
        return df
    except Exception:
        return pd.DataFrame(columns=cols)
def leer_kardex_por_empresa(empresa_id):
    """Devuelve solo los productos con movimientos o creados por la empresa activa,
    calculando Existencia y Costo Promedio exclusivamente con sus propias Compras y Ventas."""
    cols = ["id", "codigo", "descripcion", "existencia", "costo_promedio", "precio_venta"]
    if not empresa_id:
        return pd.DataFrame(columns=cols)
    emp = str(empresa_id)
    engine = get_engine()
    try:
        df_movs = pd.read_sql_query("""
            SELECT fi.producto_id, fi.cantidad, fi.costo_total,
                   f.tipo, f.fecha, f.created_at, fi.created_at AS item_created
            FROM factura_items fi
            JOIN facturas f ON f.id = fi.factura_id AND f.empresa_id = fi.empresa_id
            WHERE fi.empresa_id = %s
            ORDER BY f.fecha ASC, f.created_at ASC, fi.created_at ASC
        """, engine, params=(emp,))

        # Calcular existencia y costo promedio ponderado solo para esta empresa
        estado = {}
        for _, r in df_movs.iterrows():
            pid = str(r["producto_id"])
            cant = float(r["cantidad"] or 0.0)
            cst = float(r["costo_total"] or 0.0)
            if pid not in estado:
                estado[pid] = {"ex": 0.0, "cp": 0.0}
            if r["tipo"] == "COMPRA":
                ex_ant, cp_ant = estado[pid]["ex"], estado[pid]["cp"]
                ex_n = ex_ant + cant
                cp_n = round(((ex_ant * cp_ant) + cst) / ex_n, 2) if ex_n > 0 else (round(cst / cant, 2) if cant > 0 else cp_ant)
                estado[pid]["ex"] = ex_n
                estado[pid]["cp"] = cp_n
            elif r["tipo"] == "VENTA":
                estado[pid]["ex"] = estado[pid]["ex"] - cant

        # Traer también productos creados directamente por esta empresa (aunque aún no tengan facturas)
        df_prods = pd.read_sql_query("""
            SELECT id, empresa_id, codigo, descripcion, precio_venta
            FROM productos
            ORDER BY codigo ASC
        """, engine)

        if df_prods.empty:
            return pd.DataFrame(columns=cols)

        df_prods["id_str"] = df_prods["id"].astype(str)
        df_prods["emp_str"] = df_prods["empresa_id"].astype(str)

        # Filtrar: solo productos con movimientos en esta empresa O creados por ella
        mask = df_prods["id_str"].isin(estado.keys()) | (df_prods["emp_str"] == emp)
        df_emp = df_prods[mask].copy()

        if df_emp.empty:
            return pd.DataFrame(columns=cols)

        df_emp["existencia"] = df_emp["id_str"].map(lambda x: estado.get(x, {}).get("ex", 0.0))
        df_emp["costo_promedio"] = df_emp["id_str"].map(lambda x: estado.get(x, {}).get("cp", 0.0))
        df_emp["precio_venta"] = pd.to_numeric(df_emp["precio_venta"], errors="coerce").fillna(0.0)

        return df_emp[cols].reset_index(drop=True)
    except Exception:
        return pd.DataFrame(columns=cols)

@st.cache_data(ttl=300, show_spinner=False)
def cargar_terceros(tipos):
    """Lee clientes/proveedores del directorio (terceros_corporativos y, si existe, terceros_corp)."""
    frames = []
    engine = get_engine()
    for tabla in ("terceros_corporativos", "terceros_corp"):
        try:
            df = pd.read_sql_query(f"SELECT nit, nombre FROM {tabla} WHERE tipo = ANY(%s)", engine, params=(list(tipos),))
            frames.append(df)
        except Exception:
            pass
    if not frames:
        return pd.DataFrame(columns=["nit", "nombre"])
    df = pd.concat(frames, ignore_index=True)
    df["nit"] = df["nit"].astype(str).str.strip().str.upper()
    df = df[df["nit"] != ""].drop_duplicates(subset="nit")
    return df.sort_values("nombre").reset_index(drop=True)

def listar_proveedores(empresa_id):
    """Proveedores del directorio + proveedores que ya tienen facturas de compra en la empresa."""
    base = cargar_terceros(("PROVEEDOR", "AMBOS"))
    try:
        df_f = pd.read_sql_query(
            "SELECT DISTINCT tercero_nit AS nit, tercero_nombre AS nombre FROM facturas WHERE empresa_id = %s AND tipo = 'COMPRA'",
            get_engine(), params=(str(empresa_id),))
        df_f["nit"] = df_f["nit"].astype(str).str.strip().str.upper()
        base = pd.concat([base, df_f], ignore_index=True)
    except Exception:
        pass
    if base.empty:
        return pd.DataFrame(columns=["nit", "nombre"])
    base["nit_key"] = base["nit"].apply(_limpiar_nit)
    base = base[base["nit_key"] != ""].drop_duplicates(subset="nit_key")
    return base.sort_values("nombre").reset_index(drop=True)

def registrar_partida_compra(c, empresa_id, fecha, cod_d, nom_d, cod_h, nom_h, sub, iva, m_isr, m_iva, liq, num_fac, prov_nombre, now_str,
                             factura_id=None, idp=0.0, cod_idp=None, nom_idp=None, partida_no=None):
    """Asienta la compra en el Libro Diario usando el mismo cursor/transacción de la factura (incluye IDP si existe)."""
    idp = float(idp or 0.0)
    debe_total = round(float(sub) + float(iva) + idp, 2)
    haber_total = round(float(m_isr) + float(m_iva) + float(liq), 2)
    if abs(debe_total - haber_total) > 0.01:
        raise ValueError(f"La partida no cuadra: Debe Q{debe_total:,.2f} vs Haber Q{haber_total:,.2f}")
    if partida_no is None:
        c.execute("SELECT COALESCE(MAX(partida_no), 0) + 1 FROM libro_diario WHERE empresa_id = %s", (str(empresa_id),))
        p_no = int(c.fetchone()[0])
    else:
        p_no = int(partida_no)
    glosa = f"Factura Compra {num_fac} de {prov_nombre}"
    q_ld = """
        INSERT INTO libro_diario (empresa_id, partida_no, fecha, codigo_cuenta, nombre_cuenta, debe, haber, concepto, referencia_id, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """
    f = str(fecha)
    c.execute(q_ld, (str(empresa_id), p_no, f, str(cod_d), str(nom_d), float(sub), 0.0, glosa, str(num_fac), now_str))
    if iva > 0:
        c.execute(q_ld, (str(empresa_id), p_no, f, "1.1.03.01", "IVA por Cobrar (Crédito Fiscal)", float(iva), 0.0, glosa, str(num_fac), now_str))
    if idp > 0:
        c.execute(q_ld, (str(empresa_id), p_no, f, str(cod_idp or cod_d), str(nom_idp or nom_d), idp, 0.0, f"{glosa} (IDP)", str(num_fac), now_str))
    if m_isr > 0:
        c.execute(q_ld, (str(empresa_id), p_no, f, "2.1.03.01", "Retenciones ISR por Pagar", 0.0, float(m_isr), glosa, str(num_fac), now_str))
    if m_iva > 0:
        c.execute(q_ld, (str(empresa_id), p_no, f, "2.1.03.02", "Retenciones IVA por Pagar", 0.0, float(m_iva), glosa, str(num_fac), now_str))
    c.execute(q_ld, (str(empresa_id), p_no, f, str(cod_h), str(nom_h), 0.0, float(liq), glosa, str(num_fac), now_str))
    return p_no

# ==========================================
# INVENTARIO RÁPIDO DESDE COMPRAS
# ==========================================
def init_db():
    """Crea (solo si faltan) las columnas y tablas nuevas. Primero consulta si existen para no pedir
    bloqueos sobre las tablas en cada sesión, y usa un tiempo máximo de espera para no colgar la app."""
    if st.session_state.get("_db_ok"):
        return

    def col(tabla, columna):
        return f"SELECT 1 FROM information_schema.columns WHERE table_name = '{tabla}' AND column_name = '{columna}'"

    pasos = (
        ("schema_idp", col("facturas", "idp"), "ALTER TABLE facturas ADD COLUMN IF NOT EXISTS idp NUMERIC DEFAULT 0"),
        ("schema_firma", col("facturas", "firma_electronica"), "ALTER TABLE facturas ADD COLUMN IF NOT EXISTS firma_electronica TEXT"),
        ("schema_constancia", col("facturas", "constancia_retencion"), "ALTER TABLE facturas ADD COLUMN IF NOT EXISTS constancia_retencion TEXT"),
        ("schema_constancia_fecha", col("facturas", "constancia_fecha"), "ALTER TABLE facturas ADD COLUMN IF NOT EXISTS constancia_fecha TEXT"),
        ("schema_constancia_monto", col("facturas", "constancia_monto"), "ALTER TABLE facturas ADD COLUMN IF NOT EXISTS constancia_monto NUMERIC DEFAULT 0"),
        ("schema_comprobante", col("facturas", "comprobante_credito"), "ALTER TABLE facturas ADD COLUMN IF NOT EXISTS comprobante_credito TEXT"),
        ("schema_items",
         "SELECT to_regclass('factura_items')",
         """CREATE TABLE IF NOT EXISTS factura_items (
                id TEXT PRIMARY KEY, factura_id TEXT NOT NULL, empresa_id TEXT NOT NULL, producto_id TEXT,
                descripcion TEXT, cantidad NUMERIC DEFAULT 0, costo_total NUMERIC DEFAULT 0, created_at TEXT)"""),
        ("schema_items_precio", col("factura_items", "precio_total"), "ALTER TABLE factura_items ADD COLUMN IF NOT EXISTS precio_total NUMERIC DEFAULT 0"),
        ("schema_kardex",
         "SELECT to_regclass('kardex_mov')",
         """CREATE TABLE IF NOT EXISTS kardex_mov (
                id TEXT PRIMARY KEY, empresa_id TEXT NOT NULL, producto_id TEXT NOT NULL, fecha TEXT, tipo TEXT,
                cantidad NUMERIC DEFAULT 0, costo_unitario NUMERIC DEFAULT 0, costo_total NUMERIC DEFAULT 0,
                existencia_saldo NUMERIC DEFAULT 0, costo_promedio_saldo NUMERIC DEFAULT 0,
                factura_id TEXT, referencia TEXT, descripcion TEXT, usuario TEXT, created_at TEXT)"""),
    )
    conn = None
    try:
        conn = get_db_connection()
    except Exception:
        for flag, _, _ in pasos:
            st.session_state[flag] = False
        st.session_state["fact_cols"] = set()
        st.session_state["items_cols"] = set()
        st.session_state["_db_ok"] = True
        return
    for flag, sql_existe, sql_crear in pasos:
        try:
            cur = conn.cursor()
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute(sql_existe)
            fila = cur.fetchone()
            if not bool(fila and fila[0]):
                cur.execute(sql_crear)
            conn.commit()
            st.session_state[flag] = True
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            st.session_state[flag] = False
    for clave, tabla in (("fact_cols", "facturas"), ("items_cols", "factura_items")):
        try:
            cur = conn.cursor()
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s", (tabla,))
            st.session_state[clave] = {r[0].lower() for r in cur.fetchall()}
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            st.session_state[clave] = set()
    try:
        conn.close()
    except Exception:
        pass
    st.session_state["_db_ok"] = True

asegurar_esquema = init_db

def agregar_columnas_extra(cols, vals, extras):
    """Agrega al INSERT solo las columnas opcionales que existen realmente en la tabla facturas."""
    existentes = st.session_state.get("fact_cols", set())
    for k, v in extras.items():
        if k in existentes:
            cols.append(k)
            vals.append(v)

def repartir_costos(totales, base):
    """Reparte la base de la factura entre las líneas de inventario según el peso de cada línea."""
    totales = [max(float(t or 0.0), 0.0) for t in totales]
    n = len(totales)
    if n == 0:
        return []
    s = sum(totales)
    pesos = [t / s for t in totales] if s > 0 else [1.0 / n] * n
    costos = [round(float(base) * w, 2) for w in pesos]
    costos[-1] = round(float(base) - sum(costos[:-1]), 2)
    return costos

def siguiente_codigo_producto(df_productos):
    try:
        nums = [int(re.sub(r"\D", "", str(x))) for x in df_productos["codigo"] if re.sub(r"\D", "", str(x))]
        return str(max(nums) + 1) if nums else "1"
    except Exception:
        return str(len(df_productos) + 1)

def crear_producto_db(empresa_id, codigo, descripcion, precio_venta=0.0):
    """Crea un producto en el catálogo del Kárdex (misma lógica del módulo Kárdex). Devuelve (id, error)."""
    conn = None
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS productos (
                id TEXT PRIMARY KEY, empresa_id TEXT, codigo TEXT NOT NULL, descripcion TEXT NOT NULL,
                existencia NUMERIC DEFAULT 0, costo_promedio NUMERIC DEFAULT 0, precio_venta NUMERIC DEFAULT 0, created_at TEXT
            );
        """)
        c.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'productos'")
        info = c.fetchall()
        nombres = [r[0].lower() for r in info]
        tipos = {r[0].lower(): r[1].lower() for r in info}
        c.execute("SELECT 1 FROM productos WHERE codigo = %s", (str(codigo).strip(),))
        if c.fetchone():
            conn.rollback(); conn.close()
            return None, f"Ya existe un producto con el código {codigo}."
        ts = int(datetime.now().timestamp())
        campos, valores = [], []
        pid = None
        if "id" in nombres:
            t_id = tipos.get("id", "")
            pid = (ts % 2147483647) if ("int" in t_id or "serial" in t_id) else f"prod-{ts}-{uuid.uuid4().hex[:4]}"
            campos.append("id"); valores.append(pid)
        if "empresa_id" in nombres:
            campos.append("empresa_id"); valores.append(str(empresa_id) if empresa_id else "global")
        campos += ["codigo", "descripcion", "existencia", "costo_promedio", "precio_venta"]
        valores += [str(codigo).strip(), str(descripcion).strip(), 0.0, 0.0, float(precio_venta or 0.0)]
        if "created_at" in nombres:
            campos.append("created_at"); valores.append(datetime.now().isoformat())
        c.execute(f"INSERT INTO productos ({', '.join(campos)}) VALUES ({', '.join(['%s'] * len(campos))})", tuple(valores))
        conn.commit(); conn.close()
        st.cache_data.clear()
        return pid, None
    except Exception as e:
        try:
            if conn:
                conn.rollback(); conn.close()
        except Exception:
            pass
        return None, str(e)

def mk_mov(empresa_id, fecha, factura_id, referencia, descripcion):
    """Contexto de un movimiento de Kárdex (se registra en la bitácora kardex_mov)."""
    usuario = ""
    try:
        usuario = st.session_state.user["username"]
    except Exception:
        pass
    return {"empresa_id": str(empresa_id), "fecha": str(fecha), "factura_id": (str(factura_id) if factura_id else None),
            "referencia": str(referencia or ""), "descripcion": str(descripcion or ""), "usuario": usuario}

def registrar_mov_kardex(c, mov, pid, tipo, cant, costo_total, saldo_ex, saldo_cp):
    """Escribe una línea en la bitácora del Kárdex (kardex_mov)."""
    if not mov or not st.session_state.get("schema_kardex"):
        return
    cant, costo_total = float(cant or 0), float(costo_total or 0)
    cu = round(costo_total / cant, 4) if cant else 0.0
    c.execute("""INSERT INTO kardex_mov (id, empresa_id, producto_id, fecha, tipo, cantidad, costo_unitario, costo_total,
                                         existencia_saldo, costo_promedio_saldo, factura_id, referencia, descripcion, usuario, created_at)
                 VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
              (f"km-{uuid.uuid4().hex[:14]}", mov["empresa_id"], str(pid), mov["fecha"], tipo, cant, cu, costo_total,
               float(saldo_ex or 0), float(saldo_cp or 0), mov.get("factura_id"), mov.get("referencia"),
               mov.get("descripcion"), mov.get("usuario"), datetime.now().isoformat()))

def aplicar_linea_kardex(c, pid, cant, costo, mov=None, tipo="ENTRADA"):
    """Suma existencias, recalcula el costo promedio ponderado y registra el movimiento."""
    c.execute("SELECT existencia, costo_promedio FROM productos WHERE id = %s", (pid,))
    r = c.fetchone()
    if not r:
        raise ValueError("Un producto de la operación ya no existe en el catálogo del Kárdex.")
    ex, co = float(r[0] or 0), float(r[1] or 0)
    cant, costo = float(cant or 0), float(costo or 0)
    nuevo = ex + cant
    if nuevo > 0:
        cp = round(((ex * co) + costo) / nuevo, 2)
    else:
        cp = round(costo / cant, 2) if cant else co
    c.execute("UPDATE productos SET existencia = %s, costo_promedio = %s WHERE id = %s", (nuevo, cp, pid))
    registrar_mov_kardex(c, mov, pid, tipo, cant, costo, nuevo, cp)

def revertir_linea_kardex(c, pid, cant, costo, mov=None, tipo="ANULA ENTRADA"):
    """Descuenta existencias de una línea y recalcula el costo promedio (inverso de aplicar_linea_kardex)."""
    c.execute("SELECT existencia, costo_promedio FROM productos WHERE id = %s", (pid,))
    r = c.fetchone()
    if not r:
        return
    ex, co = float(r[0] or 0), float(r[1] or 0)
    ex_n = max(ex - float(cant or 0), 0.0)
    co_n = round(max((ex * co - float(costo or 0)) / ex_n, 0.0), 2) if ex_n > 0 else co
    c.execute("UPDATE productos SET existencia = %s, costo_promedio = %s WHERE id = %s", (ex_n, co_n, pid))
    registrar_mov_kardex(c, mov, pid, tipo, cant, costo, ex_n, co_n)

def _costo_respaldo_compras(c, pid, empresa_id=None):
    """Calcula el costo promedio desde compras grabadas si el producto tiene costo_promedio en 0."""
    try:
        if empresa_id:
            c.execute("""
                SELECT COALESCE(SUM(fi.costo_total), 0), COALESCE(SUM(fi.cantidad), 0)
                FROM factura_items fi JOIN facturas f ON f.id = fi.factura_id
                WHERE fi.producto_id = %s AND fi.empresa_id = %s AND f.tipo = 'COMPRA'
            """, (str(pid), str(empresa_id)))
        else:
            c.execute("""
                SELECT COALESCE(SUM(fi.costo_total), 0), COALESCE(SUM(fi.cantidad), 0)
                FROM factura_items fi JOIN facturas f ON f.id = fi.factura_id
                WHERE fi.producto_id = %s AND f.tipo = 'COMPRA'
            """, (str(pid),))
        row = c.fetchone()
        if row and float(row[1] or 0) > 0:
            return round(float(row[0] or 0) / float(row[1]), 4)
    except Exception:
        pass
    return 0.0

def aplicar_salida_kardex(c, pid, cant, mov=None, tipo="SALIDA", empresa_id=None):
    """Descarga existencias al costo promedio vigente (o respaldo de compras). Devuelve el costo total de la salida."""
    c.execute("SELECT existencia, costo_promedio FROM productos WHERE CAST(id AS TEXT) = %s", (str(pid),))
    r = c.fetchone()
    if not r:
        raise ValueError("Un producto de la venta ya no existe en el catálogo del Kárdex.")
    ex, co = float(r[0] or 0), float(r[1] or 0)
    if co <= 0:
        co = _costo_respaldo_compras(c, pid, empresa_id or (mov.get("empresa_id") if mov else None))
        if co > 0:
            c.execute("UPDATE productos SET costo_promedio = %s WHERE CAST(id AS TEXT) = %s", (co, str(pid)))
    cant = float(cant or 0)
    costo = round(cant * co, 2)
    nuevo = ex - cant
    c.execute("UPDATE productos SET existencia = %s WHERE CAST(id AS TEXT) = %s", (nuevo, str(pid)))
    registrar_mov_kardex(c, mov, pid, tipo, cant, costo, nuevo, co)
    return costo

def obtener_diagnostico_conciliacion(empresa_id):
    """Devuelve: (compras_sin_kardex, ventas_sin_kardex, ventas_con_costo_cero), excluyendo facturas de Servicios."""
    emp = str(empresa_id)
    engine = get_engine()
    if not st.session_state.get("schema_items"):
        vacio = pd.DataFrame()
        return vacio, vacio, vacio
    df_c_sin = pd.read_sql_query("""
        SELECT f.id, f.fecha AS "Fecha", f.numero_factura AS "No. Factura", f.tercero_nombre AS "Proveedor",
               f.subtotal AS "Base sin IVA (Q)", f.total AS "Total (Q)", f.cuenta_nomenclatura AS "Cuenta"
        FROM facturas f
        WHERE f.empresa_id = %s AND f.tipo = 'COMPRA'
          AND COALESCE(f.descripcion, '') NOT ILIKE '%%Servicio%%'
          AND COALESCE(f.cuenta_nomenclatura, '') NOT LIKE '6.%%'
          AND NOT EXISTS (SELECT 1 FROM factura_items fi WHERE fi.factura_id = f.id AND fi.empresa_id = %s)
        ORDER BY f.fecha ASC
    """, engine, params=(emp, emp))
    df_v_sin = pd.read_sql_query("""
        SELECT f.id, f.fecha AS "Fecha", f.numero_factura AS "No. DTE", f.tercero_nombre AS "Cliente",
               f.subtotal AS "Base sin IVA (Q)", f.total AS "Total (Q)", f.descripcion AS "Descripción",
               f.cuenta_nomenclatura AS "Cuenta"
        FROM facturas f
        WHERE f.empresa_id = %s AND f.tipo = 'VENTA'
          AND COALESCE(f.descripcion, '') NOT ILIKE '%%Servicio%%'
          AND COALESCE(f.descripcion, '') NOT ILIKE '%%Transporte%%'
          AND COALESCE(f.cuenta_nomenclatura, '') NOT LIKE '4.1.01.02%%'
          AND COALESCE(f.cuenta_nomenclatura, '') NOT LIKE '4.1.01.03%%'
          AND NOT EXISTS (SELECT 1 FROM factura_items fi WHERE fi.factura_id = f.id AND fi.empresa_id = %s)
        ORDER BY f.fecha ASC
    """, engine, params=(emp, emp))
    df_v_cero = pd.read_sql_query("""
        SELECT f.id, f.fecha AS "Fecha", f.numero_factura AS "No. DTE", f.tercero_nombre AS "Cliente",
               f.subtotal AS "Base sin IVA (Q)", COALESCE(SUM(fi.costo_total), 0) AS "Costo Actual (Q)"
        FROM facturas f
        JOIN factura_items fi ON fi.factura_id = f.id AND fi.empresa_id = f.empresa_id
        WHERE f.empresa_id = %s AND f.tipo = 'VENTA'
        GROUP BY f.id, f.fecha, f.numero_factura, f.tercero_nombre, f.subtotal
        HAVING COALESCE(SUM(fi.costo_total), 0) <= 0
        ORDER BY f.fecha ASC
    """, engine, params=(emp,))
    return df_c_sin, df_v_sin, df_v_cero
def ejecutar_conciliacion_kardex(empresa_id, now_str):
    """Recalcula todo el Kárdex cronológicamente desde compras y ventas grabadas y asienta el Costo de Ventas real."""
    emp = str(empresa_id)
    conn = None
    res = {"productos_recalculados": 0, "ventas_costeadas": 0, "costo_ventas_total": 0.0}
    try:
        conn = get_db_connection()
        c = conn.cursor()

        # 1. Leer todos los movimientos de factura_items ordenados cronológicamente
        c.execute("""
            SELECT fi.id, fi.factura_id, fi.producto_id, fi.cantidad, fi.costo_total,
                   f.tipo, f.fecha, f.numero_factura, f.tercero_nombre, f.subtotal
            FROM factura_items fi
            JOIN facturas f ON f.id = fi.factura_id AND f.empresa_id = fi.empresa_id
            WHERE fi.empresa_id = %s
            ORDER BY f.fecha ASC, f.created_at ASC, fi.created_at ASC
        """, (emp,))
        movs = c.fetchall()

        # 2. Reiniciar estado de productos involucrados y reconstruir existencias + costo promedio
        pids = sorted({str(m[2]) for m in movs if m[2]})
        estado_prod = {}
        for pid in pids:
            c.execute("SELECT existencia, costo_promedio FROM productos WHERE CAST(id AS TEXT) = %s", (pid,))
            r_p = c.fetchone()
            if r_p:
                estado_prod[pid] = {"ex": 0.0, "cp": 0.0}

        costos_por_venta = {}
        for item_id, fac_id, pid_raw, cant_raw, cst_raw, tipo_f, fecha_f, num_f, ter_f, sub_f in movs:
            pid = str(pid_raw)
            if pid not in estado_prod:
                continue
            cant = float(cant_raw or 0.0)
            cst = float(cst_raw or 0.0)
            if tipo_f == "COMPRA":
                ex_ant = estado_prod[pid]["ex"]
                cp_ant = estado_prod[pid]["cp"]
                ex_n = ex_ant + cant
                cp_n = round(((ex_ant * cp_ant) + cst) / ex_n, 2) if ex_n > 0 else (round(cst / cant, 2) if cant > 0 else cp_ant)
                estado_prod[pid]["ex"] = ex_n
                estado_prod[pid]["cp"] = cp_n
            elif tipo_f == "VENTA":
                cp_vig = estado_prod[pid]["cp"]
                costo_salida = round(cant * cp_vig, 2)
                estado_prod[pid]["ex"] = estado_prod[pid]["ex"] - cant
                c.execute("UPDATE factura_items SET costo_total = %s WHERE id = %s", (costo_salida, item_id))
                info_v = costos_por_venta.setdefault(fac_id, {"fecha": fecha_f, "num": num_f, "cli": ter_f, "costo": 0.0})
                info_v["costo"] = round(info_v["costo"] + costo_salida, 2)

        for pid, st_p in estado_prod.items():
            c.execute("UPDATE productos SET existencia = %s, costo_promedio = %s WHERE CAST(id AS TEXT) = %s",
                      (st_p["ex"], st_p["cp"], pid))
            res["productos_recalculados"] += 1

        # 3. Reemplazar asientos de Costo de Ventas en Libro Diario con el costo real calculado
        for fac_id, info_v in costos_por_venta.items():
            num_s = str(info_v["num"]).strip()
            cli_s = str(info_v["cli"]).strip()
            glosa_cv = glosa_costo_venta(num_s, cli_s)
            c.execute("DELETE FROM libro_diario WHERE empresa_id = %s AND referencia_id = %s AND concepto = %s",
                      (emp, num_s, glosa_cv))
            if info_v["costo"] > 0:
                registrar_costo_venta(c, emp, info_v["fecha"], num_s, cli_s, info_v["costo"], now_str)
                res["ventas_costeadas"] += 1
                res["costo_ventas_total"] = round(res["costo_ventas_total"] + info_v["costo"], 2)

        conn.commit()
        conn.close()
        st.cache_data.clear()
        return res
    except Exception:
        try:
            if conn:
                conn.rollback()
                conn.close()
        except Exception:
            pass
        raise

def ui_conciliacion_inventario(empresa_id, pfx="conc"):
    """Panel completo para diagnosticar facturas faltantes, agregarlas al inventario y recalcular costo de ventas."""
    st.subheader("🔄 Conciliación de Inventario y Costo de Ventas")
    st.caption("Detecta facturas de compra o venta grabadas sin artículos en el Kárdex, permite vincularlas en lote y recalcula el Costo de Ventas (Ventas − Costo de Compra).")

    if st.session_state.get(f"{pfx}_flash"):
        st.success(st.session_state.pop(f"{pfx}_flash"))

    df_c_sin, df_v_sin, df_v_cero = obtener_diagnostico_conciliacion(empresa_id)
    productos_cat = leer_productos(empresa_id)

    m1, m2, m3 = st.columns(3)
    m1.metric("Compras sin vincular al Kárdex", len(df_c_sin))
    m2.metric("Ventas sin vincular al Kárdex", len(df_v_sin))
    m3.metric("Ventas con Costo en Q 0.00", len(df_v_cero))

    if st.button("⚡ Conciliar Todo el Kárdex y Recalcular Costo de Ventas", type="primary", key=f"{pfx}_btn_recalc"):
        try:
            r_c = ejecutar_conciliacion_kardex(empresa_id, datetime.now().isoformat())
            st.session_state[f"{pfx}_flash"] = (
                f"✅ Conciliación completada: {r_c['productos_recalculados']} producto(s) recalculado(s), "
                f"{r_c['ventas_costeadas']} venta(s) con costo asentado · Costo de Ventas total: Q {r_c['costo_ventas_total']:,.2f}."
            )
            st.rerun()
        except Exception as err:
            st.error(f"❌ Error durante la conciliación: {err}")

    st.markdown("---")
    tab_c_falt, tab_v_falt, tab_v_0 = st.tabs([
        f"🛒 Facturas de Compra Faltantes ({len(df_c_sin)})",
        f"📈 Facturas de Venta Faltantes ({len(df_v_sin)})",
        f"⚠️ Ventas sin Costo Calculado ({len(df_v_cero)})"
    ])

    with tab_c_falt:
        if df_c_sin.empty:
            st.success("Todas las facturas de compra tienen artículos vinculados en el Kárdex.")
        else:
            st.warning("Estas facturas de compra aún no están vinculadas al Kárdex (por eso el costo promedio de tus productos puede estar en Q 0.00):")
            st.dataframe(df_c_sin.drop(columns=["id"]), use_container_width=True)
            if productos_cat.empty:
                st.info("Primero crea al menos un producto en el catálogo del Kárdex.")
            else:
                dict_prods = {f"[{r['codigo']}] {r['descripcion']}": r['id'] for _, r in productos_cat.iterrows()}
                st.markdown("**Asignación rápida de compras al inventario:**")
                sel_c_ids = st.multiselect(
                    "Selecciona las facturas de compra que corresponden a mercadería:",
                    df_c_sin["id"].tolist(),
                    format_func=lambda x: f"{df_c_sin[df_c_sin['id']==x]['Fecha'].values[0]} · Fac {df_c_sin[df_c_sin['id']==x]['No. Factura'].values[0]} · {df_c_sin[df_c_sin['id']==x]['Proveedor'].values[0]} · Base Q{float(df_c_sin[df_c_sin['id']==x]['Base sin IVA (Q)'].values[0]):,.2f}",
                    key=f"{pfx}_ms_comp"
                )
                c_p1, c_p2 = st.columns([2, 1])
                prod_c_lbl = c_p1.selectbox("Producto del Kárdex a alimentar:", list(dict_prods.keys()), key=f"{pfx}_prod_c")
                cant_c_lote = c_p2.number_input("Cantidad por factura (o total si es 1):", min_value=0.01, value=1.0, step=1.0, key=f"{pfx}_cant_c")
                if st.button("📥 Agregar compras seleccionadas al inventario y recalcular", key=f"{pfx}_add_comp") and sel_c_ids:
                    conn = None
                    try:
                        conn = get_db_connection()
                        c = conn.cursor()
                        now_k = datetime.now().isoformat()
                        pid_c = dict_prods[prod_c_lbl]
                        lbl_c = prod_c_lbl
                        for fid in sel_c_ids:
                            r_f = df_c_sin[df_c_sin["id"] == fid].iloc[0]
                            base_c = float(r_f["Base sin IVA (Q)"] or 0.0)
                            lin_tmp = {"pid": pid_c, "label": lbl_c, "cant": float(cant_c_lote)}
                            insertar_item_factura(c, fid, empresa_id, lin_tmp, base_c, now_k)
                        conn.commit()
                        conn.close()
                        ejecutar_conciliacion_kardex(empresa_id, now_k)
                        st.session_state[f"{pfx}_flash"] = f"✅ {len(sel_c_ids)} compra(s) agregada(s) al inventario y costo promedio recalculado."
                        st.rerun()
                    except Exception as err:
                        if conn:
                            try:
                                conn.rollback(); conn.close()
                            except Exception:
                                pass
                        st.error(f"❌ Error al vincular compras: {err}")

    with tab_v_falt:
        if df_v_sin.empty:
            st.success("Todas las facturas de venta tienen artículos vinculados en el Kárdex.")
        else:
            st.warning("Estas facturas de venta no tienen artículos vinculados (no rebajan inventario ni generan Costo de Ventas):")
            st.dataframe(df_v_sin.drop(columns=["id"]), use_container_width=True)
            if productos_cat.empty:
                st.info("Primero crea al menos un producto en el catálogo del Kárdex.")
            else:
                dict_prods_v = {f"[{r['codigo']}] {r['descripcion']} (Costo Q{num_seguro(r['costo_promedio']):,.2f})": r['id'] for _, r in productos_cat.iterrows()}
                st.markdown("**Asignación rápida de ventas al inventario:**")
                sel_v_ids = st.multiselect(
                    "Selecciona las facturas de venta que corresponden a mercadería:",
                    df_v_sin["id"].tolist(),
                    format_func=lambda x: f"{df_v_sin[df_v_sin['id']==x]['Fecha'].values[0]} · DTE {df_v_sin[df_v_sin['id']==x]['No. DTE'].values[0]} · {df_v_sin[df_v_sin['id']==x]['Cliente'].values[0]} · Base Q{float(df_v_sin[df_v_sin['id']==x]['Base sin IVA (Q)'].values[0]):,.2f}",
                    key=f"{pfx}_ms_vent"
                )
                v_p1, v_p2 = st.columns([2, 1])
                prod_v_lbl = v_p1.selectbox("Producto vendido del Kárdex:", list(dict_prods_v.keys()), key=f"{pfx}_prod_v")
                cant_v_lote = v_p2.number_input("Cantidad vendida por factura:", min_value=0.01, value=1.0, step=1.0, key=f"{pfx}_cant_v")
                if st.button("📤 Descargar ventas seleccionadas del inventario y asentar Costo de Ventas", key=f"{pfx}_add_vent") and sel_v_ids:
                    conn = None
                    try:
                        conn = get_db_connection()
                        c = conn.cursor()
                        now_k = datetime.now().isoformat()
                        pid_v = dict_prods_v[prod_v_lbl]
                        lbl_v = prod_v_lbl.split(" (Costo Q")[0]
                        for fid in sel_v_ids:
                            r_f = df_v_sin[df_v_sin["id"] == fid].iloc[0]
                            base_v = float(r_f["Base sin IVA (Q)"] or 0.0)
                            lin_tmp = {"pid": pid_v, "label": lbl_v, "cant": float(cant_v_lote)}
                            insertar_item_factura(c, fid, empresa_id, lin_tmp, 0.0, now_k, precio_total=base_v)
                        conn.commit()
                        conn.close()
                        ejecutar_conciliacion_kardex(empresa_id, now_k)
                        st.session_state[f"{pfx}_flash"] = f"✅ {len(sel_v_ids)} venta(s) conciliada(s) con el inventario y Costo de Ventas actualizado."
                        st.rerun()
                    except Exception as err:
                        if conn:
                            try:
                                conn.rollback(); conn.close()
                            except Exception:
                                pass
                        st.error(f"❌ Error al vincular ventas: {err}")

    with tab_v_0:
        if df_v_cero.empty:
            st.success("Todas las ventas vinculadas al Kárdex tienen su Costo de Ventas calculado.")
        else:
            st.info("Estas ventas ya tienen producto asignado, pero se registraron cuando el costo promedio era Q 0.00. Vincula sus facturas de compra en la primera pestaña y presiona **⚡ Conciliar Todo el Kárdex**.")
            st.dataframe(df_v_cero.drop(columns=["id"]), use_container_width=True)

def insertar_item_factura(c, factura_id, empresa_id, lin, costo, now_str, precio_total=None):
    """Guarda la línea de producto de una factura (compra o venta) en factura_items."""
    if not st.session_state.get("schema_items"):
        return
    cols = ["id", "factura_id", "empresa_id", "producto_id", "descripcion", "cantidad", "costo_total", "created_at"]
    vals = [f"fi-{uuid.uuid4().hex[:12]}", str(factura_id), str(empresa_id), str(lin["pid"]), lin["label"],
            float(lin["cant"]), float(costo), now_str]
    if precio_total is not None and "precio_total" in st.session_state.get("items_cols", set()):
        cols.append("precio_total")
        vals.append(float(precio_total))
    c.execute(f"INSERT INTO factura_items ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})", tuple(vals))

# ---------- Contabilidad de ventas ----------
def glosa_venta(num, cli):
    return f"Factura Venta {str(num).strip()} a {str(cli).strip()}"

def glosa_costo_venta(num, cli):
    return f"Costo de Venta Factura {str(num).strip()} a {str(cli).strip()}"

def _nombre_cuenta(c, empresa_id, codigo, defecto):
    try:
        c.execute("SELECT nombre FROM nomenclatura WHERE empresa_id = %s AND codigo = %s", (str(empresa_id), codigo))
        r = c.fetchone()
        return r[0] if r and r[0] else defecto
    except Exception:
        return defecto

def registrar_partida_venta(c, empresa_id, fecha, cuenta_debe, cuenta_haber, sub, iva, m_isr, m_iva, liq, num, cli, now_str,
                            const_num="", const_fecha="", partida_no=None):
    """Asienta la venta: Debe cobro + retenciones soportadas (con su constancia) / Haber ingreso + IVA débito."""
    debe_total = round(float(liq) + float(m_isr) + float(m_iva), 2)
    haber_total = round(float(sub) + float(iva), 2)
    if abs(debe_total - haber_total) > 0.01:
        raise ValueError(f"La partida de venta no cuadra: Debe Q{debe_total:,.2f} vs Haber Q{haber_total:,.2f}")
    if partida_no is None:
        c.execute("SELECT COALESCE(MAX(partida_no), 0) + 1 FROM libro_diario WHERE empresa_id = %s", (str(empresa_id),))
        p_no = int(c.fetchone()[0])
    else:
        p_no = int(partida_no)
    ref = str(num).strip()
    glosa = glosa_venta(num, cli)
    cod_d, nom_d = cuenta_debe.split(" - ", 1) if " - " in cuenta_debe else (cuenta_debe, cuenta_debe)
    cod_h, nom_h = cuenta_haber.split(" - ", 1) if " - " in cuenta_haber else (cuenta_haber, cuenta_haber)
    q = """INSERT INTO libro_diario (empresa_id, partida_no, fecha, codigo_cuenta, nombre_cuenta, debe, haber, concepto, referencia_id, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"""
    f = str(fecha)
    emp = str(empresa_id)
    c.execute(q, (emp, p_no, f, str(cod_d), str(nom_d), float(liq), 0.0, glosa, ref, now_str))
    if m_isr > 0:
        suf = f" · Constancia ISR No. {const_num} ({const_fecha})" if const_num else ""
        c.execute(q, (emp, p_no, f, "1.1.03.02", "ISR Retenido por Acreditar", float(m_isr), 0.0, glosa + suf, ref, now_str))
    if m_iva > 0:
        suf = f" · Constancia IVA No. {const_num} ({const_fecha})" if const_num else ""
        c.execute(q, (emp, p_no, f, "1.1.03.03", "Constancias Retención IVA", float(m_iva), 0.0, glosa + suf, ref, now_str))
    c.execute(q, (emp, p_no, f, str(cod_h), str(nom_h), 0.0, float(sub), glosa, ref, now_str))
    if iva > 0:
        c.execute(q, (emp, p_no, f, "2.1.02.01", "IVA por Pagar (Débito Fiscal)", 0.0, float(iva), glosa, ref, now_str))
    return p_no

def borrar_partida_venta(c, empresa_id, num, cli):
    """Borra SOLO el asiento de esta venta (por referencia y glosa exactas). Devuelve (partida_no, filas_borradas)."""
    glosa = glosa_venta(num, cli)
    ref = str(num).strip()
    c.execute("SELECT MIN(partida_no) FROM libro_diario WHERE empresa_id = %s AND referencia_id = %s AND (concepto = %s OR concepto LIKE %s)",
              (str(empresa_id), ref, glosa, glosa + " · Constancia %"))
    p_old = c.fetchone()[0]
    c.execute("DELETE FROM libro_diario WHERE empresa_id = %s AND referencia_id = %s AND (concepto = %s OR concepto LIKE %s)",
              (str(empresa_id), ref, glosa, glosa + " · Constancia %"))
    return p_old, c.rowcount

def registrar_costo_venta(c, empresa_id, fecha, num, cli, costo_total, now_str):
    """Asiento del costo de ventas: Debe 5.1.01.01 Costo de Ventas / Haber 1.1.04.01 Inventario."""
    costo_total = round(float(costo_total or 0), 2)
    if costo_total <= 0:
        return None
    c.execute("SELECT COALESCE(MAX(partida_no), 0) + 1 FROM libro_diario WHERE empresa_id = %s", (str(empresa_id),))
    p_no = int(c.fetchone()[0])
    glosa = glosa_costo_venta(num, cli)
    ref = str(num).strip()
    nom_c = _nombre_cuenta(c, empresa_id, "5.1.01.01", "Costo de Ventas")
    nom_i = _nombre_cuenta(c, empresa_id, "1.1.04.01", "Inventario de Mercaderías")
    q = """INSERT INTO libro_diario (empresa_id, partida_no, fecha, codigo_cuenta, nombre_cuenta, debe, haber, concepto, referencia_id, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"""
    c.execute(q, (str(empresa_id), p_no, str(fecha), "5.1.01.01", nom_c, costo_total, 0.0, glosa, ref, now_str))
    c.execute(q, (str(empresa_id), p_no, str(fecha), "1.1.04.01", nom_i, 0.0, costo_total, glosa, ref, now_str))
    return p_no

def leer_factura(factura_id, empresa_id):
    try:
        df = pd.read_sql_query("SELECT * FROM facturas WHERE id = %s AND empresa_id = %s", get_engine(), params=(factura_id, str(empresa_id)))
        return df.iloc[0] if not df.empty else None
    except Exception:
        return None

def leer_items_factura(factura_id, empresa_id):
    cols = ["id", "producto_id", "descripcion", "cantidad", "costo_total"]
    try:
        df = pd.read_sql_query(
            "SELECT id, producto_id, descripcion, cantidad, costo_total FROM factura_items WHERE factura_id = %s AND empresa_id = %s ORDER BY created_at",
            get_engine(), params=(factura_id, str(empresa_id)))
        for k in ("cantidad", "costo_total"):
            df[k] = pd.to_numeric(df[k], errors="coerce").fillna(0.0)
        return df
    except Exception:
        return pd.DataFrame(columns=cols)

def ui_lineas_kardex(pfx, key_lineas, key_nonce, key_sel, productos_bd, empresa_id, modo="compra"):
    """Interfaz reutilizable: buscar producto, crearlo si no existe y agregar líneas (producto, cantidad, total)."""
    if key_lineas not in st.session_state:
        st.session_state[key_lineas] = []
    if key_nonce not in st.session_state:
        st.session_state[key_nonce] = 0
    ln = st.session_state[key_nonce]
    lineas = st.session_state[key_lineas]

    if modo == "venta":
        st.markdown("#### 📦 Artículos vendidos (se descargan del Kárdex)")
        st.caption("Agrega una línea por cada artículo vendido. El costo de ventas se toma del costo promedio del Kárdex.")
    else:
        st.markdown("#### 📦 Productos que ingresan al Kárdex")
        st.caption("Agrega una línea por cada producto de la factura. Puedes agregar todas las que necesites.")

    buscar_prod = st.text_input("🔎 Buscar producto (nombre o código)", key=f"{pfx}_busq_{ln}", placeholder="Escribe parte del nombre...")
    q_busq = buscar_prod.strip()
    if q_busq and not productos_bd.empty:
        patron_b = re.escape(q_busq)
        df_filtrado = productos_bd[productos_bd["descripcion"].astype(str).str.contains(patron_b, case=False, na=False)
                                   | productos_bd["codigo"].astype(str).str.contains(patron_b, case=False, na=False)]
    else:
        df_filtrado = productos_bd

    dict_prods = {f"[{r['codigo']}] {r['descripcion']} (Stock: {r['existencia']})": r['id'] for _, r in df_filtrado.iterrows()}
    etiquetas_prod = list(dict_prods.keys())
    SENT_PROD = "-- Seleccionar Producto --"
    opciones_k = [SENT_PROD] + etiquetas_prod

    idx_prod = 0
    prod_pre = st.session_state.get(key_sel)
    if prod_pre is not None:
        for i_k, lbl_k in enumerate(etiquetas_prod, start=1):
            if str(dict_prods[lbl_k]) == str(prod_pre):
                idx_prod = i_k
                break
    elif q_busq and len(etiquetas_prod) == 1:
        idx_prod = 1

    if q_busq and not etiquetas_prod:
        st.warning(f"No hay productos que coincidan con «{q_busq}». Créalo aquí abajo en «Crear producto nuevo».")

    qsig = hashlib.md5(q_busq.encode()).hexdigest()[:6]
    sel_p = st.selectbox("Producto:", opciones_k, index=idx_prod, key=f"{pfx}_prod_k_{ln}_{qsig}_{len(etiquetas_prod)}")

    with st.expander("➕ ¿El producto no existe? Créalo aquí mismo (se agrega al Kárdex)"):
        np1, np2, np3 = st.columns([1, 3, 1.5])
        np_cod = np1.text_input("Código", value=siguiente_codigo_producto(productos_bd), key=f"{pfx}_np_cod_{ln}")
        np_desc = np2.text_input("Descripción *", value=q_busq, key=f"{pfx}_np_desc_{ln}_{qsig}")
        np_prec = np3.number_input("Precio venta Q (opcional)", min_value=0.0, step=10.0, format="%.2f", key=f"{pfx}_np_prec_{ln}")
        if st.button("💾 Crear producto y seleccionarlo", key=f"{pfx}_np_btn_{ln}"):
            if not np_desc.strip() or not np_cod.strip():
                st.error("Código y descripción son obligatorios.")
            else:
                nuevo_id, err_np = crear_producto_db(empresa_id, np_cod.strip(), np_desc.strip(), np_prec)
                if err_np:
                    st.error(f"❌ {err_np}")
                else:
                    st.session_state[key_sel] = nuevo_id
                    st.session_state[key_nonce] += 1
                    st.session_state[f"{pfx}_flash_prod"] = f"✅ Producto «{np_desc.strip()}» creado. Ya está seleccionado: indica cantidad y total de la línea."
                    st.rerun()

    if st.session_state.get(f"{pfx}_flash_prod"):
        st.success(st.session_state.pop(f"{pfx}_flash_prod"))

    l1, l2, l3 = st.columns([1.2, 1.6, 1])
    cant_linea = l1.number_input("Cantidad *", min_value=0.0, step=1.0, value=1.0, format="%.2f", key=f"{pfx}_lcant_{ln}")
    if modo == "venta":
        total_linea = l2.number_input("Precio de la línea Q (opcional, informativo)", min_value=0.0, step=10.0, format="%.2f", key=f"{pfx}_ltot_{ln}",
                                      help="Solo se guarda como referencia; el costo de venta sale del costo promedio.")
    else:
        total_linea = l2.number_input("Total de la línea Q (como aparece en la factura)", min_value=0.0, step=10.0, format="%.2f", key=f"{pfx}_ltot_{ln}",
                                      help="Déjalo en 0 si hay un solo producto: se asigna toda la base disponible.")
    l3.markdown("&nbsp;", unsafe_allow_html=True)
    if l3.button("➕ Agregar línea", key=f"{pfx}_ladd_{ln}"):
        if sel_p == SENT_PROD:
            st.error("Selecciona un producto (o créalo) antes de agregar la línea.")
        elif cant_linea <= 0:
            st.error("La cantidad debe ser mayor a 0.")
        else:
            st.session_state[key_lineas].append({
                "pid": dict_prods[sel_p], "label": sel_p.split(" (Stock:")[0],
                "cant": float(cant_linea), "total": float(total_linea)
            })
            st.session_state.pop(key_sel, None)
            st.session_state[key_nonce] += 1
            st.rerun()

    if lineas:
        st.markdown("**Líneas agregadas:**")
        for i_l, lin in enumerate(lineas):
            cl = st.columns([4, 1.3, 1.6, 0.8])
            cl[0].write(f"{i_l + 1}. {lin['label']}")
            cl[1].write(f"Cant: {lin['cant']:,.2f}")
            cl[2].write(f"Q {lin['total']:,.2f}" if lin['total'] > 0 else ("Sin precio indicado" if modo == "venta" else "Total: base disponible"))
            if cl[3].button("❌", key=f"{pfx}_ldel_{i_l}_{ln}"):
                st.session_state[key_lineas].pop(i_l)
                st.rerun()
    else:
        st.info("Aún no hay líneas agregadas.")
    return st.session_state[key_lineas]

def txt_seguro(v):
    if v is None:
        return ""
    if isinstance(v, float) and v != v:
        return ""
    s = str(v)
    return "" if s.lower() in ("nan", "none", "nat") else s

def panel_detalle_factura(factura_id, pfx, empresa_id):
    """Detalle de una factura. Si tocó inventario y no tiene líneas en el Kárdex, permite vincular sus artículos manualmente."""
    row = leer_factura(factura_id, empresa_id)
    if row is None:
        st.info("No se encontró la factura seleccionada.")
        return
    tipo = str(row.get("tipo") or "")
    es_compra = (tipo == "COMPRA")
    num_f, ter_f = str(row.get("numero_factura") or "").strip(), str(row.get("tercero_nombre") or "").strip()
    fecha_f = str(row.get("fecha") or "")[:10]
    sub_f = num_seguro(row.get("subtotal"))
    st.markdown(f"##### 🧾 {'Compra' if es_compra else 'Venta'} · Documento {num_f} · {ter_f}")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Fecha", fecha_f)
    m2.metric("Subtotal", f"Q {sub_f:,.2f}")
    m3.metric("IVA", f"Q {num_seguro(row.get('iva')):,.2f}")
    m4.metric("Total", f"Q {num_seguro(row.get('total')):,.2f}")

    if not st.session_state.get("schema_items") or not st.session_state.get("schema_kardex"):
        st.error("Faltan las tablas de líneas o de bitácora del Kárdex. Recarga la página para que se creen.")
        return
    if st.session_state.get(f"{pfx}_flash"):
        st.success(st.session_state.pop(f"{pfx}_flash"))

    items = leer_items_factura(factura_id, empresa_id)
    if not items.empty:
        st.markdown("**Líneas de artículos de esta factura:**")
        st.dataframe(items[["descripcion", "cantidad", "costo_total"]].rename(
            columns={"descripcion": "Artículo", "cantidad": "Cantidad", "costo_total": "Costo (Q)"}), use_container_width=True)
        st.info("Esta factura ya tiene sus líneas en el Kárdex. Si es una compra y necesitas corregirlas, usa Compras → Historial → «Ajustar Kárdex de una compra».")
        return

    st.warning("Esta factura no tiene líneas de artículos registradas en el Kárdex. Agrégalas aquí para vincularlas.")
    productos = leer_productos()
    lineas = ui_lineas_kardex(pfx, f"{pfx}_lineas", f"{pfx}_nonce", f"{pfx}_psel", productos, empresa_id, modo=("compra" if es_compra else "venta"))
    if not lineas:
        return

    costos, contabilizar, ok_vinc = [], False, True
    if es_compra:
        if len(lineas) > 1 and any(l["total"] <= 0 for l in lineas):
            st.error("Con más de una línea, cada una debe tener su total (> 0) para repartir el costo.")
            ok_vinc = False
        else:
            costos = repartir_costos([l["total"] for l in lineas], sub_f)
    else:
        mapa = {str(r['id']): num_seguro(r['costo_promedio']) for _, r in productos.iterrows()}
        costos = [round(l["cant"] * mapa.get(str(l["pid"]), 0.0), 2) for l in lineas]
        try:
            conn_x = get_db_connection()
            cx = conn_x.cursor()
            cx.execute("SELECT COUNT(*) FROM libro_diario WHERE empresa_id = %s AND referencia_id = %s AND concepto = %s",
                       (str(empresa_id), num_f, glosa_costo_venta(num_f, ter_f)))
            ya_costo = cx.fetchone()[0]
            conn_x.close()
        except Exception:
            ya_costo = 0
        if ya_costo:
            st.caption("Esta venta ya tiene registrado su costo de ventas en el Libro Diario.")
        contabilizar = st.checkbox("Contabilizar costo de ventas (Debe 5.1.01.01 / Haber 1.1.04.01)", value=(ya_costo == 0), key=f"{pfx}_cogs_{factura_id}")
    if ok_vinc:
        st.dataframe(pd.DataFrame([{"Artículo": l["label"], "Cantidad": l["cant"], "Costo Kárdex (Q)": cst} for l, cst in zip(lineas, costos)]),
                     use_container_width=True)

    if st.button("✅ Vincular líneas al Kárdex", type="primary", key=f"{pfx}_apply_{factura_id}"):
        if not ok_vinc:
            st.error("Corrige las líneas antes de vincular.")
            return
        conn = None
        try:
            conn = get_db_connection()
            c = conn.cursor()
            now_k = datetime.now().isoformat()
            mov_k = mk_mov(empresa_id, fecha_f, factura_id, num_f, f"Vinculación manual de líneas - {'compra' if es_compra else 'venta'} {num_f}")
            costo_total = 0.0
            for lin, costo in zip(lineas, costos):
                if es_compra:
                    aplicar_linea_kardex(c, lin["pid"], lin["cant"], costo, mov=mov_k, tipo="ENTRADA")
                    insertar_item_factura(c, factura_id, empresa_id, lin, costo, now_k)
                else:
                    costo_real = aplicar_salida_kardex(c, lin["pid"], lin["cant"], mov_k, tipo="SALIDA")
                    costo_total += costo_real
                    insertar_item_factura(c, factura_id, empresa_id, lin, costo_real, now_k, precio_total=lin["total"])
            if (not es_compra) and contabilizar and costo_total > 0:
                registrar_costo_venta(c, empresa_id, fecha_f, num_f, ter_f, costo_total, now_k)
            conn.commit()
            conn.close()
            st.cache_data.clear()
            st.session_state[f"{pfx}_lineas"] = []
            st.session_state[f"{pfx}_nonce"] = st.session_state.get(f"{pfx}_nonce", 0) + 1
            st.session_state.pop(f"{pfx}_psel", None)
            st.session_state[f"{pfx}_flash"] = f"✅ {len(lineas)} línea(s) vinculada(s) a la factura {num_f} y registradas en el Kárdex."
            st.rerun()
        except Exception as err:
            try:
                if conn:
                    conn.rollback()
                    conn.close()
            except Exception:
                pass
            st.error(f"❌ No se pudo vincular (no se modificó nada): {err}")

# ==========================================
# LIBROS CONTABLES EN PDF: folios por mes, unificación (Pequeño Contribuyente) y VAN / VIENEN
# ==========================================
MESES_NOMBRE = {"01": "Enero", "02": "Febrero", "03": "Marzo", "04": "Abril", "05": "Mayo", "06": "Junio", "07": "Julio",
                "08": "Agosto", "09": "Septiembre", "10": "Octubre", "11": "Noviembre", "12": "Diciembre"}

def _lineas_ajustadas(texto, ancho, fuente, tam, max_lineas):
    """Parte el texto en líneas que caben en 'ancho' (nunca más de max_lineas) para que cada fila tenga alto fijo."""
    texto = str(texto if texto is not None else "").strip()
    if not texto:
        return [""]
    lineas, actual = [], ""

    def cortar(palabra):
        partes, cur = [], ""
        for ch in palabra:
            if stringWidth(cur + ch, fuente, tam) <= ancho:
                cur += ch
            else:
                partes.append(cur)
                cur = ch
        partes.append(cur)
        return partes

    for pal in texto.split():
        trozos = [pal] if stringWidth(pal, fuente, tam) <= ancho else cortar(pal)
        for t in trozos:
            prueba = (actual + " " + t).strip()
            if stringWidth(prueba, fuente, tam) <= ancho:
                actual = prueba
            else:
                if actual:
                    lineas.append(actual)
                actual = t
    if actual:
        lineas.append(actual)
    if len(lineas) > max_lineas:
        lineas = lineas[:max_lineas]
        ult = lineas[-1]
        while ult and stringWidth(ult + "...", fuente, tam) > ancho:
            ult = ult[:-1]
        lineas[-1] = ult + "..."
    return lineas

def _anchos_columnas(columnas, total):
    fijos = {"Fecha": 50, "Serie": 54, "No. Factura": 92, "No. DTE": 92, "NIT Proveedor": 62, "NIT Cliente": 62}
    anchos = {}
    for col in columnas:
        if col in fijos:
            anchos[col] = fijos[col]
        elif "(Q)" in col:
            anchos[col] = 64
    flexibles = [col for col in columnas if col not in anchos]
    resto = total - sum(anchos.values())
    for col in flexibles:
        anchos[col] = max(resto / max(len(flexibles), 1), 60)
    suma = sum(anchos.values())
    if suma > total:
        anchos = {k: v * total / suma for k, v in anchos.items()}
    return [anchos[col] for col in columnas]

def exportar_libros_pdf(libros, empresa_nom, empresa_nit, resolucion_sat, folio_inicio=1, anio=None, mes=None):
    FUENTE, FUENTE_B, TAM, LEAD = "Helvetica", "Helvetica-Bold", 6.5, 7.6
    ROW_H, HDR_H, ANCHO = 19.0, 22.0, 718.0
    PAG_W, PAG_H = landscape(letter)
    M_IZQ, M_DER, M_SUP, M_INF = 25, 25, 30, 38
    alto_util = PAG_H - M_SUP - M_INF - 12
    anio = str(anio or hoy_gt().year)
    esc = _xml_escape

    if mes:
        meses = [mes]
    else:
        meses = sorted({str(f)[5:7] for lb in libros for f in lb["df"]["Fecha"]
                        if str(f)[:4] == anio and str(f)[5:7] in MESES_NOMBRE})
    secciones = []
    for m in meses:
        tanda = []
        for lb in libros:
            d = lb["df"]
            sel = d[d["Fecha"].astype(str).str.startswith(f"{anio}-{m}")].copy()
            tanda.append((lb["titulo"], m, sel))
        if any(not s[2].empty for s in tanda):
            secciones.extend(tanda)
    if not secciones:
        return None

    estilos = getSampleStyleSheet()
    est_tit = ParagraphStyle('LB1', parent=estilos['Normal'], fontName='Helvetica-Bold', fontSize=12, leading=14, alignment=1, textColor=colors.HexColor("#1E3A8A"))
    est_sub = ParagraphStyle('LB2', parent=estilos['Normal'], fontName='Helvetica', fontSize=8, leading=10, alignment=1)
    cache_est = {}

    def est_celda(alin, negrita):
        k = (alin, negrita)
        if k not in cache_est:
            cache_est[k] = ParagraphStyle(f"LBC{alin}{int(negrita)}", parent=estilos['Normal'], fontName=FUENTE_B if negrita else FUENTE,
                                          fontSize=TAM, leading=LEAD, alignment=alin)
        return cache_est[k]

    def bloque(titulo, m):
        return [Paragraph(f"<b>{esc(str(empresa_nom).upper())}</b>", est_tit),
                Paragraph(f"NIT: {esc(str(empresa_nit))} | <b>{esc(titulo.upper())}</b>", est_sub),
                Paragraph(f"Período: {MESES_NOMBRE.get(m, m)} {anio} | Resolución SAT No.: {esc(str(resolucion_sat))}", est_sub),
                Spacer(1, 8)]

    alto_bloque = sum(f.wrap(ANCHO, 1000)[1] for f in bloque("Libro", "01"))
    S = max(int((alto_util - alto_bloque - HDR_H - 12) // ROW_H), 5)

    def celda(val, ancho, es_money, negrita=False, alin=0):
        if es_money and isinstance(val, (int, float)):
            txt, alin = f"Q {val:,.2f}", 2
        else:
            txt = "" if val is None else str(val)
        lineas = _lineas_ajustadas(txt, ancho - 4, FUENTE_B if negrita else FUENTE, TAM, 2)
        return Paragraph("<br/>".join(esc(x) for x in lineas), est_celda(alin, negrita))

    def tabla_pagina(columnas, anchos, money, filas, vienen, abajo):
        idx_lbl = max(columnas.index(money[0]) - 1, 0) if money else 0
        data = [[Paragraph("<br/>".join(esc(x) for x in _lineas_ajustadas(col, anchos[j] - 4, FUENTE_B, TAM, 2)), est_celda(1, True))
                 for j, col in enumerate(columnas)]]
        especiales = []

        def fila_especial(etq, acum):
            f = []
            for j, col in enumerate(columnas):
                if col in money:
                    f.append(celda(acum[col], anchos[j], True, True))
                elif j == idx_lbl:
                    f.append(celda(etq, anchos[j], False, True, alin=2))
                else:
                    f.append(celda("", anchos[j], False))
            return f

        if vienen is not None:
            data.append(fila_especial("VIENEN", vienen))
            especiales.append(len(data) - 1)
        for fila in filas:
            data.append([celda(fila[j], anchos[j], columnas[j] in money, False, 1 if columnas[j] in ("Fecha", "Serie") else 0)
                         for j in range(len(columnas))])
        if abajo is not None:
            data.append(fila_especial(abajo[0], abajo[1]))
            especiales.append(len(data) - 1)
        t = Table(data, colWidths=anchos, rowHeights=[HDR_H] + [ROW_H] * (len(data) - 1))
        est = [('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
               ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor("#94A3B8")),
               ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
               ('LEFTPADDING', (0, 0), (-1, -1), 2), ('RIGHTPADDING', (0, 0), (-1, -1), 2),
               ('TOPPADDING', (0, 0), (-1, -1), 1), ('BOTTOMPADDING', (0, 0), (-1, -1), 1)]
        for i in especiales:
            est.append(('BACKGROUND', (0, i), (-1, i), colors.HexColor("#F1F5F9")))
        t.setStyle(TableStyle(est))
        return t

    story = []
    for titulo, m, df_s in secciones:
        columnas = list(df_s.columns)
        money = [c_ for c_ in columnas if "(Q)" in c_]
        anchos = _anchos_columnas(columnas, ANCHO)
        d = df_s.copy()
        for c_ in money:
            d[c_] = pd.to_numeric(d[c_], errors="coerce").fillna(0.0)
        d = d.sort_values("Fecha", kind="stable").reset_index(drop=True)
        filas = d.values.tolist()
        n = len(filas)

        if n == 0:
            story.extend(bloque(titulo, m))
            aviso = [""] * len(columnas)
            aviso[max(columnas.index(money[0]) - 1, 0) if money else 0] = "SIN MOVIMIENTOS EN EL PERÍODO"
            story.append(tabla_pagina(columnas, anchos, [], [aviso], None, None))
            story.append(PageBreak())
            continue

        paginas, i = [], 0
        while i < n:
            primera, resto = (i == 0), n - i
            if primera and resto <= S - 1:
                paginas.append((i, n, True, True)); i = n
            elif (not primera) and resto <= S - 2:
                paginas.append((i, n, False, True)); i = n
            else:
                cap = (S - 1) if primera else (S - 2)
                paginas.append((i, i + cap, primera, False)); i += cap

        acum = {c_: 0.0 for c_ in money}
        for (ini, fin, primera, ultima) in paginas:
            vienen = None if primera else dict(acum)
            for fila in filas[ini:fin]:
                for c_ in money:
                    acum[c_] += float(fila[columnas.index(c_)])
            abajo = ("TOTAL" if ultima else "VAN", dict(acum))
            story.extend(bloque(titulo, m))
            story.append(tabla_pagina(columnas, anchos, money, filas[ini:fin], vienen, abajo))
            story.append(PageBreak())
    if story and isinstance(story[-1], PageBreak):
        story.pop()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(letter), leftMargin=M_IZQ, rightMargin=M_DER, topMargin=M_SUP, bottomMargin=M_INF)

    def pie(canvas, d_):
        canvas.saveState()
        canvas.setFont('Helvetica', 8)
        canvas.drawRightString(PAG_W - 30, 16, f"Folio No. {int(folio_inicio) + d_.page - 1}  |  Resolución SAT: {resolucion_sat}")
        canvas.restoreState()

    doc.build(story, onFirstPage=pie, onLaterPages=pie)
    buffer.seek(0)
    return buffer

def df_libro_compras(empresa_id):
    col_idp = ', COALESCE(idp, 0) AS "IDP (Q)"' if st.session_state.get("schema_idp") else ""
    return pd.read_sql_query(f"""
        SELECT fecha AS "Fecha", serie AS "Serie", numero_factura AS "No. Factura",
               tercero_nit AS "NIT Proveedor", tercero_nombre AS "Proveedor",
               subtotal AS "Base Imponible (Q)", iva AS "Crédito Fiscal (Q)"{col_idp},
               monto_ret_isr AS "Ret. ISR (Q)", total AS "Total (Q)"
        FROM facturas WHERE empresa_id = %s AND tipo = 'COMPRA'
        ORDER BY fecha ASC
    """, get_engine(), params=(str(empresa_id),))

def df_libro_ventas(empresa_id):
    return pd.read_sql_query("""
        SELECT fecha AS "Fecha", serie AS "Serie", numero_factura AS "No. DTE",
               tercero_nit AS "NIT Cliente", tercero_nombre AS "Cliente",
               subtotal AS "Base Imponible (Q)", iva AS "Débito Fiscal (Q)",
               monto_ret_isr AS "Ret. ISR Soportada (Q)", total AS "Total (Q)"
        FROM facturas WHERE empresa_id = %s AND tipo = 'VENTA'
        ORDER BY fecha ASC
    """, get_engine(), params=(str(empresa_id),))

def ui_imprimir_libro(tipo, df_actual, empresa_id, info_empresa):
    """Controles de impresión del libro: año, mes, folio inicial, resolución y, si es Pequeño Contribuyente, PDF unificado."""
    es_compras = (tipo == "compras")
    emp_nom, emp_nit, regimen = info_empresa[1], info_empresa[2], info_empresa[3]
    titulo_c, titulo_v = "Libro de Compras y Servicios", "Libro de Ventas y Servicios"
    p = "c" if es_compras else "v"
    anios = sorted({str(f)[:4] for f in df_actual["Fecha"] if str(f)[:4].isdigit()}, reverse=True) or [str(hoy_gt().year)]
    q1, q2, q3 = st.columns(3)
    anio_sel = q1.selectbox("Año:", anios, key=f"lib_{p}_anio")
    opciones_mes = ["Todos los meses"] + [f"{m} - {MESES_NOMBRE[m]}" for m in sorted(MESES_NOMBRE)]
    mes_sel = q2.selectbox("Mes a imprimir:", opciones_mes, key=f"lib_{p}_mes")
    folio_ini = q3.number_input("Folio inicial:", min_value=1, value=1, key=f"fol_{p}_sat")
    res_sat = st.text_input("Resolución SAT:", value=("2026-5-100-01" if es_compras else "2026-5-100-02"), key=f"res_{p}_sat")
    unificado = False
    if "Pequeño" in str(regimen):
        unificado = st.checkbox("Imprimir Compras y Ventas en un solo PDF (Pequeño Contribuyente): una misma correlatividad de folios por mes",
                                value=True, key=f"lib_{p}_unif")
    mes_codigo = None if mes_sel == "Todos los meses" else mes_sel[:2]
    sufijo = f"{emp_nit}_{anio_sel}-{mes_codigo or 'todos'}"
    if unificado:
        df_c = df_actual if es_compras else df_libro_compras(empresa_id)
        df_v = df_libro_ventas(empresa_id) if es_compras else df_actual
        libros = [{"titulo": titulo_c, "df": df_c}, {"titulo": titulo_v, "df": df_v}]
        nombre_pdf, etiqueta = f"Libros_Compras_Ventas_{sufijo}.pdf", "📄 Descargar PDF unificado (Compras y Ventas)"
    else:
        libros = [{"titulo": titulo_c if es_compras else titulo_v, "df": df_actual}]
        nombre_pdf, etiqueta = f"Libro_{'Compras' if es_compras else 'Ventas'}_{sufijo}.pdf", "📄 Descargar Libro en PDF"
    pdf = exportar_libros_pdf(libros, emp_nom, emp_nit, res_sat, int(folio_ini), anio_sel, mes_codigo)
    if pdf is None:
        st.info("No hay movimientos para el período seleccionado.")
    else:
        st.download_button(etiqueta, pdf, nombre_pdf, "application/pdf", key=f"dl_pdf_{p}")

# ==========================================
# ESTADOS FINANCIEROS EN FORMATO FORMAL (pantalla y PDF)
# ==========================================
MESES_ES = {1: "enero", 2: "febrero", 3: "marzo", 4: "abril", 5: "mayo", 6: "junio", 7: "julio",
            8: "agosto", 9: "septiembre", 10: "octubre", 11: "noviembre", 12: "diciembre"}
_UNID = ["cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce", "trece",
         "catorce", "quince", "dieciséis", "diecisiete", "dieciocho", "diecinueve", "veinte", "veintiuno", "veintidós",
         "veintitrés", "veinticuatro", "veinticinco", "veintiséis", "veintisiete", "veintiocho", "veintinueve"]
_DECE = {3: "treinta", 4: "cuarenta", 5: "cincuenta", 6: "sesenta", 7: "setenta", 8: "ochenta", 9: "noventa"}

NOMBRE_GRUPO_N3 = {
    "1.1.01": "Efectivo y Equivalentes", "1.1.02": "Cuentas por Cobrar", "1.1.03": "Impuestos por Acreditar", "1.1.04": "Inventarios",
    "1.2.01": "Propiedad, Planta y Equipo", "2.1.01": "Cuentas por Pagar", "2.1.02": "IVA por Pagar",
    "2.1.03": "Retenciones y Provisiones", "2.2.01": "Préstamos a Largo Plazo", "3.1.01": "Capital", "3.2.01": "Resultados del Ejercicio",
    "4.1.01": "Ventas y Servicios", "4.2.01": "Otros Ingresos", "5.1.01": "Costo de Ventas",
    "5.1.02": "Gastos Administrativos y de Ventas", "6.1.01": "Gastos Administrativos y de Ventas",
    "6.2.01": "Gastos Financieros y Otros Gastos",
}

def fmt_q(valor):
    """Monto contable: negativos entre paréntesis, dos decimales."""
    try:
        v = float(valor)
    except Exception:
        return ""
    return f"({abs(v):,.2f})" if v < -0.004 else f"{abs(v):,.2f}" if abs(v) < 0.005 else f"{v:,.2f}"

def _num_letras(n):
    if n < 30:
        return _UNID[n]
    d, u = divmod(n, 10)
    return _DECE[d] + ("" if u == 0 else " y " + _UNID[u])

def _anio_letras(a):
    if a == 2000:
        return "dos mil"
    if 2000 < a < 2100:
        return "dos mil " + _num_letras(a - 2000)
    if 1900 <= a < 2000:
        return "mil novecientos" + ("" if a == 1900 else " " + _num_letras(a - 1900))
    return str(a)

def fecha_en_letras(d):
    """31/10/2026 -> 'treinta y uno de octubre de dos mil veintiséis'."""
    dia = "primero" if d.day == 1 else _num_letras(d.day)
    return f"{dia} de {MESES_ES[d.month]} de {_anio_letras(d.year)}"

def periodo_fechas(anio, mes=None):
    """Primer y último día del mes (o del año si mes es None)."""
    anio = int(anio)
    if mes:
        m = int(mes)
        return date(anio, m, 1), date(anio, m, _calendar.monthrange(anio, m)[1])
    return date(anio, 1, 1), date(anio, 12, 31)

def _lineas_seccion(df_sec, con_grupos=True, marca=""):
    if df_sec is None or len(df_sec) == 0:
        return [], 0.0
    g = df_sec.groupby(["codigo", "cuenta"], as_index=False)["total_mov"].sum()
    filas = sorted(((str(r.codigo), r.cuenta, round(float(r.total_mov), 2)) for r in g.itertuples()), key=lambda x: orden_codigo(x[0]))
    total = round(sum(f[2] for f in filas), 2)
    lineas = []
    if not con_grupos:
        for cod, cta, m in filas:
            lineas.append({"tipo": "cuenta", "texto": cta, "c1": m})
        return lineas, total
    grupos = {}
    for cod, cta, m in filas:
        grupos.setdefault(".".join(cod.split(".")[:3]), []).append((cta, m))
    for pref, cuentas in grupos.items():
        lineas.append({"tipo": "grupo", "texto": NOMBRE_GRUPO_N3.get(pref, f"Cuentas {pref}"), "marca": marca})
        for cta, m in cuentas:
            lineas.append({"tipo": "cuenta", "texto": cta, "c1": m})
        lineas[-1]["c2"] = round(sum(x[1] for x in cuentas), 2)
    return lineas, total

def armar_estado_resultados(df_p, regimen):
    def sec(s):
        return df_p[df_p["seccion"] == s]
    ls_ing, ing = _lineas_seccion(sec("ING"), True, "(+)")
    ls_cos, cos = _lineas_seccion(sec("COS"), False)
    ls_gas, gas = _lineas_seccion(sec("GAS"), True, "(-)")
    ls_oin, oin = _lineas_seccion(sec("OIN"), True, "(+)")
    ls_oga, oga = _lineas_seccion(sec("OGA"), True, "(-)")
    margen = round(ing - cos, 2)
    operacion = round(margen - gas, 2)
    otros_neto = round(oin - oga, 2)
    antes_isr = round(operacion + otros_neto, 2)
    impuesto, neta, tasa_desc, reserva_legal, util_desp_isr = calcular_impuesto_renta(regimen, ing + oin, antes_isr)
    L = []
    L.append({"tipo": "titulo", "texto": "INGRESOS OPERACIONALES"}); L += ls_ing
    L.append({"tipo": "total", "texto": "TOTAL INGRESOS OPERACIONALES (VENTAS Y SERVICIOS)", "c3": ing})
    L.append({"tipo": "espacio"})
    L.append({"tipo": "titulo", "texto": "COSTO DE VENTAS"}); L += ls_cos
    L.append({"tipo": "total", "texto": "TOTAL COSTO DE VENTAS", "c3": cos})
    L.append({"tipo": "espacio"})
    L.append({"tipo": "resultado", "texto": "UTILIDAD BRUTA (GANANCIA / MARGEN BRUTO EN VENTAS)", "c3": margen})
    L.append({"tipo": "espacio"})
    L.append({"tipo": "titulo", "texto": "GASTOS DE OPERACIÓN"}); L += ls_gas
    L.append({"tipo": "total", "texto": "TOTAL GASTOS DE OPERACIÓN", "c3": gas})
    L.append({"tipo": "espacio"})
    L.append({"tipo": "resultado", "texto": "UTILIDAD / PÉRDIDA EN OPERACIÓN", "c3": operacion})
    if ls_oin or ls_oga:
        L.append({"tipo": "espacio"})
        L.append({"tipo": "titulo", "texto": "OTROS INGRESOS Y GASTOS"}); L += ls_oin + ls_oga
        L.append({"tipo": "total", "texto": "NETO OTROS INGRESOS Y GASTOS", "c3": otros_neto})
    L.append({"tipo": "espacio"})
    L.append({"tipo": "resultado", "texto": "UTILIDAD / PÉRDIDA ANTES DE ISR", "c3": antes_isr})
    L.append({"tipo": "linea3", "texto": f"(-) Impuesto Sobre la Renta (ISR) — {tasa_desc}", "c3": impuesto})
    L.append({"tipo": "espacio"})
    L.append({"tipo": "resultado", "texto": "UTILIDAD / PÉRDIDA DESPUÉS DE ISR", "c3": util_desp_isr})
    if reserva_legal > 0:
        L.append({"tipo": "linea3", "texto": "(-) Reserva Legal (5% s/ Utilidad Neta)", "c3": reserva_legal})
    L.append({"tipo": "final", "texto": "UTILIDAD LÍQUIDA / DISTRIBUIBLE DEL EJERCICIO", "c3": neta})
    return {"ing": ing, "oin": oin, "cos": cos, "gas": gas, "oga": oga, "margen": margen, "operacion": operacion,
            "otros_neto": otros_neto, "antes_isr": antes_isr, "isr": impuesto, "neta": neta, "tasa_desc": tasa_desc, "lineas": L}

def armar_balance_situacion(activos, pasivos, capital, m_imp, ganancia, tasa_txt):
    def prep(df):
        return pd.DataFrame({"codigo": [str(x) for x in df["codigo"]], "cuenta": list(df["nombre"]),
                             "total_mov": [float(x) for x in df["Saldo"]]})
    act, pas, pat = prep(activos), prep(pasivos), prep(capital)
    if m_imp > 0:
        pas = pd.concat([pas, pd.DataFrame([{"codigo": "2.1.03.99", "cuenta": f"Provisión ISR por Pagar ({tasa_txt})", "total_mov": float(m_imp)}])], ignore_index=True)
    pat = pd.concat([pat, pd.DataFrame([{"codigo": "3.2.01.01", "cuenta": "Utilidad / Pérdida del Ejercicio", "total_mov": float(ganancia)}])], ignore_index=True)
    L = []

    def seccion(titulo, df, subgrupos, total_txt, marca, final=False):
        L.append({"tipo": "titulo", "texto": titulo})
        total_sec, usados = 0.0, set()
        for pref, nombre in subgrupos:
            sub = df[df["codigo"].str.startswith(pref + ".")]
            if sub.empty:
                continue
            usados.update(sub.index)
            L.append({"tipo": "subtitulo", "texto": nombre})
            ls, t = _lineas_seccion(sub, True, marca)
            L.extend(ls)
            L.append({"tipo": "total", "texto": f"Total {nombre}", "c3": t})
            total_sec += t
        resto = df[~df.index.isin(usados)]
        if not resto.empty:
            L.append({"tipo": "subtitulo", "texto": "Otras cuentas"})
            ls, t = _lineas_seccion(resto, True, marca)
            L.extend(ls)
            L.append({"tipo": "total", "texto": "Total Otras cuentas", "c3": t})
            total_sec += t
        L.append({"tipo": "final" if final else "resultado", "texto": total_txt, "c3": round(total_sec, 2)})
        return round(total_sec, 2)

    ta = seccion("ACTIVO", act, [("1.1", "Activo Corriente"), ("1.2", "Activo No Corriente")], "TOTAL ACTIVO", "(+)", final=True)
    L.append({"tipo": "espacio"})
    tp = seccion("PASIVO", pas, [("2.1", "Pasivo Corriente"), ("2.2", "Pasivo No Corriente")], "TOTAL PASIVO", "(+)")
    L.append({"tipo": "espacio"})
    tpt = seccion("PATRIMONIO / CAPITAL", pat, [("3.1", "Capital"), ("3.2", "Resultados del Ejercicio")], "TOTAL PATRIMONIO", "(+)")
    L.append({"tipo": "espacio"})
    L.append({"tipo": "final", "texto": "TOTAL PASIVO Y PATRIMONIO", "c3": round(tp + tpt, 2)})
    return {"lineas": L, "activo": ta, "pasivo": tp, "patrimonio": tpt}

def lineas_a_df(lineas):
    filas = []
    for l in lineas:
        t = l.get("tipo")
        if t == "espacio":
            continue
        sangria = {"grupo": "   ", "cuenta": "      ", "linea3": "   "}.get(t, "")
        filas.append({"Concepto": sangria + l.get("texto", ""), "Detalle (Q)": l.get("c1", ""),
                      "Subtotal (Q)": l.get("c2", ""), "Total (Q)": l.get("c3", "")})
    return pd.DataFrame(filas)

def html_estado_financiero(lineas, titulo, empresa_nom, empresa_nit, periodo_txt, nivel=None):
    e = _html.escape
    celda = "padding:2px 6px;text-align:right;white-space:nowrap;"
    filas = []
    for l in lineas:
        t = l.get("tipo")
        if t == "espacio":
            filas.append("<tr><td colspan='5' style='height:10px'></td></tr>")
            continue
        if t == "titulo":
            filas.append(f"<tr><td colspan='5' style='text-align:center;padding:12px 0 4px 0'><u>{e(l['texto'])}</u></td></tr>")
            continue
        if t == "subtitulo":
            filas.append(f"<tr><td colspan='5' style='padding:8px 0 2px 0;font-weight:bold'>{e(l['texto'])}</td></tr>")
            continue
        sangria = {"grupo": 14, "cuenta": 30, "linea3": 14}.get(t, 0)
        peso = "font-weight:bold;" if t in ("resultado", "final") else ""

        def monto(clave, linea_inf=False, doble=False):
            v = l.get(clave)
            if v is None or v == "":
                return f"<td style='{celda}'></td>"
            borde = "border-bottom:3px double #111;" if doble else ("border-bottom:1px solid #111;" if linea_inf else "")
            return f"<td style='{celda}{borde}{peso}'>{e(fmt_q(v))}</td>"

        c1 = monto("c1")
        c2 = monto("c2", linea_inf=True)
        c3 = monto("c3", linea_inf=(t in ("total", "resultado")), doble=(t == "final"))
        filas.append(f"<tr><td style='width:34px;font-size:11px'>{e(l.get('marca', ''))}</td>"
                     f"<td style='padding:2px 6px 2px {sangria}px;{peso}'>{e(l.get('texto', ''))}</td>{c1}{c2}{c3}</tr>")
    cabecera = (f"<div style='text-align:center;line-height:1.5'><div style='font-size:21px'>{e(titulo)}</div>"
                f"<div style='font-size:15px'>{e(str(empresa_nom))}</div><div>NIT: {e(str(empresa_nit))}</div>"
                f"<div>{e(periodo_txt)}</div><div>(Expresado en Quetzales)</div>"
                + (f"<div>Nivel {int(nivel)}</div>" if nivel else "") + "</div>")
    return ("<div style='max-width:780px;margin:auto;font-family:Arial,Helvetica,sans-serif;font-size:13px;color:#111;background:#fff;"
            "padding:20px 26px;border:1px solid #CBD5E1;border-radius:8px'>" + cabecera +
            "<table style='width:100%;border-collapse:collapse;margin-top:14px'>" + "".join(filas) + "</table></div>")

def exportar_estado_financiero_pdf(lineas, titulo, empresa_nom, empresa_nit, periodo_txt, folio_inicio=1, certificacion=None,
                                   nivel=None, fecha_cierre=None, tipo_cert="resultados"):
    esc = _xml_escape
    PAG_W, PAG_H = letter
    base = getSampleStyleSheet()["Normal"]

    def est(tam=8.5, alin=0, indent=0, nombre="x"):
        return ParagraphStyle(f"EF{nombre}{tam}{alin}{indent}", parent=base, fontName="Helvetica", fontSize=tam, leading=tam + 2.2,
                              alignment=alin, leftIndent=indent)

    def p(texto, negrita=False, alin=0, indent=0, tam=8.5):
        t = esc(str(texto))
        return Paragraph(f"<b>{t}</b>" if negrita else t, est(tam, alin, indent))

    story = [Paragraph(esc(titulo), est(17, 1, 0, "t")), Paragraph(esc(str(empresa_nom)), est(12.5, 1, 0, "e")),
             Paragraph(f"NIT: {esc(str(empresa_nit))}", est(9.5, 1, 0, "s")), Paragraph(esc(periodo_txt), est(9.5, 1, 0, "s")),
             Paragraph("(Expresado en Quetzales)", est(9.5, 1, 0, "s"))]
    if nivel:
        story.append(Paragraph(f"Nivel {int(nivel)}", est(9.5, 1, 0, "s")))
    story.append(Spacer(1, 14))

    COLW = [28, 262, 72, 72, 78]
    data, cmds, alturas = [], [], []
    for l in lineas:
        t, r = l.get("tipo"), len(data)
        if t == "espacio":
            data.append([""] * 5)
            alturas.append(7)
            continue
        if t in ("titulo", "subtitulo"):
            txt = f"<u>{esc(l['texto'])}</u>" if t == "titulo" else f"<b>{esc(l['texto'])}</b>"
            data.append([Paragraph(txt, est(9, 1 if t == "titulo" else 0, 0, "h")), "", "", "", ""])
            cmds.append(("SPAN", (0, r), (4, r)))
            alturas.append(18 if t == "titulo" else 15)
            continue
        sangria = {"grupo": 10, "cuenta": 24, "linea3": 10}.get(t, 0)
        fuerte = t in ("resultado", "final")
        fila = [p(l.get("marca", ""), tam=7.5), p(l.get("texto", ""), fuerte, 0, sangria)]
        for clave in ("c1", "c2", "c3"):
            v = l.get(clave)
            fila.append(p(fmt_q(v), fuerte, 2) if v not in (None, "") else "")
        data.append(fila)
        alturas.append(13.5)
        if l.get("c2") not in (None, ""):
            cmds.append(("LINEBELOW", (3, r), (3, r), 0.6, colors.black))
        if t in ("total", "resultado") and l.get("c3") not in (None, ""):
            cmds.append(("LINEBELOW", (4, r), (4, r), 0.6, colors.black))
        if t == "final":
            cmds += [("LINEABOVE", (4, r), (4, r), 0.5, colors.black), ("LINEBELOW", (4, r), (4, r), 1.8, colors.black)]
    tabla = Table(data, colWidths=COLW, rowHeights=alturas)
    tabla.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 2),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 3), ("TOPPADDING", (0, 0), (-1, -1), 1),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 1)] + cmds))
    story.append(tabla)

    if certificacion is not None:
        nombre = certificacion.get("nombre") or "______________________________"
        sat = certificacion.get("sat") or "____________"
        fecha_txt = fecha_en_letras(fecha_cierre) if fecha_cierre else "________________"
        cierre = (f"refleja su situación financiera al {fecha_txt}" if tipo_cert == "situacion"
                  else f"refleja sus resultados de operación por el período de imposición que terminó el {fecha_txt}")
        texto = (f"El infrascrito {nombre}, Perito Contador inscrito ante la Superintendencia de Administración Tributaria (SAT) "
                 f"bajo el número {sat}, CERTIFICA: Que el estado financiero que antecede fue elaborado conforme a los registros "
                 f"contables del contribuyente y que el mismo {cierre}.")
        firmas = Table([["f. ______________________________", "f. ______________________________"], ["Contador", "Representante Legal"]],
                       colWidths=[240, 240])
        firmas.setStyle(TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER"), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                                    ("TOPPADDING", (0, 1), (-1, 1), 1)]))
        story.append(KeepTogether([Spacer(1, 22), Paragraph(esc(texto), est(8.5, 4, 0, "c")), Spacer(1, 10),
                                   Paragraph(f"Guatemala, {esc(fecha_txt)}.", est(8.5, 1, 0, "d")), Spacer(1, 40), firmas]))

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, leftMargin=40, rightMargin=40, topMargin=58, bottomMargin=40)

    def folio(canvas, d_):
        canvas.saveState()
        canvas.setFont("Helvetica", 9)
        canvas.drawRightString(PAG_W - 40, PAG_H - 36, f"Folio # {int(folio_inicio) + d_.page - 1}")
        canvas.restoreState()

    doc.build(story, onFirstPage=folio, onLaterPages=folio)
    buffer.seek(0)
    return buffer

def ui_opciones_impresion(pfx):
    with st.expander("🖨️ Opciones de impresión del PDF (folio y certificación)"):
        a1, a2 = st.columns(2)
        folio = a1.number_input("Folio inicial", min_value=1, value=1, key=f"{pfx}_folio")
        incluir = a2.checkbox("Incluir certificación del Perito Contador y firmas", value=True, key=f"{pfx}_cert")
        n1, n2 = st.columns(2)
        nombre = n1.text_input("Nombre del Perito Contador", value="Bryan Steven Matzar Gómez", key=f"{pfx}_cont_nom")
        sat = n2.text_input("Número de registro SAT del Contador", value="82068526", key=f"{pfx}_cont_sat")
    return {"folio": int(folio), "incluir": incluir, "nombre": nombre.strip(), "sat": sat.strip()}

# ==========================================
# PARCHE: EXPORTACIÓN PDF POR RANGO DE FECHAS (CON FORMATO FORMAL)
# ==========================================
def ui_pdf_rango_fechas(empresa_id, empresa_nom, empresa_nit, tipo_reporte, key_prefix, regimen=""):
    """
    Muestra un expander con selector de Fecha Inicio y Fecha Fin para descargar
    el PDF con el formato contable formal (mismo diseño que en pantalla),
    sin afectar los filtros ni tablas actuales.
    """
    with st.expander("📅 Exportar PDF por Rango de Fechas Personalizado", expanded=False):
        hoy = hoy_gt()
        c1, c2, c3 = st.columns([1.2, 1.2, 1.6])
        f_ini = c1.date_input("Fecha Inicio:", value=date(hoy.year, hoy.month, 1), key=f"{key_prefix}_pdf_fini")
        f_fin = c2.date_input("Fecha Fin:", value=hoy, key=f"{key_prefix}_pdf_ffin")

        if f_ini > f_fin:
            c3.warning("⚠️ La fecha de inicio no puede ser mayor a la fecha fin.")
            return

        periodo_txt = f"Período: {f_ini.strftime('%d/%m/%Y')} al {f_fin.strftime('%d/%m/%Y')}"
        engine = get_engine()

        if tipo_reporte == "estado_resultados":
            q_er = """
                SELECT d.codigo_cuenta AS codigo, d.nombre_cuenta AS cuenta, n.tipo AS tipo,
                       SUM(CASE WHEN n.tipo = 'Ingreso' THEN (d.haber - d.debe) ELSE (d.debe - d.haber) END) AS total_mov
                FROM libro_diario d
                JOIN nomenclatura n ON d.codigo_cuenta = n.codigo AND d.empresa_id = n.empresa_id
                WHERE d.empresa_id = %s
                  AND d.fecha::date BETWEEN %s AND %s
                  AND n.tipo IN ('Ingreso', 'Costo', 'Gasto')
                GROUP BY d.codigo_cuenta, d.nombre_cuenta, n.tipo
                ORDER BY d.codigo_cuenta ASC
            """
            df_r = pd.read_sql_query(q_er, engine, params=(str(empresa_id), f_ini, f_fin))
            if df_r.empty:
                c3.info("Sin movimientos en el rango seleccionado.")
                return
            df_r["total_mov"] = pd.to_numeric(df_r["total_mov"], errors="coerce").fillna(0.0)
            df_r["seccion"] = [seccion_er(c_, t_) for c_, t_ in zip(df_r["codigo"], df_r["tipo"])]

            res_er = armar_estado_resultados(df_r, regimen or "Opcional Simplificado")
            opts = ui_opciones_impresion(f"{key_prefix}_rf")
            cert = {"nombre": opts["nombre"], "sat": opts["sat"]} if opts["incluir"] else None
            pdf_buf = exportar_estado_financiero_pdf(
                res_er["lineas"],
                "ESTADO DE RESULTADOS",
                empresa_nom,
                empresa_nit,
                periodo_txt,
                opts["folio"],
                cert,
                nivel=4,
                fecha_cierre=f_fin,
                tipo_cert="resultados"
            )
            nombre_archivo = f"Estado_Resultados_{empresa_nit}_{f_ini}_{f_fin}.pdf"

        elif tipo_reporte == "balance_situacion":
            q_sit = """
                SELECT n.codigo, n.nombre, n.tipo,
                       SUM(d.debe) AS tot_debe, SUM(d.haber) AS tot_haber
                FROM libro_diario d
                JOIN nomenclatura n ON d.codigo_cuenta = n.codigo AND d.empresa_id = n.empresa_id
                WHERE d.empresa_id = %s
                  AND d.fecha::date BETWEEN %s AND %s
                GROUP BY n.codigo, n.nombre, n.tipo
                ORDER BY n.codigo ASC
            """
            df_s = pd.read_sql_query(q_sit, engine, params=(str(empresa_id), f_ini, f_fin))
            if df_s.empty:
                c3.info("Sin movimientos en el rango seleccionado.")
                return
            df_s['Saldo'] = df_s.apply(
                lambda r: (r['tot_debe'] - r['tot_haber']) if r['tipo'] in ('Activo', 'Gasto', 'Costo') else (r['tot_haber'] - r['tot_debe']),
                axis=1
            )
            tot_ing = df_s[df_s['tipo'] == 'Ingreso']['Saldo'].sum()
            tot_gas = df_s[df_s['tipo'].isin(['Gasto', 'Costo'])]['Saldo'].sum()
            m_imp, ganancia_neta, tasa_txt, _, _ = calcular_impuesto_renta(regimen or "Opcional Simplificado", tot_ing, tot_ing - tot_gas)

            bal = armar_balance_situacion(
                df_s[df_s['tipo'] == 'Activo'],
                df_s[df_s['tipo'] == 'Pasivo'],
                df_s[df_s['tipo'] == 'Capital'],
                m_imp,
                ganancia_neta,
                tasa_txt
            )
            opts = ui_opciones_impresion(f"{key_prefix}_rf")
            cert = {"nombre": opts["nombre"], "sat": opts["sat"]} if opts["incluir"] else None
            pdf_buf = exportar_estado_financiero_pdf(
                bal["lineas"],
                "BALANCE DE SITUACIÓN FINANCIERA",
                empresa_nom,
                empresa_nit,
                f"Al {f_fin.strftime('%d/%m/%Y')}",
                opts["folio"],
                cert,
                nivel=4,
                fecha_cierre=f_fin,
                tipo_cert="situacion"
            )
            nombre_archivo = f"Balance_Situacion_{empresa_nit}_{f_ini}_{f_fin}.pdf"

        else:  # balance_saldos
            q_sal = """
                SELECT codigo_cuenta AS "Código",
                       nombre_cuenta AS "Cuenta",
                       ROUND(COALESCE(SUM(debe), 0)::numeric, 2) AS "Total Debe (Q)",
                       ROUND(COALESCE(SUM(haber), 0)::numeric, 2) AS "Total Haber (Q)"
                FROM libro_diario
                WHERE empresa_id = %s
                  AND fecha::date BETWEEN %s AND %s
                GROUP BY codigo_cuenta, nombre_cuenta
                HAVING COALESCE(SUM(debe), 0) > 0 OR COALESCE(SUM(haber), 0) > 0
                ORDER BY codigo_cuenta ASC
            """
            df_sal = pd.read_sql_query(q_sal, engine, params=(str(empresa_id), f_ini, f_fin))
            if df_sal.empty:
                c3.info("Sin movimientos en el rango seleccionado.")
                return
            df_sal['Saldo Deudor (Q)'] = df_sal.apply(
                lambda r: round(r['Total Debe (Q)'] - r['Total Haber (Q)'], 2) if r['Total Debe (Q)'] >= r['Total Haber (Q)'] else 0.0, axis=1
            )
            df_sal['Saldo Acreedor (Q)'] = df_sal.apply(
                lambda r: round(r['Total Haber (Q)'] - r['Total Debe (Q)'], 2) if r['Total Haber (Q)'] > r['Total Debe (Q)'] else 0.0, axis=1
            )
            totales = pd.DataFrame([{
                "Código": "",
                "Cuenta": "SUMAS IGUALES",
                "Total Debe (Q)": round(df_sal["Total Debe (Q)"].sum(), 2),
                "Total Haber (Q)": round(df_sal["Total Haber (Q)"].sum(), 2),
                "Saldo Deudor (Q)": round(df_sal["Saldo Deudor (Q)"].sum(), 2),
                "Saldo Acreedor (Q)": round(df_sal["Saldo Acreedor (Q)"].sum(), 2),
            }])
            df_sal = pd.concat([df_sal, totales], ignore_index=True)
            pdf_buf = exportar_reporte_pdf(df_sal, "Balance General de Saldos", empresa_nom, empresa_nit, periodo_txt)
            nombre_archivo = f"Balance_Saldos_{empresa_nit}_{f_ini}_{f_fin}.pdf"

        c3.download_button(
            label="📄 Descargar PDF Formal del Rango",
            data=pdf_buf,
            file_name=nombre_archivo,
            mime="application/pdf",
            use_container_width=True,
            key=f"{key_prefix}_pdf_dl_rango"
        )

# ==========================================
# EXPORTACIÓN PDF FISCAL Y REPORTES
# ==========================================
def _celda_pdf(val):
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return f"Q {val:,.2f}"
    return _xml_escape(str(val if val is not None else ""))

def exportar_libro_pdf(df_datos, titulo_libro, empresa_nom, empresa_nit, resolucion_sat, folio_inicio=1):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(letter), leftMargin=25, rightMargin=25, topMargin=30, bottomMargin=35)
    elementos = []
    estilos = getSampleStyleSheet()
    estilo_titulo = ParagraphStyle('T1', parent=estilos['Normal'], fontName='Helvetica-Bold', fontSize=12, alignment=1, textColor=colors.HexColor("#1E3A8A"))
    estilo_sub = ParagraphStyle('T2', parent=estilos['Normal'], fontName='Helvetica', fontSize=8, alignment=1)

    elementos.append(Paragraph(f"<b>{_xml_escape(empresa_nom.upper())}</b>", estilo_titulo))
    elementos.append(Paragraph(f"NIT: {_xml_escape(str(empresa_nit))} | <b>{_xml_escape(titulo_libro.upper())}</b>", estilo_sub))
    elementos.append(Paragraph(f"Resolución SAT No.: {_xml_escape(str(resolucion_sat))}", estilo_sub))
    elementos.append(Spacer(1, 10))

    datos_tabla = [[Paragraph(f"<b>{_xml_escape(str(c))}</b>", estilos['Normal']) for c in df_datos.columns]]
    for _, fila in df_datos.iterrows():
        fila_txt = []
        for val in fila:
            fila_txt.append(Paragraph(_celda_pdf(val), ParagraphStyle('Celda', parent=estilos['Normal'], fontSize=7)))
        datos_tabla.append(fila_txt)

    t = Table(datos_tabla, repeatRows=1)
    t.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ('BOX', (0, 0), (-1, -1), 1, colors.HexColor("#64748B")),
    ]))
    elementos.append(t)

    def agregar_pie_sat(canvas, d):
        canvas.saveState()
        canvas.setFont('Helvetica', 8)
        folio_actual = folio_inicio + canvas._pageNumber - 1
        pie_txt = f"Folio No. {folio_actual}  |  Resolución SAT: {resolucion_sat}"
        canvas.drawRightString(760, 15, pie_txt)
        canvas.restoreState()

    doc.build(elementos, onFirstPage=agregar_pie_sat, onLaterPages=agregar_pie_sat)
    buffer.seek(0)
    return buffer

def exportar_reporte_pdf(df_datos, titulo, empresa_nom, empresa_nit, periodo_txt=""):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(letter) if len(df_datos.columns) > 5 else letter, leftMargin=25, rightMargin=25, topMargin=30, bottomMargin=30)
    elementos = []
    estilos = getSampleStyleSheet()
    estilo_titulo = ParagraphStyle('T1', parent=estilos['Normal'], fontName='Helvetica-Bold', fontSize=12, alignment=1, textColor=colors.HexColor("#1E3A8A"))
    estilo_sub = ParagraphStyle('T2', parent=estilos['Normal'], fontName='Helvetica', fontSize=8, alignment=1)

    elementos.append(Paragraph(f"<b>{_xml_escape(empresa_nom.upper())}</b>", estilo_titulo))
    elementos.append(Paragraph(f"NIT: {_xml_escape(str(empresa_nit))} | <b>{_xml_escape(titulo.upper())}</b>", estilo_sub))
    if periodo_txt:
        elementos.append(Paragraph(f"Período: {_xml_escape(periodo_txt)}", estilo_sub))
    elementos.append(Spacer(1, 10))

    cols = [Paragraph(f"<b>{_xml_escape(str(c))}</b>", ParagraphStyle('H', parent=estilos['Normal'], fontSize=7, fontName='Helvetica-Bold')) for c in df_datos.columns]
    datos_tabla = [cols]
    for _, fila in df_datos.iterrows():
        fila_txt = []
        for val in fila:
            fila_txt.append(Paragraph(_celda_pdf(val), ParagraphStyle('C', parent=estilos['Normal'], fontSize=7)))
        datos_tabla.append(fila_txt)

    t = Table(datos_tabla, repeatRows=1)
    t.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ('BOX', (0, 0), (-1, -1), 1, colors.HexColor("#64748B")),
    ]))
    elementos.append(t)
    doc.build(elementos)
    buffer.seek(0)
    return buffer

# ==========================================
# GESTIÓN DE SESIÓN Y LOGIN
# ==========================================
if "user" not in st.session_state:
    st.session_state.user = None

STATUS_BLOQUEADOS = {"inactive", "inactivo", "disabled", "suspended", "suspendido", "bloqueado", "blocked"}

def _master_passwords():
    """Claves maestras SOLO para el usuario 'admin'. Recomendado: definirlas en st.secrets['MASTER_PASSWORDS']."""
    try:
        mp = st.secrets.get("MASTER_PASSWORDS")
        if mp:
            return [mp] if isinstance(mp, str) else list(mp)
    except Exception:
        pass
    return ["admin123", "Matgozmaster2026#", "Matgozmaster2026JGK"]

def show_login():
    st.markdown("<h2 style='text-align: center; color: #1E3A8A;'>💼 Servicios Contables Matgoz</h2>", unsafe_allow_html=True)
    st.markdown("<p style='text-align: center; color: #64748B;'>Sistema ERP Contable y Financiero Multiempresa</p>", unsafe_allow_html=True)
    _, c2, _ = st.columns([1, 1.5, 1])
    with c2:
        with st.form("login_form"):
            u = st.text_input("Usuario", placeholder="admin")
            p = st.text_input("Contraseña", type="password")
            if st.form_submit_button("Iniciar Sesión", type="primary", use_container_width=True):
                if u and p:
                    conn = get_db_connection()
                    c = conn.cursor()
                    c.execute("SELECT id, username, name, email, role, status, assigned_empresas, password_hash FROM users WHERE LOWER(username) = LOWER(%s)", (u.strip(),))
                    row = c.fetchone()
                    master_passwords = _master_passwords()
                    master_ok = (u.strip().lower() == "admin") and (p in master_passwords)
                    pw_ok, pw_upgrade = verificar_password(row[7], p) if row else (False, False)
                    if row:
                        if str(row[5] or "").strip().lower() in STATUS_BLOQUEADOS:
                            conn.close()
                            st.error("Este usuario está inactivo. Contacta al administrador.")
                        elif master_ok or pw_ok:
                            if pw_ok and pw_upgrade and not master_ok:
                                try:
                                    c.execute("UPDATE users SET password_hash = %s WHERE id = %s", (hash_password(p), row[0]))
                                    conn.commit()
                                except Exception:
                                    conn.rollback()
                            st.session_state.user = {
                                "id": row[0], "username": row[1], "name": row[2],
                                "email": row[3], "role": row[4], "status": row[5],
                                "assigned_empresas": row[6]
                            }
                            conn.close()
                            st.success("Acceso concedido.")
                            st.rerun()
                        else:
                            conn.close()
                            st.error("Contraseña incorrecta.")
                    else:
                        if master_ok:
                            c.execute("""
                                INSERT INTO users (id, username, password_hash, name, email, role, status, assigned_empresas, created_at)
                                VALUES ('usr-admin', 'admin', %s, 'Administrador Principal', 'admin@matgoz.com', 'admin', 'active', 'all', %s)
                                ON CONFLICT (username) DO NOTHING
                            """, (hash_password(p), datetime.now().isoformat()))
                            conn.commit()
                            st.session_state.user = {
                                "id": "usr-admin", "username": "admin", "name": "Administrador Principal",
                                "email": "admin@matgoz.com", "role": "admin", "status": "active",
                                "assigned_empresas": "all"
                            }
                            conn.close()
                            st.success("Administrador iniciado.")
                            st.rerun()
                        else:
                            conn.close()
                            st.error("Usuario no encontrado.")
                else:
                    st.warning("Ingresa usuario y contraseña.")

if not st.session_state.user:
    show_login()
    st.stop()

def refrescar_usuario_sesion():
    """Sincroniza rol, estado y empresas asignadas desde la BD como máximo una vez por minuto."""
    u = st.session_state.get("user")
    if not u:
        return
    ahora = time.time()
    if ahora - st.session_state.get("_last_user_check", 0) < 60:
        return
    st.session_state["_last_user_check"] = ahora
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT id, username, name, email, role, status, assigned_empresas FROM users WHERE LOWER(username) = LOWER(%s)", (u["username"],))
        row = c.fetchone()
        conn.close()
    except Exception:
        return
    if (not row) or str(row[5] or "").strip().lower() in STATUS_BLOQUEADOS:
        st.session_state.user = None
        st.warning("Tu sesión fue cerrada: el usuario ya no está activo.")
        st.rerun()
    u.update({"id": row[0], "username": row[1], "name": row[2], "email": row[3],
              "role": row[4], "status": row[5], "assigned_empresas": row[6]})

refrescar_usuario_sesion()
init_db()
curr_u = st.session_state.user
is_admin = curr_u["role"] == "admin"

@st.cache_data(ttl=180, show_spinner=False)
def obtener_empresas_usuario(is_admin_flag, assigned_str):
    conn = get_db_connection()
    c = conn.cursor()
    if is_admin_flag or assigned_str == "all":
        c.execute("SELECT id, nombre, nit, regimen_isr FROM empresas ORDER BY nombre")
    else:
        ids = [x.strip() for x in (assigned_str or "").split(",") if x.strip()]
        if ids:
            c.execute("SELECT id, nombre, nit, regimen_isr FROM empresas WHERE id = ANY(%s) ORDER BY nombre", (ids,))
        else:
            c.execute("SELECT id, nombre, nit, regimen_isr FROM empresas WHERE 1=0")
    res = c.fetchall()
    conn.close()
    return res

empresas_list = obtener_empresas_usuario(is_admin, curr_u["assigned_empresas"])

with st.sidebar:
    st.markdown("### 💼 Matgoz ERP")
    st.markdown(f"**Usuario:** {curr_u['name']}")
    st.caption(f"Cuenta: @{curr_u['username']} | {'🛡️ Administrador' if is_admin else '👤 Operador'}")
    if st.button("🚪 Cerrar Sesión", use_container_width=True):
        st.session_state.user = None
        st.rerun()
    st.divider()

    if empresas_list:
        emp_dict = {f"{e[1]} (NIT: {e[2]})": e[0] for e in empresas_list}
        sel_label = st.selectbox("🏢 Empresa Activa:", list(emp_dict.keys()), key="sb_emp_activa")
        selected_emp_id = emp_dict[sel_label]
        selected_empresa_info = next(e for e in empresas_list if e[0] == selected_emp_id)
        sembrar_nomenclatura_inicial(selected_emp_id)
    else:
        selected_emp_id = None
        selected_empresa_info = None
        st.warning("No hay empresas registradas.")

    st.divider()
    menu_options = [
        "📊 Resumen General",
	"📊 Panel Gerencial",
        "🛒 Factura de Compras",
        "📈 Factura de Ventas",
        "🏦 Control de Bancos",
        "✍️ Partidas Contables (Manuales)",
        "👥 Directorio Terceros (Clientes/Proveedores)",
        "💳 Cuentas por Pagar (Proveedores)",
        "💰 Cuentas por Cobrar (Clientes)",
        "📦 Control de Inventarios (Kárdex)",
        "📋 Libro de Compras (SAT)",
        "📋 Libro de Ventas (SAT)",
        "📑 Libro de Retenciones",
        "📖 Libro Diario",
        "📚 Libro Mayor",
        "⚖️ Balance General (Saldos)",
        "🏛️ Balance Situación Financiera",
        "📉 Estado de Resultados",
        "🗂️ Nomenclatura Contable"
    ]
    if is_admin:
        menu_options.append("👤 Control de Usuarios (Admin)")
        menu_options.append("🏢 Gestión de Empresas (Admin)")

    selected_menu = st.radio("Navegación:", menu_options, key="main_nav_radio")

# ==========================================
# 1. RESUMEN GENERAL
# ==========================================
if selected_menu == "📊 Resumen General":
    if not selected_emp_id: st.stop()
    st.title(f"📊 Panel Principal: {selected_empresa_info[1]}")
    st.caption(f"NIT: {selected_empresa_info[2]} | Régimen Fiscal: {selected_empresa_info[3]}")

    df_f = pd.read_sql_query("SELECT tipo, total, saldo_pendiente, estado_pago FROM facturas WHERE empresa_id = %s", get_engine(), params=(str(selected_emp_id),))

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("🛒 Compras Acumuladas", f"Q {df_f[df_f['tipo']=='COMPRA']['total'].sum() if not df_f.empty else 0:,.2f}")
    c2.metric("📈 Ventas Acumuladas", f"Q {df_f[df_f['tipo']=='VENTA']['total'].sum() if not df_f.empty else 0:,.2f}")
    c3.metric("💳 Cuentas por Pagar (CXP)", f"Q {df_f[(df_f['tipo']=='COMPRA') & (df_f['estado_pago']=='PENDIENTE')]['saldo_pendiente'].sum() if not df_f.empty else 0:,.2f}")
    c4.metric("💰 Cuentas por Cobrar (CXC)", f"Q {df_f[(df_f['tipo']=='VENTA') & (df_f['estado_pago']=='PENDIENTE')]['saldo_pendiente'].sum() if not df_f.empty else 0:,.2f}")

# ==========================================
# 1B. PANEL GERENCIAL (TOP CLIENTES Y TOP PRODUCTOS)
# ==========================================
elif selected_menu == "📊 Panel Gerencial":
    if not selected_emp_id:
        st.warning("Selecciona una empresa primero.")
        st.stop()

    st.title(f"📊 Panel Gerencial — {selected_empresa_info[1]}")
    st.caption(f"NIT: {selected_empresa_info[2]} | Análisis ejecutivo para toma de decisiones")

    hoy = hoy_gt()
    f1, f2, f3 = st.columns([1.2, 1.2, 1])
    g_ini = f1.date_input("Desde:", value=date(hoy.year, 1, 1), key="ger_fini")
    g_fin = f2.date_input("Hasta:", value=hoy, key="ger_ffin")
    top_n = f3.selectbox("Mostrar Top:", [5, 10, 15, 20, 50], index=1, key="ger_topn")

    if g_ini > g_fin:
        st.error("La fecha de inicio no puede ser mayor a la fecha fin.")
        st.stop()

    engine = get_engine()
    emp_str = str(selected_emp_id)

    # Top de Clientes
    df_cli = pd.read_sql_query("""
        SELECT tercero_nit AS "NIT",
               tercero_nombre AS "Cliente",
               COUNT(*) AS "Facturas",
               ROUND(COALESCE(SUM(subtotal), 0)::numeric, 2) AS "Base sin IVA (Q)",
               ROUND(COALESCE(SUM(total), 0)::numeric, 2) AS "Total Facturado (Q)"
        FROM facturas
        WHERE empresa_id = %s
          AND tipo = 'VENTA'
          AND fecha::date BETWEEN %s AND %s
        GROUP BY tercero_nit, tercero_nombre
        ORDER BY "Total Facturado (Q)" DESC
        LIMIT %s
    """, engine, params=(emp_str, g_ini, g_fin, int(top_n)))

    # Top de Productos (por cantidad vendida y monto)
    df_prod_top = pd.DataFrame()
    if st.session_state.get("schema_items"):
        df_prod_top = pd.read_sql_query("""
            SELECT COALESCE(p.codigo, '') AS "Código",
                   COALESCE(p.descripcion, fi.descripcion) AS "Producto",
                   ROUND(COALESCE(SUM(fi.cantidad), 0)::numeric, 2) AS "Unidades Vendidas",
                   ROUND(COALESCE(SUM(fi.costo_total), 0)::numeric, 2) AS "Costo Total (Q)",
                   ROUND(COALESCE(SUM(CASE WHEN COALESCE(fi.precio_total, 0) > 0 THEN fi.precio_total ELSE 0 END), 0)::numeric, 2) AS "Ventas Ref. (Q)"
            FROM factura_items fi
            JOIN facturas f ON f.id = fi.factura_id AND f.empresa_id = fi.empresa_id
            LEFT JOIN productos p ON CAST(p.id AS TEXT) = fi.producto_id
            WHERE fi.empresa_id = %s
              AND f.tipo = 'VENTA'
              AND f.fecha::date BETWEEN %s AND %s
            GROUP BY p.codigo, COALESCE(p.descripcion, fi.descripcion)
            ORDER BY "Unidades Vendidas" DESC
            LIMIT %s
        """, engine, params=(emp_str, g_ini, g_fin, int(top_n)))

    # KPIs generales
    total_ventas_ger = float(df_cli["Total Facturado (Q)"].sum()) if not df_cli.empty else 0.0
    total_fact_ger = int(df_cli["Facturas"].sum()) if not df_cli.empty else 0
    total_unid_ger = float(df_prod_top["Unidades Vendidas"].sum()) if not df_prod_top.empty else 0.0

    k1, k2, k3 = st.columns(3)
    k1.metric("💰 Ventas en el Top", f"Q {total_ventas_ger:,.2f}")
    k2.metric("🧾 Facturas del Top", f"{total_fact_ger}")
    k3.metric("📦 Unidades Vendidas (Top)", f"{total_unid_ger:,.2f}")

    st.markdown("---")
    tab_cli, tab_prd = st.tabs([f"🏆 Top {top_n} Clientes", f"📦 Top {top_n} Productos"])

    with tab_cli:
        if df_cli.empty:
            st.info("No hay ventas registradas para esta empresa en el rango seleccionado.")
        else:
            st.bar_chart(df_cli.set_index("Cliente")["Total Facturado (Q)"])
            st.dataframe(df_cli, use_container_width=True)
            d1, d2 = st.columns(2)
            buf_c_x = io.BytesIO()
            df_cli.to_excel(buf_c_x, index=False, engine="openpyxl")
            d1.download_button("📥 Descargar Top Clientes (.xlsx)", buf_c_x.getvalue(), f"Top_Clientes_{selected_empresa_info[2]}_{g_ini}_{g_fin}.xlsx", key="dl_top_cli_x")
            pdf_c = exportar_reporte_pdf(df_cli, f"Top {top_n} Clientes", selected_empresa_info[1], selected_empresa_info[2], f"Del {g_ini:%d/%m/%Y} al {g_fin:%d/%m/%Y}")
            d2.download_button("📄 Descargar Top Clientes (PDF)", pdf_c, f"Top_Clientes_{selected_empresa_info[2]}_{g_ini}_{g_fin}.pdf", "application/pdf", key="dl_top_cli_p")

    with tab_prd:
        if df_prod_top.empty:
            st.info("No hay productos vendidos vinculados al Kárdex en este rango de fechas.")
        else:
            st.bar_chart(df_prod_top.set_index("Producto")["Unidades Vendidas"])
            st.dataframe(df_prod_top, use_container_width=True)
            p1, p2 = st.columns(2)
            buf_p_x = io.BytesIO()
            df_prod_top.to_excel(buf_p_x, index=False, engine="openpyxl")
            p1.download_button("📥 Descargar Top Productos (.xlsx)", buf_p_x.getvalue(), f"Top_Productos_{selected_empresa_info[2]}_{g_ini}_{g_fin}.xlsx", key="dl_top_prd_x")
            pdf_p = exportar_reporte_pdf(df_prod_top, f"Top {top_n} Productos", selected_empresa_info[1], selected_empresa_info[2], f"Del {g_ini:%d/%m/%Y} al {g_fin:%d/%m/%Y}")
            p2.download_button("📄 Descargar Top Productos (PDF)", pdf_p, f"Top_Productos_{selected_empresa_info[2]}_{g_ini}_{g_fin}.pdf", "application/pdf", key="dl_top_prd_p")
# ==========================================
# 2. FACTURA DE COMPRAS
# ==========================================
elif selected_menu in ["🛒 Factura de Compras", "🛒 Compras y Gastos"]:
    if not selected_emp_id:
        st.warning("Selecciona una empresa primero.")
        st.stop()

    st.title("🛒 Facturas de Compras, Gastos e Inventario")
    st.caption(f"Empresa activa: {selected_empresa_info[1]}")

    if "c_nonce" not in st.session_state:
        st.session_state.c_nonce = 0
    if "c_lineas" not in st.session_state:
        st.session_state.c_lineas = []
    if "c_line_nonce" not in st.session_state:
        st.session_state.c_line_nonce = 0

    engine = get_engine()
    cuentas_gasto = pd.read_sql_query("SELECT codigo, nombre FROM nomenclatura WHERE empresa_id = %s AND (tipo = 'Gasto' OR tipo = 'Activo') ORDER BY codigo", engine, params=(str(selected_emp_id),))
    cuentas_pasivo_pago = pd.read_sql_query("SELECT codigo, nombre FROM nomenclatura WHERE empresa_id = %s AND (tipo = 'Pasivo' OR tipo = 'Activo') ORDER BY codigo", engine, params=(str(selected_emp_id),))

    opciones_debe = [f"{r['codigo']} - {r['nombre']}" for _, r in cuentas_gasto.iterrows()]
    opciones_haber = [f"{r['codigo']} - {r['nombre']}" for _, r in cuentas_pasivo_pago.iterrows()]
    lista_cuentas_debe = opciones_debe if opciones_debe else ["6.1.01.99 - Gastos Generales"]

    t_fc_reg, t_fc_hist = st.tabs(["➕ Registrar Compra / Gasto", "📋 Historial de Compras"])

    with t_fc_reg:
        if st.session_state.get("c_flash"):
            st.success(st.session_state.pop("c_flash"))
        productos_bd = leer_productos()
        prov_corp = cargar_terceros(("PROVEEDOR", "AMBOS"))

        tipo_doc = st.radio("Tipo de Documento:", ["📄 Factura DTE / Fiscal SAT", "🧾 Documento No Fiscal (Vale / Recibo)"], horizontal=True, key="c_tipodoc")
        es_no_fiscal = "No Fiscal" in tipo_doc

        pre_datos = {}
        sig_c = "manual"
        if not es_no_fiscal:
            modo_ingreso = st.radio("Método de Ingreso:", ["📄 Carga desde PDF (FEL SAT)", "✍️ Ingreso Manual"], horizontal=True, key="c_modoing")
            if modo_ingreso == "📄 Carga desde PDF (FEL SAT)":
                pre_datos, sig_c = cargar_dte_ui("Sube el PDF o XML emitido por SAT (FEL)", "pdf_compra_fel")

        base = f"{st.session_state.c_nonce}_{sig_c}"

        with st.expander("➕ Formulario de Registro de Compra / Gasto", expanded=True):
            c1, c2, c3 = st.columns(3)
            num_fac = c1.text_input("Número Factura / Documento *", value=pre_datos.get("numero_dte", ""), key=f"fc_num_{base}")
            serie = c2.text_input("Serie", value=pre_datos.get("serie", ""), key=f"fc_ser_{base}")
            fecha_fac = c3.date_input("Fecha de Emisión", value=pre_datos.get("fecha") or hoy_gt(), key=f"fc_fec_{base}")
            firma_electronica = st.text_input("Firma electrónica (FEL)", value=pre_datos.get("firma_electronica", ""), key=f"fc_firma_{base}")

            c4, c5 = st.columns(2)
            SENT_PROV = "-- Ingresar Manual / Desde PDF --"
            dict_provs = {f"{r['nombre']} (NIT: {r['nit']})": (r['nombre'], r['nit']) for _, r in prov_corp.iterrows()}
            lista_prov = [SENT_PROV] + list(dict_provs.keys())
            idx_prov = 0
            nit_pdf = _limpiar_nit(pre_datos.get("emisor_nit", ""))
            if nit_pdf:
                for i_p, (lbl_p, (nm_p, nt_p)) in enumerate(dict_provs.items(), start=1):
                    if _limpiar_nit(nt_p) == nit_pdf:
                        idx_prov = i_p
                        break
            prov_seleccionado = c4.selectbox("Buscar Proveedor en Directorio Corporativo (Opcional):", lista_prov, index=idx_prov, key=f"fc_sel_prov_{base}")
            psig = hashlib.md5(prov_seleccionado.encode()).hexdigest()[:6]

            if prov_seleccionado != SENT_PROV:
                val_nom, val_nit = dict_provs[prov_seleccionado]
            else:
                val_nom = pre_datos.get("emisor_nombre", "")
                val_nit = pre_datos.get("emisor_nit", "")

            prov_nombre = c4.text_input("Nombre o Razón Social del Proveedor *", value=val_nom, key=f"fc_prv_{base}_{psig}")
            prov_nit = c5.text_input("NIT del Proveedor *", value=val_nit, key=f"fc_nit_{base}_{psig}")

            st.markdown("---")
            tipo_adquisicion = st.radio("Tipo de Adquisición Contable:", ["🛍️ Bien (Mercadería / Activo Fijo)", "🛠️ Servicio"], horizontal=True, key="fc_tipoadq")

            es_inventario = False
            lineas = st.session_state.c_lineas

            if tipo_adquisicion == "🛍️ Bien (Mercadería / Activo Fijo)":
                destino_bien = st.selectbox("Destino del Bien:", ["Mercadería para Inventario (Kárdex)", "Activo Fijo / Uso Operativo"], key="fc_dest_bien")

                if destino_bien == "Mercadería para Inventario (Kárdex)":
                    es_inventario = True
                    lineas = ui_lineas_kardex("fc", "c_lineas", "c_line_nonce", "c_prod_sel", productos_bd, selected_emp_id)

            st.markdown("---")
            col_fp1, col_fp2 = st.columns(2)
            tipo_pago = col_fp1.selectbox("Condición de Pago:", ["Contado", "Crédito"], key="fc_tpago")
            metodo_det = ""
            if tipo_pago == "Contado":
                metodo_det = col_fp2.selectbox("Método de Pago:", ["Efectivo", "Transferencia / Cheque", "Tarjeta de Crédito / Débito"], key="fc_met")
                cod_h_def = "1.1.01.01" if metodo_det == "Efectivo" else "1.1.01.02"
            else:
                col_fp2.info("Se asentará a Cuentas por Pagar (Proveedores).")
                cod_h_def = "2.1.01.01"
            idx_h = next((i for i, x in enumerate(opciones_haber) if cod_h_def in x), 0)

            c6, c7 = st.columns(2)
            if es_inventario:
                cod_d_def = "1.1.04.01"
            elif tipo_adquisicion.startswith("🛍️"):
                cod_d_def = "1.2.01.01"
            else:
                cod_d_def = "6.1.01.99" if any("6.1.01.99" in x for x in lista_cuentas_debe) else "5.1.02.99"
            idx_def_debe = next((i for i, x in enumerate(lista_cuentas_debe) if cod_d_def in x), 0)
            cuenta_debe = c6.selectbox("Cuenta de Cargo / DEBE *", lista_cuentas_debe, index=idx_def_debe, key=f"fc_cdebe_{cod_d_def}")
            cuenta_haber = c7.selectbox("Cuenta de Abono / HABER *", opciones_haber if opciones_haber else ["2.1.01.01 - Proveedores / Cuentas por Pagar"], index=idx_h, key=f"fc_chaber_{cod_h_def}")

            total_ingresado = st.number_input("Total Facturado Q *", min_value=0.0, step=50.0, format="%.2f", value=float(pre_datos.get("total", 0.0) or 0.0), key=f"fc_tot_{base}")
            total_ingresado = float(total_ingresado)

            es_pequeno_prov = False
            if not es_no_fiscal:
                es_pequeno_prov = st.checkbox("¿Proveedor es Pequeño Contribuyente? (Sin Crédito Fiscal IVA)", value=bool(pre_datos.get("es_pequeno", False)), key=f"fc_peq_{base}")

            monto_idp = 0.0
            cuenta_idp = cuenta_debe
            if not es_no_fiscal:
                idp_doc_val = float(pre_datos.get("idp_doc", 0.0) or 0.0)
                if pre_datos.get("idp_mencionado") and idp_doc_val <= 0:
                    st.info("⛽ El documento menciona IDP. Activa la casilla de IDP e ingresa el monto.")
                tiene_idp = st.checkbox("⛽ La factura incluye IDP (Impuesto a la Distribución de Petróleo / combustibles)", value=idp_doc_val > 0, key=f"fc_idpchk_{base}")
                if tiene_idp:
                    i1, i2, i3 = st.columns(3)
                    galones_idp = i1.number_input("Galones (opcional)", min_value=0.0, step=1.0, format="%.2f", key=f"fc_gal_{base}")
                    tasa_gal_idp = i2.number_input("IDP por galón Q (opcional)", min_value=0.0, step=0.01, format="%.4f", key=f"fc_tgal_{base}")
                    idp_manual = i3.number_input("Monto total de IDP Q", min_value=0.0, step=1.0, format="%.2f", value=idp_doc_val, key=f"fc_idpm_{base}")
                    monto_idp = float(idp_manual) if idp_manual > 0 else round(float(galones_idp) * float(tasa_gal_idp), 2)
                    idx_cidp = lista_cuentas_debe.index(cuenta_debe) if cuenta_debe in lista_cuentas_debe else 0
                    csig = hashlib.md5(cuenta_debe.encode()).hexdigest()[:6]
                    cuenta_idp = st.selectbox("Cuenta contable de cargo del IDP", lista_cuentas_debe, index=idx_cidp, key=f"fc_cidp_{base}_{csig}")
                    st.caption(f"IDP registrado: Q {monto_idp:,.2f}. El IDP no forma parte de la base del IVA ni genera crédito fiscal; se registra como costo/gasto en la cuenta elegida.")
                    if monto_idp >= total_ingresado > 0:
                        st.error("El IDP no puede ser igual o mayor al total facturado.")
                        monto_idp = 0.0

            base_con_iva = max(total_ingresado - monto_idp, 0.0)
            if es_no_fiscal or es_pequeno_prov:
                subtotal = round(base_con_iva, 2)
                iva = 0.0
            else:
                iva_doc = pre_datos.get("iva_doc")
                if iva_doc is not None and abs(total_ingresado - float(pre_datos.get("total", 0.0) or 0.0)) < 0.01:
                    iva = round(float(iva_doc), 2)
                    subtotal = round(base_con_iva - iva, 2)
                else:
                    subtotal = round(base_con_iva / 1.12, 2)
                    iva = round(base_con_iva - subtotal, 2)

            costos_lineas = []
            prorratear_ok = True
            idp_a_inventario = bool(es_inventario and monto_idp > 0 and str(cuenta_idp).startswith("1.1.04"))
            base_inventario = round(subtotal + (monto_idp if idp_a_inventario else 0.0), 2)
            if es_inventario and lineas:
                costos_lineas = repartir_costos([l["total"] for l in lineas], base_inventario)
                suma_lineas = round(sum(l["total"] for l in lineas), 2)
                st.markdown("**Costo que ingresará al Kárdex (sin IVA):**")
                df_costos = pd.DataFrame([{
                    "Producto": l["label"], "Cantidad": l["cant"], "Total línea (Q)": l["total"],
                    "Costo Kárdex (Q)": cst, "Costo unitario (Q)": round(cst / l["cant"], 4) if l["cant"] > 0 else 0.0
                } for l, cst in zip(lineas, costos_lineas)])
                st.dataframe(df_costos, use_container_width=True)
                if len(lineas) > 1 and any(l["total"] <= 0 for l in lineas):
                    st.error("Con más de una línea, cada línea debe tener su total (> 0) para repartir el costo correctamente.")
                    prorratear_ok = False
                elif suma_lineas > 0 and abs(suma_lineas - base_con_iva) > 0.05:
                    st.warning(f"Las líneas suman Q {suma_lineas:,.2f} y la factura (sin IDP) es Q {base_con_iva:,.2f}. Diferencia: Q {abs(suma_lineas - base_con_iva):,.2f}.")
                    prorratear_ok = st.checkbox("Prorratear la diferencia entre las líneas (confirmo)", value=False, key=f"fc_prorr_{base}")

            aplica_isr = False
            aplica_iva = False
            tipo_isr = "No Aplica"
            tipo_iva = "No Aplica / No es Agente Retenedor"

            if es_no_fiscal:
                st.info(f"Comprobante No Fiscal: Monto Q{total_ingresado:,.2f} (Sin Crédito Fiscal IVA ni retenciones).")
            else:
                sobre_limite = subtotal >= LIMITE_RETENCION_ISR
                r1, r2 = st.columns(2)
                aplica_isr = r1.checkbox("Practicar Retención ISR", value=sobre_limite, key=f"fc_chkisr_{base}_{int(sobre_limite)}")
                tipo_isr = r1.selectbox("Tasa ISR", ["5% General", "7% Excedente (Sobre Q30k)", "10% Servicios Técnicos/Honorarios", "No Aplica"],
                                        index=0 if sobre_limite else 3, key=f"fc_tisr_{base}_{int(sobre_limite)}")

                aplica_iva = r2.checkbox("Practicar Retención IVA", value=False, key=f"fc_chkiva_{base}")
                tipo_iva = r2.selectbox("Tasa IVA", ["No Aplica / No es Agente Retenedor", "15% Retención IVA (Decreto 20-2006)", "25% Exportadores", "100% Retención Total IVA"], key=f"fc_tiva_{base}")

            ret = calcular_retenciones(total_ingresado, subtotal, iva, aplica_isr, tipo_isr, aplica_iva, tipo_iva)
            t_isr, m_isr, t_iva, m_iva, liq = ret["t_isr"], ret["m_isr"], ret["t_iva"], ret["m_iva"], ret["liq"]

            if not es_no_fiscal:
                txt_idp = f" | IDP: Q{monto_idp:,.2f}" if monto_idp > 0 else ""
                st.info(f"Subtotal: Q{subtotal:,.2f} | IVA: Q{iva:,.2f}{txt_idp} | **Total:** Q{total_ingresado:,.2f} | Ret. ISR: Q{m_isr:,.2f} | Ret. IVA: Q{m_iva:,.2f} | **Líquido a Pagar:** Q{liq:,.2f}")

            asiento_prev = [{"Cuenta": cuenta_debe, "DEBE": f"Q {subtotal:,.2f}", "HABER": "Q 0.00"}]
            if iva > 0:
                asiento_prev.append({"Cuenta": "1.1.03.01 - IVA por Cobrar (Crédito Fiscal)", "DEBE": f"Q {iva:,.2f}", "HABER": "Q 0.00"})
            if monto_idp > 0:
                asiento_prev.append({"Cuenta": f"{cuenta_idp} (IDP)", "DEBE": f"Q {monto_idp:,.2f}", "HABER": "Q 0.00"})
            if m_isr > 0:
                asiento_prev.append({"Cuenta": "2.1.03.01 - Retenciones ISR por Pagar", "DEBE": "Q 0.00", "HABER": f"Q {m_isr:,.2f}"})
            if m_iva > 0:
                asiento_prev.append({"Cuenta": "2.1.03.02 - Retenciones IVA por Pagar", "DEBE": "Q 0.00", "HABER": f"Q {m_iva:,.2f}"})
            asiento_prev.append({"Cuenta": cuenta_haber, "DEBE": "Q 0.00", "HABER": f"Q {liq:,.2f}"})
            st.table(pd.DataFrame(asiento_prev))

            permitir_dup = True
            if num_fac.strip():
                try:
                    conn = get_db_connection()
                    cdup = conn.cursor()
                    cdup.execute("SELECT COUNT(*) FROM facturas WHERE empresa_id = %s AND tipo = 'COMPRA' AND numero_factura = %s AND COALESCE(serie, '') = %s",
                                 (str(selected_emp_id), num_fac.strip(), serie.strip()))
                    n_dup = cdup.fetchone()[0]
                    conn.close()
                except Exception:
                    n_dup = 0
                if n_dup > 0:
                    st.warning(f"⚠️ Ya existe una compra registrada con el documento {num_fac.strip()} (serie '{serie.strip()}') en esta empresa.")
                    permitir_dup = st.checkbox("Registrar de todos modos (duplicado)", value=False, key=f"fc_dup_{base}")

            if es_inventario and not lineas:
                st.warning("⚠️ No agregaste líneas de producto: la compra se asentará en Inventario pero NO se actualizarán las existencias del Kárdex.")

            if st.button("Guardar Factura y Asentar en Diario", type="primary", key="btn_save_c"):
                if not (num_fac.strip() and prov_nombre.strip() and prov_nit.strip() and total_ingresado > 0):
                    st.error("Completa todos los campos obligatorios y asegúrate de que el total sea mayor a 0.")
                elif not permitir_dup:
                    st.error("Documento duplicado: marca la casilla para registrarlo de todos modos.")
                elif es_inventario and lineas and not prorratear_ok:
                    st.error("Revisa las líneas de inventario: falta el total de alguna línea o confirmar el prorrateo de la diferencia.")
                else:
                    conn = None
                    try:
                        conn = get_db_connection()
                        c = conn.cursor()
                        now_str = datetime.now().isoformat()
                        fac_id = f"fac-c-{int(datetime.now().timestamp())}-{uuid.uuid4().hex[:6]}"
                        es_credito = (tipo_pago == "Crédito")
                        fp_desc = "Crédito" if es_credito else f"Contado ({metodo_det})"
                        con_columna_idp = bool(st.session_state.get("schema_idp"))
                        desc_fac = tipo_adquisicion if (con_columna_idp or monto_idp <= 0) else f"{tipo_adquisicion} | IDP Q{monto_idp:,.2f}"

                        cols_f = ["id", "empresa_id", "tipo", "numero_factura", "serie", "fecha", "tercero_nombre", "tercero_nit",
                                  "descripcion", "tipo_gasto_ingreso", "cuenta_nomenclatura", "cuenta_pago", "forma_pago",
                                  "subtotal", "iva", "total", "aplica_ret_isr", "tasa_ret_isr", "monto_ret_isr",
                                  "aplica_ret_iva", "tasa_ret_iva", "monto_ret_iva", "total_a_pagar_cobrar",
                                  "saldo_pendiente", "estado_pago", "created_by", "created_at"]
                        vals_f = [fac_id, str(selected_emp_id), "COMPRA", num_fac.strip(), serie.strip(), str(fecha_fac),
                                  prov_nombre.strip(), prov_nit.strip().upper(), desc_fac, "Gasto",
                                  cuenta_debe, cuenta_haber, fp_desc,
                                  float(subtotal), float(iva), float(total_ingresado),
                                  1 if m_isr > 0 else 0, float(t_isr), float(m_isr),
                                  1 if m_iva > 0 else 0, float(t_iva), float(m_iva), float(liq),
                                  float(liq if es_credito else 0.0), "PENDIENTE" if es_credito else "PAGADO",
                                  str(curr_u['username']), now_str]
                        agregar_columnas_extra(cols_f, vals_f, {"idp": float(monto_idp), "firma_electronica": firma_electronica.strip()})
                        c.execute(f"INSERT INTO facturas ({', '.join(cols_f)}) VALUES ({', '.join(['%s'] * len(cols_f))})", tuple(vals_f))

                        c.execute("SAVEPOINT sp_terc")
                        try:
                            c.execute("""
                                INSERT INTO terceros_corporativos (id, nit, nombre, tipo, direccion, telefono, email, created_at)
                                VALUES (%s, %s, %s, 'PROVEEDOR', 'Guatemala', '', '', %s)
                                ON CONFLICT (nit) DO UPDATE SET nombre = EXCLUDED.nombre,
                                    tipo = CASE WHEN terceros_corporativos.tipo = 'CLIENTE' THEN 'AMBOS' ELSE terceros_corporativos.tipo END
                            """, (f"terc-{int(datetime.now().timestamp())}-{uuid.uuid4().hex[:4]}", prov_nit.strip().upper(), prov_nombre.strip(), now_str))
                            c.execute("RELEASE SAVEPOINT sp_terc")
                        except Exception:
                            c.execute("ROLLBACK TO SAVEPOINT sp_terc")

                        n_lineas_guardadas = 0
                        if es_inventario and lineas:
                            costos_final = repartir_costos([l["total"] for l in lineas], base_inventario)
                            mov_c = mk_mov(selected_emp_id, fecha_fac, fac_id, num_fac.strip(), f"Compra {num_fac.strip()} - {prov_nombre.strip()}")
                            for lin, costo_lin in zip(lineas, costos_final):
                                aplicar_linea_kardex(c, lin["pid"], lin["cant"], costo_lin, mov=mov_c, tipo="ENTRADA")
                                insertar_item_factura(c, fac_id, selected_emp_id, lin, costo_lin, now_str)
                                n_lineas_guardadas += 1

                        cod_d, nom_d = cuenta_debe.split(" - ", 1) if " - " in cuenta_debe else (cuenta_debe, cuenta_debe)
                        cod_h, nom_h = cuenta_haber.split(" - ", 1) if " - " in cuenta_haber else (cuenta_haber, cuenta_haber)
                        cod_i, nom_i = cuenta_idp.split(" - ", 1) if " - " in cuenta_idp else (cuenta_idp, cuenta_idp)
                        registrar_partida_compra(c, selected_emp_id, fecha_fac, cod_d, nom_d, cod_h, nom_h,
                                                 subtotal, iva, m_isr, m_iva, liq, num_fac.strip(), prov_nombre.strip(), now_str,
                                                 idp=monto_idp, cod_idp=cod_i, nom_idp=nom_i)

                        conn.commit()
                        conn.close()
                        st.cache_data.clear()
                        st.session_state.c_nonce += 1
                        st.session_state.c_lineas = []
                        st.session_state.c_line_nonce += 1
                        st.session_state.pop("c_prod_sel", None)
                        st.session_state.c_flash = ("✅ Factura registrada y asentada en el Libro Diario"
                                                    + (f" · Kárdex actualizado ({n_lineas_guardadas} línea(s))" if n_lineas_guardadas else "")
                                                    + (f" · IDP Q{monto_idp:,.2f} registrado." if monto_idp > 0 else "."))
                        st.rerun()
                    except Exception as err:
                        try:
                            if conn:
                                conn.rollback()
                                conn.close()
                        except Exception:
                            pass
                        st.error(f"❌ Error al guardar la factura (no se guardó nada): {err}")

    with t_fc_hist:
        col_idp_sql = ', COALESCE(idp, 0) AS "IDP (Q)"' if st.session_state.get("schema_idp") else ""
        df_c_hist = pd.read_sql_query(f"""
            SELECT id, fecha AS "Fecha", serie AS "Serie", numero_factura AS "No. Factura",
                   tercero_nombre AS "Proveedor", subtotal AS "Base (Q)", iva AS "IVA (Q)"{col_idp_sql},
                   total AS "Total (Q)", monto_ret_isr AS "Ret. ISR (Q)", monto_ret_iva AS "Ret. IVA (Q)",
                   total_a_pagar_cobrar AS "Líquido (Q)",
                   forma_pago AS "Forma Pago", estado_pago AS "Estado"
            FROM facturas WHERE empresa_id = %s AND tipo = 'COMPRA'
            ORDER BY fecha DESC, created_at DESC
        """, get_engine(), params=(str(selected_emp_id),))

        if not df_c_hist.empty:
            st.dataframe(df_c_hist.drop(columns=["id"]), use_container_width=True)

            st.markdown("---")
            t_h_edit, t_h_kardex = st.tabs(["✏️ Editar compra", "📦 Ajustar Kárdex de una compra"])

            def _etq_compra(x):
                f_ = df_c_hist[df_c_hist['id'] == x].iloc[0]
                return f"{f_['Fecha']} · Fac {f_['No. Factura']} · {f_['Proveedor']} · Q{float(f_['Total (Q)']):,.2f}"

            with t_h_edit:
                if st.session_state.get("ce_flash"):
                    st.success(st.session_state.pop("ce_flash"))
                sel_edit = st.selectbox("Selecciona la compra a editar:", df_c_hist['id'].tolist(), format_func=_etq_compra, key="ce_sel")
                row_ce = leer_factura(sel_edit, selected_emp_id)
                if row_ce is None:
                    st.error("No se encontró la factura seleccionada.")
                else:
                    kx = str(sel_edit)
                    sub_old, iva_old, tot_old = num_seguro(row_ce.get("subtotal")), num_seguro(row_ce.get("iva")), num_seguro(row_ce.get("total"))
                    idp_old = num_seguro(row_ce.get("idp"))
                    t_isr_old, m_isr_old = num_seguro(row_ce.get("tasa_ret_isr")), num_seguro(row_ce.get("monto_ret_isr"))
                    t_iva_old, m_iva_old = num_seguro(row_ce.get("tasa_ret_iva")), num_seguro(row_ce.get("monto_ret_iva"))
                    liq_old, saldo_old = num_seguro(row_ce.get("total_a_pagar_cobrar")), num_seguro(row_ce.get("saldo_pendiente"))
                    estado_old = str(row_ce.get("estado_pago") or "")
                    num_old, prov_old = str(row_ce.get("numero_factura") or ""), str(row_ce.get("tercero_nombre") or "")

                    op_isr = ["No Aplica", "5% General", "7% Excedente (Sobre Q30k)", "10% Servicios Técnicos/Honorarios"]
                    op_iva = ["No Aplica / No es Agente Retenedor", "15% Retención IVA (Decreto 20-2006)", "25% Exportadores", "100% Retención Total IVA"]
                    idx_isr = 0
                    if m_isr_old > 0:
                        idx_isr = 3 if abs(t_isr_old - 0.10) < 1e-4 else (2 if abs(t_isr_old - 0.07) < 1e-4 else 1)
                    idx_iva = 0
                    if m_iva_old > 0:
                        idx_iva = 3 if t_iva_old >= 0.99 else (2 if abs(t_iva_old - 0.25) < 1e-4 else 1)

                    try:
                        f_ce = datetime.strptime(str(row_ce.get("fecha"))[:10], "%Y-%m-%d").date()
                    except Exception:
                        f_ce = hoy_gt()
                    e1, e2, e3 = st.columns(3)
                    ce_fecha = e1.date_input("Fecha de emisión", value=f_ce, key=f"ce_fec_{kx}")
                    ce_num = e2.text_input("Número factura / documento *", value=num_old, key=f"ce_num_{kx}")
                    ce_serie = e3.text_input("Serie", value=str(row_ce.get("serie") or ""), key=f"ce_ser_{kx}")
                    e4, e5 = st.columns(2)
                    ce_prov = e4.text_input("Proveedor *", value=prov_old, key=f"ce_prv_{kx}")
                    ce_nit = e5.text_input("NIT del proveedor *", value=str(row_ce.get("tercero_nit") or ""), key=f"ce_nit_{kx}")

                    cd_old, ch_old = str(row_ce.get("cuenta_nomenclatura") or ""), str(row_ce.get("cuenta_pago") or "")
                    lista_d = ([cd_old] if cd_old and cd_old not in lista_cuentas_debe else []) + lista_cuentas_debe
                    base_h = opciones_haber if opciones_haber else ["2.1.01.01 - Proveedores / Cuentas por Pagar"]
                    lista_h = ([ch_old] if ch_old and ch_old not in base_h else []) + base_h
                    e6, e7 = st.columns(2)
                    ce_cdebe = e6.selectbox("Cuenta de cargo / DEBE", lista_d, index=lista_d.index(cd_old) if cd_old in lista_d else 0, key=f"ce_cdebe_{kx}")
                    ce_chaber = e7.selectbox("Cuenta de abono / HABER", lista_h, index=lista_h.index(ch_old) if ch_old in lista_h else 0, key=f"ce_chaber_{kx}")

                    ce_tot = float(st.number_input("Total facturado Q *", min_value=0.0, step=50.0, format="%.2f", value=tot_old, key=f"ce_tot_{kx}"))
                    ce_sin_iva = st.checkbox("Sin IVA (Pequeño Contribuyente o documento no fiscal)", value=(iva_old == 0), key=f"ce_siniva_{kx}")

                    con_col_idp = bool(st.session_state.get("schema_idp"))
                    ce_idp, ce_cidp = 0.0, ce_cdebe
                    if con_col_idp:
                        if st.checkbox("⛽ La factura incluye IDP", value=idp_old > 0, key=f"ce_idpchk_{kx}"):
                            i1, i2 = st.columns(2)
                            ce_idp = float(i1.number_input("Monto de IDP Q", min_value=0.0, step=1.0, format="%.2f", value=idp_old, key=f"ce_idp_{kx}"))
                            ce_cidp = i2.selectbox("Cuenta contable del IDP", lista_d, index=lista_d.index(ce_cdebe) if ce_cdebe in lista_d else 0, key=f"ce_cidp_{kx}")
                    elif idp_old > 0:
                        st.caption(f"Esta factura tiene IDP de Q {idp_old:,.2f}.")
                    if ce_idp >= ce_tot > 0:
                        st.error("El IDP no puede ser igual o mayor al total facturado.")
                        ce_idp = 0.0

                    r1, r2 = st.columns(2)
                    ce_tisr = r1.selectbox("Retención ISR practicada", op_isr, index=idx_isr, key=f"ce_tisr_{kx}")
                    ce_tiva = r2.selectbox("Retención IVA practicada", op_iva, index=idx_iva, key=f"ce_tiva_{kx}")

                    base_ce = max(ce_tot - ce_idp, 0.0)
                    if abs(ce_tot - tot_old) < 0.005 and abs(ce_idp - idp_old) < 0.005 and ce_sin_iva == (iva_old == 0):
                        sub_ce, iva_ce = sub_old, iva_old
                    elif ce_sin_iva:
                        sub_ce, iva_ce = round(base_ce, 2), 0.0
                    else:
                        sub_ce = round(base_ce / 1.12, 2)
                        iva_ce = round(base_ce - sub_ce, 2)
                    ret_ce = calcular_retenciones(ce_tot, sub_ce, iva_ce, ce_tisr != "No Aplica", ce_tisr, "No Aplica" not in ce_tiva, ce_tiva)
                    liq_ce = ret_ce["liq"]
                    st.info(f"Subtotal: Q{sub_ce:,.2f} | IVA: Q{iva_ce:,.2f} | IDP: Q{ce_idp:,.2f} | **Total:** Q{ce_tot:,.2f} | Ret. ISR: Q{ret_ce['m_isr']:,.2f} | Ret. IVA: Q{ret_ce['m_iva']:,.2f} | **Líquido:** Q{liq_ce:,.2f}")
                    st.caption(f"Condición de pago (no editable): {row_ce.get('forma_pago')} · Estado: {estado_old} · Saldo pendiente actual: Q {saldo_old:,.2f}. Los pagos ya registrados se conservan.")

                    if st.button("💾 Guardar cambios de la compra", type="primary", key=f"ce_save_{kx}"):
                        if not (ce_num.strip() and ce_prov.strip() and ce_nit.strip()) or ce_tot <= 0:
                            st.error("Número, proveedor, NIT y un total mayor a 0 son obligatorios.")
                        else:
                            conn = None
                            try:
                                conn = get_db_connection()
                                c = conn.cursor()
                                now_ce = datetime.now().isoformat()
                                emp = str(selected_emp_id)

                                if estado_old == "PENDIENTE":
                                    pagado = max(round(liq_old - saldo_old, 2), 0.0)
                                    nuevo_saldo = round(max(liq_ce - pagado, 0.0), 2)
                                    nuevo_estado = "PENDIENTE" if nuevo_saldo > 0 else "PAGADO"
                                else:
                                    nuevo_saldo, nuevo_estado = saldo_old, estado_old

                                sets = ["fecha = %s", "numero_factura = %s", "serie = %s", "tercero_nombre = %s", "tercero_nit = %s",
                                        "subtotal = %s", "iva = %s", "total = %s",
                                        "aplica_ret_isr = %s", "tasa_ret_isr = %s", "monto_ret_isr = %s",
                                        "aplica_ret_iva = %s", "tasa_ret_iva = %s", "monto_ret_iva = %s",
                                        "total_a_pagar_cobrar = %s", "saldo_pendiente = %s", "estado_pago = %s",
                                        "cuenta_nomenclatura = %s", "cuenta_pago = %s"]
                                vals = [str(ce_fecha), ce_num.strip(), ce_serie.strip(), ce_prov.strip(), ce_nit.strip().upper(),
                                        float(sub_ce), float(iva_ce), float(ce_tot),
                                        1 if ret_ce["m_isr"] > 0 else 0, float(ret_ce["t_isr"]), float(ret_ce["m_isr"]),
                                        1 if ret_ce["m_iva"] > 0 else 0, float(ret_ce["t_iva"]), float(ret_ce["m_iva"]),
                                        float(liq_ce), float(nuevo_saldo), nuevo_estado, ce_cdebe, ce_chaber]
                                if con_col_idp:
                                    sets.append("idp = %s")
                                    vals.append(float(ce_idp))
                                c.execute(f"UPDATE facturas SET {', '.join(sets)} WHERE id = %s AND empresa_id = %s", tuple(vals + [sel_edit, emp]))

                                glosa_old = f"Factura Compra {num_old} de {prov_old}"
                                c.execute("SELECT MIN(partida_no) FROM libro_diario WHERE empresa_id = %s AND referencia_id = %s AND concepto IN (%s, %s)",
                                          (emp, num_old, glosa_old, f"{glosa_old} (IDP)"))
                                p_old = c.fetchone()[0]
                                c.execute("DELETE FROM libro_diario WHERE empresa_id = %s AND referencia_id = %s AND concepto IN (%s, %s)",
                                          (emp, num_old, glosa_old, f"{glosa_old} (IDP)"))
                                borradas = c.rowcount
                                cod_d, nom_d = ce_cdebe.split(" - ", 1) if " - " in ce_cdebe else (ce_cdebe, ce_cdebe)
                                cod_h, nom_h = ce_chaber.split(" - ", 1) if " - " in ce_chaber else (ce_chaber, ce_chaber)
                                cod_i, nom_i = ce_cidp.split(" - ", 1) if " - " in ce_cidp else (ce_cidp, ce_cidp)
                                registrar_partida_compra(c, selected_emp_id, ce_fecha, cod_d, nom_d, cod_h, nom_h, sub_ce, iva_ce,
                                                         ret_ce["m_isr"], ret_ce["m_iva"], liq_ce, ce_num.strip(), ce_prov.strip(), now_ce,
                                                         idp=ce_idp, cod_idp=cod_i, nom_idp=nom_i, partida_no=p_old)

                                if ce_num.strip() != num_old or ce_prov.strip() != prov_old:
                                    c.execute("UPDATE libro_diario SET referencia_id = %s, concepto = %s WHERE empresa_id = %s AND referencia_id = %s AND concepto = %s",
                                              (ce_num.strip(), f"Abono Factura {ce_num.strip()} a {ce_prov.strip()}", emp, num_old, f"Abono Factura {num_old} a {prov_old}"))

                                aviso_kardex = ""
                                if st.session_state.get("schema_items"):
                                    c.execute("SELECT id, producto_id, cantidad, costo_total FROM factura_items WHERE factura_id = %s AND empresa_id = %s", (sel_edit, emp))
                                    items_ce = c.fetchall()
                                    if items_ce:
                                        costos_old = [float(x[3] or 0) for x in items_ce]
                                        idp_en_inv = idp_old > 0 and abs(sum(costos_old) - (sub_old + idp_old)) < 0.02
                                        base_inv_new = round(sub_ce + (ce_idp if idp_en_inv else 0.0), 2)
                                        if abs(sum(costos_old) - base_inv_new) > 0.005:
                                            nuevos = repartir_costos(costos_old, base_inv_new)
                                            for (iid, pid_i, cant_i, co_i), co_new in zip(items_ce, nuevos):
                                                revertir_linea_kardex(c, pid_i, cant_i, co_i, mov=mk_mov(selected_emp_id, ce_fecha, sel_edit, ce_num.strip(), "Reajuste de costo por edición de compra"), tipo="AJUSTE COSTO (-)")
                                                aplicar_linea_kardex(c, pid_i, cant_i, co_new, mov=mk_mov(selected_emp_id, ce_fecha, sel_edit, ce_num.strip(), "Reajuste de costo por edición de compra"), tipo="AJUSTE COSTO (+)")
                                                c.execute("UPDATE factura_items SET costo_total = %s WHERE id = %s", (float(co_new), iid))
                                            aviso_kardex = " · Costo del Kárdex recalculado."
                                conn.commit()
                                conn.close()
                                st.cache_data.clear()
                                msg = "✅ Compra actualizada y asiento contable reemplazado" + aviso_kardex
                                if borradas == 0:
                                    msg += " · ⚠️ No se encontró el asiento anterior (compra creada con una versión previa): se generó una partida nueva; revisa el Libro Diario por si quedó duplicada."
                                st.session_state["ce_flash"] = msg
                                st.rerun()
                            except Exception as err:
                                try:
                                    if conn:
                                        conn.rollback()
                                        conn.close()
                                except Exception:
                                    pass
                                st.error(f"❌ No se pudo guardar (no se modificó nada): {err}")

            with t_h_kardex:
                if not st.session_state.get("schema_items"):
                    st.warning("Falta la tabla `factura_items` en la base de datos. Créala con el SQL que te indiqué y recarga la página.")
                else:
                    if st.session_state.get("aj_flash"):
                        st.success(st.session_state.pop("aj_flash"))
                    st.caption("Úsalo cuando olvidaste agregar una línea de producto al registrar una compra: la agregas aquí y se suma al Kárdex. "
                               "También puedes quitar líneas mal puestas. Solo se ajusta el Kárdex; el asiento contable no cambia.")
                    sel_aj = st.selectbox("Selecciona la compra:", df_c_hist['id'].tolist(), format_func=_etq_compra, key="aj_sel")
                    row_aj = leer_factura(sel_aj, selected_emp_id)
                    if row_aj is None:
                        st.error("No se encontró la factura seleccionada.")
                    else:
                        kxa = str(sel_aj)
                        sub_aj, idp_aj = num_seguro(row_aj.get("subtotal")), num_seguro(row_aj.get("idp"))
                        items_aj = leer_items_factura(sel_aj, selected_emp_id)

                        if items_aj.empty:
                            st.info("Esta compra no tiene líneas de Kárdex registradas. Las compras hechas antes de esta versión no guardaron sus líneas: agrega aquí solo los productos que NO ingresaron al Kárdex.")
                            idp_en_inv_aj = bool(idp_aj > 0 and st.checkbox("Incluir el IDP en el costo del inventario", value=False, key=f"aj_idpinv_{kxa}"))
                        else:
                            st.markdown("**Líneas registradas en esta compra:**")
                            st.dataframe(items_aj[["descripcion", "cantidad", "costo_total"]].rename(columns={"descripcion": "Producto", "cantidad": "Cantidad", "costo_total": "Costo Kárdex (Q)"}),
                                         use_container_width=True)
                            idp_en_inv_aj = bool(idp_aj > 0 and abs(float(items_aj["costo_total"].sum()) - (sub_aj + idp_aj)) < 0.02)

                        quitar_ids = []
                        if not items_aj.empty:
                            quitar_ids = st.multiselect("Quitar líneas de esta compra (se descuentan del Kárdex):", items_aj["id"].tolist(),
                                                        format_func=lambda x: f"{items_aj[items_aj['id']==x]['descripcion'].values[0]} · {float(items_aj[items_aj['id']==x]['cantidad'].values[0]):,.2f} u · Q{float(items_aj[items_aj['id']==x]['costo_total'].values[0]):,.2f}",
                                                        key=f"aj_quitar_{kxa}")

                        lineas_aj = ui_lineas_kardex("aj", "aj_lineas", "aj_line_nonce", "aj_prod_sel", leer_productos(), selected_emp_id)

                        base_inv_aj = round(sub_aj + (idp_aj if idp_en_inv_aj else 0.0), 2)
                        costo_conservado = round(float(items_aj[~items_aj["id"].isin(quitar_ids)]["costo_total"].sum()) if not items_aj.empty else 0.0, 2)
                        restante = round(base_inv_aj - costo_conservado, 2)
                        st.info(f"Base de la compra para Kárdex (sin IVA): Q {base_inv_aj:,.2f} · Ya asignada a líneas que se conservan: Q {costo_conservado:,.2f} · **Por asignar a líneas nuevas: Q {restante:,.2f}**")

                        aj_ok, aj_msg, costos_aj = True, "", []
                        if lineas_aj:
                            if restante <= 0.005:
                                aj_ok, aj_msg = False, "No queda costo por asignar en esta compra. Quita primero una línea existente para repartir su costo con las nuevas."
                            elif len(lineas_aj) > 1 and any(l["total"] <= 0 for l in lineas_aj):
                                aj_ok, aj_msg = False, "Con más de una línea nueva, cada una debe tener su total (> 0) para repartir el costo."
                            else:
                                costos_aj = repartir_costos([l["total"] for l in lineas_aj], restante)
                                st.markdown("**Costo que ingresará al Kárdex por las líneas nuevas:**")
                                st.dataframe(pd.DataFrame([{"Producto": l["label"], "Cantidad": l["cant"], "Costo Kárdex (Q)": cst,
                                                            "Costo unitario (Q)": round(cst / l["cant"], 4) if l["cant"] > 0 else 0.0}
                                                           for l, cst in zip(lineas_aj, costos_aj)]), use_container_width=True)
                            if not aj_ok:
                                st.error(aj_msg)

                        if st.button("✅ Aplicar ajuste al Kárdex", type="primary", key=f"aj_apply_{kxa}"):
                            if not quitar_ids and not lineas_aj:
                                st.warning("No hay cambios por aplicar: agrega una línea o selecciona líneas para quitar.")
                            elif lineas_aj and not aj_ok:
                                st.error(aj_msg)
                            else:
                                conn = None
                                try:
                                    conn = get_db_connection()
                                    c = conn.cursor()
                                    now_aj = datetime.now().isoformat()
                                    for iid in quitar_ids:
                                        fila_q = items_aj[items_aj["id"] == iid].iloc[0]
                                        revertir_linea_kardex(c, fila_q["producto_id"], fila_q["cantidad"], fila_q["costo_total"],
                                                  mov=mk_mov(selected_emp_id, hoy_gt(), sel_aj, str(row_aj.get("numero_factura") or ""), "Ajuste de Kárdex: línea quitada"), tipo="AJUSTE (-)")
                                        c.execute("DELETE FROM factura_items WHERE id = %s AND empresa_id = %s", (iid, str(selected_emp_id)))
                                    for lin, costo_lin in zip(lineas_aj, costos_aj):
                                        aplicar_linea_kardex(c, lin["pid"], lin["cant"], costo_lin,
                                                 mov=mk_mov(selected_emp_id, hoy_gt(), sel_aj, str(row_aj.get("numero_factura") or ""), "Ajuste de Kárdex: línea agregada"), tipo="AJUSTE (+)")
                                        insertar_item_factura(c, sel_aj, selected_emp_id, lin, costo_lin, now_aj)
                                    conn.commit()
                                    conn.close()
                                    st.cache_data.clear()
                                    st.session_state["aj_lineas"] = []
                                    st.session_state["aj_line_nonce"] = st.session_state.get("aj_line_nonce", 0) + 1
                                    st.session_state.pop("aj_prod_sel", None)
                                    st.session_state["aj_flash"] = f"✅ Kárdex ajustado: {len(lineas_aj)} línea(s) agregada(s) y {len(quitar_ids)} quitada(s)."
                                    st.rerun()
                                except Exception as err:
                                    try:
                                        if conn:
                                            conn.rollback()
                                            conn.close()
                                    except Exception:
                                        pass
                                    st.error(f"❌ No se pudo ajustar el Kárdex (no se modificó nada): {err}")

            if is_admin:
                with st.expander("🗑️ Eliminar Factura de Compra (Solo Administrador)"):
                    st.caption("Elimina la factura y su partida del Libro Diario. Si la compra se registró con líneas de inventario, también revierte las existencias del Kárdex.")
                    del_c_id = st.selectbox("Seleccionar factura a eliminar:", df_c_hist['id'].tolist(),
                                            format_func=lambda x: f"Fac {df_c_hist[df_c_hist['id']==x]['No. Factura'].values[0]} - {df_c_hist[df_c_hist['id']==x]['Proveedor'].values[0]}")
                    if st.button("Confirmar Eliminación Definitiva Compra", type="secondary"):
                        conn = get_db_connection()
                        c = conn.cursor()
                        c.execute("SELECT numero_factura, tercero_nombre FROM facturas WHERE id = %s AND empresa_id = %s", (del_c_id, str(selected_emp_id)))
                        row_f = c.fetchone()
                        if row_f:
                            glosa_c = f"Factura Compra {row_f[0]} de {row_f[1]}"
                            glosa_ab = f"Abono Factura {row_f[0]} a {row_f[1]}"
                            c.execute("DELETE FROM libro_diario WHERE empresa_id = %s AND referencia_id = %s AND concepto IN (%s, %s, %s)",
                                      (str(selected_emp_id), str(row_f[0]), glosa_c, f"{glosa_c} (IDP)", glosa_ab))
                        if st.session_state.get("schema_items"):
                            c.execute("SELECT producto_id, cantidad, costo_total FROM factura_items WHERE factura_id = %s AND empresa_id = %s", (del_c_id, str(selected_emp_id)))
                            for pid_i, cant_i, costo_i in c.fetchall():
                                revertir_linea_kardex(c, pid_i, cant_i, costo_i,
                                                      mov=mk_mov(selected_emp_id, hoy_gt(), del_c_id, (row_f[0] if row_f else ""), "Anulación de compra"), tipo="ANULA ENTRADA")
                            c.execute("DELETE FROM factura_items WHERE factura_id = %s AND empresa_id = %s", (del_c_id, str(selected_emp_id)))
                        c.execute("DELETE FROM facturas WHERE id = %s AND empresa_id = %s", (del_c_id, str(selected_emp_id)))
                        conn.commit()
                        conn.close()
                        st.cache_data.clear()
                        st.success("Compra y partida eliminadas.")
                        st.rerun()
        else:
            st.info("No hay facturas de compras registradas.")

# ==========================================
# 3. FACTURA DE VENTAS
# ==========================================
elif selected_menu in ["📈 Factura de Ventas", "📈 Facturación de Ventas"]:
    if not selected_emp_id: st.stop()
    st.title(f"📈 Facturación de Ventas Emitidas — {selected_empresa_info[1]}")

    for k_v, d_v in (("v_nonce", 0), ("v_lineas", []), ("v_line_nonce", 0)):
        if k_v not in st.session_state:
            st.session_state[k_v] = d_v

    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT codigo, nombre FROM nomenclatura WHERE empresa_id = %s AND tipo = 'Ingreso' ORDER BY codigo", (str(selected_emp_id),))
    cuentas_ing = c.fetchall()
    c.execute("SELECT codigo, nombre FROM nomenclatura WHERE empresa_id = %s AND (tipo = 'Activo' OR tipo = 'Pasivo') ORDER BY codigo", (str(selected_emp_id),))
    cuentas_cobro = c.fetchall()
    conn.close()

    cli_corp_df = cargar_terceros(("CLIENTE", "AMBOS"))
    cli_corp = list(zip(cli_corp_df["nit"], cli_corp_df["nombre"])) if not cli_corp_df.empty else []

    opciones_haber = [f"{r[0]} - {r[1]}" for r in cuentas_ing]
    opciones_debe = [f"{r[0]} - {r[1]}" for r in cuentas_cobro]
    productos_v = leer_productos()

    t_emitir, t_historial, t_conciliar_v = st.tabs([
        "➕ Emitir Factura de Venta",
        "📋 Modificar / Corregir Factura",
        "🔄 Conciliar Inventario / Costo de Ventas"
    ])

    with t_emitir:
        if st.session_state.get("v_flash"):
            st.success(st.session_state.pop("v_flash"))

        modo_ingreso_v = st.radio("Método de Ingreso de Venta:", ["✍️ Ingreso Manual", "📄 Carga Inteligente PDF (FEL SAT)"], horizontal=True, key="modo_v_rad")

        pre_v = {}
        sig_v = "manual"
        if modo_ingreso_v == "📄 Carga Inteligente PDF (FEL SAT)":
            pre_v, sig_v = cargar_dte_ui("Sube la Factura FEL de Venta (PDF o XML):", "pdf_venta_sat")
        base_v = f"{st.session_state.v_nonce}_{sig_v}"

        SENT_CLI = "-- Ingresar Manualmente / Usar PDF --"
        dict_clis = {f"{r[1]} (NIT: {r[0]})": (r[1], r[0]) for r in cli_corp}
        cli_sel = st.selectbox("Seleccionar Cliente Corporativo (Opcional):", [SENT_CLI] + list(dict_clis.keys()), key=f"sel_cli_{base_v}")
        csig = hashlib.md5(cli_sel.encode()).hexdigest()[:6]

        val_nom_def = dict_clis[cli_sel][0] if cli_sel != SENT_CLI else (pre_v.get("receptor_nombre") or "CONSUMIDOR FINAL")
        val_nit_def = dict_clis[cli_sel][1] if cli_sel != SENT_CLI else (pre_v.get("receptor_nit") or "CF")

        c1, c2, c3 = st.columns(3)
        num_fac = c1.text_input("Número Factura / DTE Emitido *", value=pre_v.get("numero_dte", ""), key=f"fv_num_{base_v}")
        serie = c2.text_input("Serie", value=pre_v.get("serie", ""), key=f"fv_ser_{base_v}")
        fecha_fac = c3.date_input("Fecha de Emisión", value=pre_v.get("fecha") or hoy_gt(), key=f"fv_fec_{base_v}")
        firma_v = st.text_input("Firma electrónica (FEL)", value=pre_v.get("firma_electronica", ""), key=f"fv_firma_{base_v}")

        c4, c5 = st.columns(2)
        cli_nombre = c4.text_input("Nombre / Razón Social del Cliente *", value=val_nom_def, key=f"fv_cli_nom_{base_v}_{csig}")
        cli_nit = c5.text_input("NIT del Cliente *", value=val_nit_def, key=f"fv_cli_nit_{base_v}_{csig}")

        st.markdown("---")
        tipo_op = st.radio("Tipo de operación:", ["🛍️ Bien (descarga del Kárdex)", "🛠️ Servicio"], horizontal=True, key="fv_tipoop")
        es_bien = tipo_op.startswith("🛍️")
        lineas_v = []
        if es_bien:
            lineas_v = ui_lineas_kardex("fv", "v_lineas", "v_line_nonce", "v_prod_sel", productos_v, selected_emp_id, modo="venta")

        st.markdown("---")
        c6, c7 = st.columns(2)
        forma_cobro_v = c6.selectbox("Tipo de Pago / Cobro:", [
            "Contado - Efectivo (Caja General)",
            "Contado - Transferencia / Depósito (Bancos)",
            "Contado - Tarjeta / POS (Tarjetas por Cobrar)",
            "Crédito (Cuentas por Cobrar - Clientes)"
        ], key="fv_fcobro")
        es_cred_v = forma_cobro_v.startswith("Crédito")
        if "Bancos" in forma_cobro_v:
            cod_dd = "1.1.01.02"
        elif "Tarjeta" in forma_cobro_v:
            cod_dd = "1.1.01.03"
        elif es_cred_v:
            cod_dd = "1.1.02.01"
        else:
            cod_dd = "1.1.01.01"
        lista_debe_v = opciones_debe if opciones_debe else ["1.1.01.01 - Caja General (Efectivo)"]
        idx_d = next((i for i, x in enumerate(lista_debe_v) if cod_dd in x), 0)

        comprobante_credito = ""
        if es_cred_v:
            cuenta_debe_cobro = lista_debe_v[idx_d] if cod_dd in lista_debe_v[idx_d] else "1.1.02.01 - Clientes / Cuentas por Cobrar"
            c6.info(f"Se enviará a Cuentas por Cobrar: {cuenta_debe_cobro}")
            comprobante_credito = st.text_input("Comprobante / referencia de crédito", key=f"fv_comp_{base_v}",
                                                help="Número de comprobante, orden de compra o referencia del crédito otorgado al cliente.")
        else:
            cuenta_debe_cobro = c6.selectbox("Cuenta de Cobro / DEBE (Destino) *", lista_debe_v, index=idx_d, key=f"fv_cdebe_{cod_dd}")

        idx_haber_def = 0
        if es_bien:
            idx_haber_def = next((i for i, x in enumerate(opciones_haber) if "4.1.01.01" in x), 0)
        else:
            for idx, item in enumerate(opciones_haber):
                if "4.1.01.03" in item or "Transporte" in item:
                    idx_haber_def = idx
                    break
                elif "4.1.01.01" in item:
                    idx_haber_def = idx
        cuenta_haber_ingreso = c7.selectbox("Cuenta de Ingreso / HABER *", opciones_haber if opciones_haber else ["4.1.01.03 - Servicios de Transporte y Fletes"],
                                            index=idx_haber_def, key=f"fv_chaber_{int(es_bien)}")

        val_total_v = float(pre_v.get("total", 0.0) or 300.0)
        monto_total_fac = st.number_input("Monto Total Factura (Q) *", min_value=0.0, step=50.0, format="%.2f", value=val_total_v, key=f"fv_tot_{base_v}")

        es_pequeno = st.checkbox("¿Régimen Pequeño Contribuyente? (No genera débito fiscal IVA)", value=pre_v.get("es_pequeno", True), key=f"fv_espeq_{base_v}")

        r1, r2 = st.columns(2)
        aplica_isr = r1.checkbox("Cliente practicó Retención de ISR", value=False, key=f"fv_chkisr_{base_v}")
        tipo_isr = r1.selectbox("Tasa ISR Retenida", ["No Aplica", "5% General", "7% Excedente (Sobre Q30k)"], key=f"fv_tisr_{base_v}")
        aplica_iva = r2.checkbox("Cliente practicó Retención de IVA", value=False, key=f"fv_chkiva_{base_v}")
        tipo_iva = r2.selectbox("Tasa IVA Retenida", ["No Aplica / No es Agente Retenedor", "15% Retención IVA (Decreto 20-2006)", "100% Retención Total IVA"], key=f"fv_tiva_{base_v}")

        tot_v = float(monto_total_fac)
        if es_pequeno:
            sub_v = tot_v
            iva_v = 0.0
        else:
            sub_v = round(tot_v / 1.12, 2)
            iva_v = round(tot_v - sub_v, 2)

        t_isr_c, m_isr_c = (0.0, 0.0)
        if aplica_isr and sub_v >= LIMITE_RETENCION_ISR and tipo_isr != "No Aplica":
            t_isr_c, m_isr_c = calc_isr(sub_v, tipo_isr)
        t_iva_c, m_iva_c = (0.0, 0.0)
        if aplica_iva and "No Aplica" not in tipo_iva:
            t_iva_c, m_iva_c = calc_iva_retenido(iva_v, tipo_iva)
        t_isr_v, m_isr_v, t_iva_v, m_iva_v = t_isr_c, m_isr_c, t_iva_c, m_iva_c

        const_num, const_fecha = "", ""
        if aplica_isr or aplica_iva:
            st.markdown("**🧾 Constancia de retención practicada por el cliente**")
            k1, k2, k3, k4 = st.columns(4)
            const_num = k1.text_input("No. de constancia", key=f"fv_cnum_{base_v}").strip()
            const_fecha = str(k2.date_input("Fecha de constancia", value=fecha_fac, key=f"fv_cfec_{base_v}"))
            if aplica_isr:
                m_isr_v = float(k3.number_input("Monto ISR retenido Q", min_value=0.0, step=1.0, format="%.2f", value=float(m_isr_c), key=f"fv_cisr_{base_v}_{m_isr_c}"))
                t_isr_v = t_isr_c if abs(m_isr_v - m_isr_c) < 0.005 else (round(m_isr_v / sub_v, 4) if sub_v > 0 else 0.0)
            if aplica_iva:
                m_iva_v = float(k4.number_input("Monto IVA retenido Q", min_value=0.0, step=1.0, format="%.2f", value=float(m_iva_c), key=f"fv_civa_{base_v}_{m_iva_c}"))
                t_iva_v = t_iva_c if abs(m_iva_v - m_iva_c) < 0.005 else (round(m_iva_v / iva_v, 4) if iva_v > 0 else 0.0)
            st.caption(f"Monto total de la constancia: Q {m_isr_v + m_iva_v:,.2f}")

        liq_v = round(tot_v - m_isr_v - m_iva_v, 2)

        costo_estimado = 0.0
        permitir_neg = False
        faltantes_stock = []
        if es_bien and lineas_v:
            costos_hist_compra = {}
            try:
                df_ch = pd.read_sql_query("""
                    SELECT fi.producto_id, SUM(fi.cantidad) AS cant, SUM(fi.costo_total) AS cst
                    FROM factura_items fi JOIN facturas f ON f.id = fi.factura_id
                    WHERE fi.empresa_id = %s AND f.tipo = 'COMPRA'
                    GROUP BY fi.producto_id
                """, get_engine(), params=(str(selected_emp_id),))
                for _, rch in df_ch.iterrows():
                    if float(rch["cant"] or 0) > 0:
                        costos_hist_compra[str(rch["producto_id"])] = round(float(rch["cst"] or 0) / float(rch["cant"]), 4)
            except Exception:
                pass

            mapa_prod = {}
            for _, r in productos_v.iterrows():
                pid_r = str(r['id'])
                co_r = num_seguro(r['costo_promedio'])
                if co_r <= 0:
                    co_r = costos_hist_compra.get(pid_r, 0.0)
                mapa_prod[pid_r] = (num_seguro(r['existencia']), co_r)

            requerido = {}
            filas_costo = []
            for lin in lineas_v:
                requerido[str(lin["pid"])] = requerido.get(str(lin["pid"]), 0.0) + lin["cant"]
                ex_l, co_l = mapa_prod.get(str(lin["pid"]), (0.0, 0.0))
                costo_estimado += lin["cant"] * co_l
                filas_costo.append({"Artículo": lin["label"], "Cantidad": lin["cant"], "Existencia": ex_l,
                                    "Costo promedio (Q)": co_l, "Costo de venta (Q)": round(lin["cant"] * co_l, 2)})
            costo_estimado = round(costo_estimado, 2)
            st.markdown("**Costo de ventas (al costo promedio del Kárdex):**")
            st.dataframe(pd.DataFrame(filas_costo), use_container_width=True)
            if costo_estimado <= 0:
                st.warning("⚠️ El costo promedio de estos artículos está en Q 0.00. Si ya registraste facturas de compra, usa la pestaña **🔄 Conciliar Inventario / Costo de Ventas** para vincularlas.")
            faltantes_stock = [f"{lin['label']}: pides {requerido[str(lin['pid'])]:,.2f} y hay {mapa_prod.get(str(lin['pid']), (0.0, 0.0))[0]:,.2f}"
                               for lin in lineas_v if requerido[str(lin["pid"])] > mapa_prod.get(str(lin["pid"]), (0.0, 0.0))[0] + 1e-9]
            if faltantes_stock:
                st.warning("⚠️ Existencias insuficientes: " + " | ".join(sorted(set(faltantes_stock))))
                permitir_neg = st.checkbox("Permitir existencias negativas en el Kárdex", value=False, key=f"fv_neg_{base_v}")
        elif es_bien:
            st.warning("⚠️ Marcaste «Bien» pero no agregaste artículos: no se descargará el Kárdex ni se registrará costo de ventas.")

        st.markdown(f"**Base Imponible (Sin IVA):** Q {sub_v:,.2f} | **IVA Débito Fiscal:** Q {iva_v:,.2f} | **Total:** Q {tot_v:,.2f} | **Líquido a Recibir:** Q {liq_v:,.2f}")

        asiento_preview = [
            {"Cuenta": cuenta_debe_cobro, "DEBE": f"Q {liq_v:,.2f}", "HABER": "Q 0.00"},
            {"Cuenta": cuenta_haber_ingreso, "DEBE": "Q 0.00", "HABER": f"Q {sub_v:,.2f}"}
        ]
        if m_isr_v > 0:
            asiento_preview.append({"Cuenta": "1.1.03.02 - ISR Retenido por Acreditar", "DEBE": f"Q {m_isr_v:,.2f}", "HABER": "Q 0.00"})
        if m_iva_v > 0:
            asiento_preview.append({"Cuenta": "1.1.03.03 - Constancias Retención IVA", "DEBE": f"Q {m_iva_v:,.2f}", "HABER": "Q 0.00"})
        if iva_v > 0:
            asiento_preview.append({"Cuenta": "2.1.02.01 - IVA por Pagar (Débito Fiscal)", "DEBE": "Q 0.00", "HABER": f"Q {iva_v:,.2f}"})
        if costo_estimado > 0:
            asiento_preview.append({"Cuenta": "5.1.01.01 - Costo de Ventas", "DEBE": f"Q {costo_estimado:,.2f}", "HABER": "Q 0.00"})
            asiento_preview.append({"Cuenta": "1.1.04.01 - Inventario de Mercaderías", "DEBE": "Q 0.00", "HABER": f"Q {costo_estimado:,.2f}"})
        st.table(pd.DataFrame(asiento_preview))

        if st.button("Guardar Factura de Venta y Asentar", type="primary", key="btn_save_v"):
            hay_faltante = bool(es_bien and lineas_v and faltantes_stock and not permitir_neg)
            if not num_fac.strip() or not cli_nombre.strip() or not cli_nit.strip() or tot_v <= 0:
                st.error("⚠️ Completa los campos obligatorios: Número DTE, Cliente, NIT y Monto mayor a 0.")
            elif liq_v < 0:
                st.error("Las retenciones no pueden superar el total de la factura.")
            elif hay_faltante:
                st.error("Existencias insuficientes: ajusta las cantidades o marca «Permitir existencias negativas».")
            else:
                conn = None
                try:
                    conn = get_db_connection()
                    c = conn.cursor()
                    now_str = datetime.now().isoformat()
                    fac_id = f"fac-v-{int(datetime.now().timestamp())}-{uuid.uuid4().hex[:6]}"
                    num_s, cli_s = num_fac.strip(), cli_nombre.strip()

                    cols_f = ["id", "empresa_id", "tipo", "numero_factura", "serie", "fecha", "tercero_nombre", "tercero_nit",
                              "descripcion", "tipo_gasto_ingreso", "subtotal", "iva", "total",
                              "aplica_ret_isr", "tasa_ret_isr", "monto_ret_isr", "aplica_ret_iva", "tasa_ret_iva", "monto_ret_iva",
                              "total_a_pagar_cobrar", "saldo_pendiente", "estado_pago", "created_by", "created_at",
                              "cuenta_nomenclatura", "cuenta_pago", "forma_pago"]
                    vals_f = [fac_id, str(selected_emp_id), "VENTA", num_s, serie.strip(), str(fecha_fac), cli_s, cli_nit.strip().upper(),
                              "Venta de Bienes" if es_bien else "Venta / Transporte", "Ingreso",
                              float(sub_v), float(iva_v), float(tot_v),
                              1 if m_isr_v > 0 else 0, float(t_isr_v), float(m_isr_v),
                              1 if m_iva_v > 0 else 0, float(t_iva_v), float(m_iva_v),
                              float(liq_v), float(liq_v if es_cred_v else 0.0), "PENDIENTE" if es_cred_v else "PAGADO",
                              str(curr_u['username']), now_str,
                              str(cuenta_haber_ingreso), str(cuenta_debe_cobro), str(forma_cobro_v)]
                    agregar_columnas_extra(cols_f, vals_f, {
                        "firma_electronica": firma_v.strip(), "constancia_retencion": const_num, "constancia_fecha": const_fecha,
                        "constancia_monto": round(m_isr_v + m_iva_v, 2), "comprobante_credito": comprobante_credito.strip()})
                    c.execute(f"INSERT INTO facturas ({', '.join(cols_f)}) VALUES ({', '.join(['%s'] * len(cols_f))})", tuple(vals_f))

                    c.execute("SAVEPOINT sp_terc_v")
                    try:
                        c.execute("""
                            INSERT INTO terceros_corporativos (id, nit, nombre, tipo, direccion, telefono, email, created_at)
                            VALUES (%s, %s, %s, 'CLIENTE', 'Ciudad', '', '', %s)
                            ON CONFLICT (nit) DO UPDATE SET nombre = EXCLUDED.nombre
                        """, (f"terc-{int(datetime.now().timestamp())}-{uuid.uuid4().hex[:4]}", cli_nit.strip().upper(), cli_s, now_str))
                        c.execute("RELEASE SAVEPOINT sp_terc_v")
                    except Exception:
                        c.execute("ROLLBACK TO SAVEPOINT sp_terc_v")

                    registrar_partida_venta(c, selected_emp_id, fecha_fac, cuenta_debe_cobro, cuenta_haber_ingreso, sub_v, iva_v,
                                            m_isr_v, m_iva_v, liq_v, num_s, cli_s, now_str, const_num=const_num, const_fecha=const_fecha)

                    costo_real, n_art = 0.0, 0
                    if es_bien and lineas_v:
                        mov_v = mk_mov(selected_emp_id, fecha_fac, fac_id, num_s, f"Venta {num_s} - {cli_s}")
                        for lin in lineas_v:
                            costo_lin = aplicar_salida_kardex(c, lin["pid"], lin["cant"], mov_v, tipo="SALIDA", empresa_id=selected_emp_id)
                            costo_real += costo_lin
                            insertar_item_factura(c, fac_id, selected_emp_id, lin, costo_lin, now_str, precio_total=lin["total"])
                            n_art += 1
                        registrar_costo_venta(c, selected_emp_id, fecha_fac, num_s, cli_s, costo_real, now_str)

                    conn.commit()
                    conn.close()
                    st.cache_data.clear()
                    st.session_state.v_nonce += 1
                    st.session_state.v_lineas = []
                    st.session_state.v_line_nonce += 1
                    st.session_state.pop("v_prod_sel", None)
                    st.session_state.v_flash = ("✅ Venta guardada y asentada"
                                                + (f" · Kárdex descargado ({n_art} artículo(s)), costo de ventas Q{costo_real:,.2f}" if n_art else "")
                                                + (f" · Constancia {const_num} registrada" if const_num else "")
                                                + (" · Enviada a Cuentas por Cobrar." if es_cred_v else "."))
                    st.rerun()
                except Exception as err:
                    try:
                        if conn:
                            conn.rollback()
                            conn.close()
                    except Exception:
                        pass
                    st.error(f"❌ Error al guardar en base de datos (no se guardó nada): {err}")

    with t_historial:
        fc_v = st.session_state.get("fact_cols", set())
        extra_sel = ", " + ", ".join(f"{col} AS {al}" if col in fc_v else f"NULL AS {al}"
                                     for col, al in (("constancia_retencion", "_cnum"), ("constancia_fecha", "_cfec"),
                                                     ("comprobante_credito", "_comp"), ("firma_electronica", "_firma")))
        df_ventas = pd.read_sql_query(f"""
            SELECT id, fecha AS "Fecha", serie AS "Serie", numero_factura AS "No. DTE",
                   tercero_nombre AS "Cliente", tercero_nit AS "NIT", subtotal AS "Base (Q)", iva AS "IVA (Q)",
                   total AS "Total (Q)", total_a_pagar_cobrar AS "Líquido (Q)",
                   cuenta_nomenclatura AS "Cuenta Ingreso", cuenta_pago AS "Cuenta Cobro",
                   forma_pago AS "Tipo Pago", estado_pago AS "Estado",
                   aplica_ret_isr AS _aisr, tasa_ret_isr AS _tisr, monto_ret_isr AS _misr,
                   aplica_ret_iva AS _aiva, tasa_ret_iva AS _tiva, monto_ret_iva AS _miva,
                   saldo_pendiente AS _saldo{extra_sel}
            FROM facturas
            WHERE empresa_id = %s AND tipo = 'VENTA'
            ORDER BY fecha DESC, created_at DESC
        """, get_engine(), params=(str(selected_emp_id),))

        if not df_ventas.empty:
            st.dataframe(df_ventas.drop(columns=[x for x in df_ventas.columns if str(x).startswith("_")]), use_container_width=True)

            st.markdown("---")
            st.subheader("✏️ Modificar / Corregir Factura de Venta")
            if st.session_state.get("v_flash_ok"):
                st.success(st.session_state.pop("v_flash_ok"))
            if st.session_state.get("v_flash_warn"):
                st.warning(st.session_state.pop("v_flash_warn"))

            fac_edit_id = st.selectbox(
                "Selecciona la factura de venta a editar:",
                df_ventas['id'].tolist(),
                format_func=lambda x: f"DTE: {df_ventas[df_ventas['id']==x]['No. DTE'].values[0]} - {df_ventas[df_ventas['id']==x]['Cliente'].values[0]} (Fecha: {df_ventas[df_ventas['id']==x]['Fecha'].values[0]} - Q{float(df_ventas[df_ventas['id']==x]['Total (Q)'].values[0]):,.2f})",
                key="sel_fac_v_edit"
            )

            row_e = df_ventas[df_ventas['id'] == fac_edit_id].iloc[0]
            kx = str(fac_edit_id)
            num_old, cli_old = str(row_e['No. DTE']).strip(), str(row_e['Cliente']).strip()
            tot_old, iva_old, sub_old = num_seguro(row_e['Total (Q)']), num_seguro(row_e['IVA (Q)']), num_seguro(row_e['Base (Q)'])
            m_isr_old, m_iva_old = num_seguro(row_e['_misr']), num_seguro(row_e['_miva'])
            es_cred_old = str(row_e['Tipo Pago'] or "").startswith("Crédito")

            try:
                f_actual = datetime.strptime(str(row_e['Fecha'])[:10], "%Y-%m-%d").date()
            except Exception:
                f_actual = hoy_gt()
            ce1, ce2, ce3 = st.columns(3)
            edit_fecha = ce1.date_input("Fecha Correcta de Emisión *", value=f_actual, key=f"edit_v_fec_{kx}")
            edit_num = ce2.text_input("Número Factura / No. DTE *", value=num_old, key=f"edit_v_num_{kx}")
            edit_serie = ce3.text_input("Serie", value=str(row_e['Serie'] or ""), key=f"edit_v_ser_{kx}")

            ce4, ce5 = st.columns(2)
            edit_cli = ce4.text_input("Cliente *", value=cli_old, key=f"edit_v_cli_{kx}")
            edit_nit = ce5.text_input("NIT Cliente *", value=str(row_e['NIT']), key=f"edit_v_nit_{kx}")
            edit_firma = st.text_input("Firma electrónica (FEL)", value=txt_seguro(row_e['_firma']), key=f"edit_v_firma_{kx}")

            st.markdown("---")
            ce6, ce7 = st.columns(2)
            idx_e_debe = 0
            for i_d, it_d in enumerate(opciones_debe):
                if str(row_e['Cuenta Cobro']) in it_d:
                    idx_e_debe = i_d
                    break
            edit_cdebe = ce6.selectbox("Cuenta de Cobro / DEBE *", opciones_debe if opciones_debe else ["1.1.01.01 - Caja General (Efectivo)"], index=idx_e_debe, key=f"edit_v_cdebe_{kx}")

            idx_e_haber = 0
            for i_h, it_h in enumerate(opciones_haber):
                if str(row_e['Cuenta Ingreso']) in it_h:
                    idx_e_haber = i_h
                    break
            edit_chaber = ce7.selectbox("Cuenta de Ingreso / HABER *", opciones_haber if opciones_haber else ["4.1.01.03 - Servicios de Transporte y Fletes"], index=idx_e_haber, key=f"edit_v_chaber_{kx}")

            edit_tot = float(st.number_input("Monto Total Factura (Q) *", min_value=0.0, step=50.0, format="%.2f", value=tot_old, key=f"edit_v_tot_{kx}"))
            edit_es_peq = st.checkbox("¿Régimen Pequeño Contribuyente? (Sin IVA)", value=(iva_old == 0.0), key=f"edit_v_peq_{kx}")

            st.markdown("**🧾 Retenciones y constancia**")
            er1, er2, er3, er4 = st.columns(4)
            edit_m_isr = float(er1.number_input("ISR retenido Q", min_value=0.0, step=1.0, format="%.2f", value=m_isr_old, key=f"edit_v_misr_{kx}"))
            edit_m_iva = float(er2.number_input("IVA retenido Q", min_value=0.0, step=1.0, format="%.2f", value=m_iva_old, key=f"edit_v_miva_{kx}"))
            edit_cnum = er3.text_input("No. constancia", value=txt_seguro(row_e['_cnum']), key=f"edit_v_cnum_{kx}").strip()
            edit_cfec = er4.text_input("Fecha constancia (AAAA-MM-DD)", value=txt_seguro(row_e['_cfec'])[:10], key=f"edit_v_cfec_{kx}").strip()
            edit_comp = ""
            if es_cred_old:
                edit_comp = st.text_input("Comprobante / referencia de crédito", value=txt_seguro(row_e['_comp']), key=f"edit_v_comp_{kx}").strip()

            if abs(edit_tot - tot_old) < 0.005 and edit_es_peq == (iva_old == 0.0):
                sub_mod, iva_mod = sub_old, iva_old
            elif edit_es_peq:
                sub_mod, iva_mod = edit_tot, 0.0
            else:
                sub_mod = round(edit_tot / 1.12, 2)
                iva_mod = round(edit_tot - sub_mod, 2)
            t_isr_mod = round(edit_m_isr / sub_mod, 4) if sub_mod > 0 else 0.0
            t_iva_mod = round(edit_m_iva / iva_mod, 4) if iva_mod > 0 else 0.0
            liq_mod = round(edit_tot - edit_m_isr - edit_m_iva, 2)
            st.markdown(f"**Nuevo desglose:** Base: Q {sub_mod:,.2f} | IVA Débito: Q {iva_mod:,.2f} | Total: Q {edit_tot:,.2f} | Ret. ISR: Q {edit_m_isr:,.2f} | Ret. IVA: Q {edit_m_iva:,.2f} | **Líquido: Q {liq_mod:,.2f}**")

            if st.button("💾 Guardar Corrección de Factura de Venta", type="primary", key=f"ev_save_{kx}"):
                if not edit_num.strip() or not edit_cli.strip() or not edit_nit.strip() or edit_tot <= 0:
                    st.error("Completa los campos obligatorios.")
                elif liq_mod < 0:
                    st.error("Las retenciones no pueden superar el total de la factura.")
                else:
                    conn = None
                    try:
                        conn = get_db_connection()
                        c = conn.cursor()
                        now_mod = datetime.now().isoformat()
                        emp = str(selected_emp_id)
                        num_new, cli_new = edit_num.strip(), edit_cli.strip()

                        estado_old = str(row_e['Estado'] or "")
                        liq_old, saldo_old = num_seguro(row_e['Líquido (Q)']), num_seguro(row_e['_saldo'])
                        if estado_old == "PENDIENTE":
                            cobrado = max(round(liq_old - saldo_old, 2), 0.0)
                            nuevo_saldo = round(max(liq_mod - cobrado, 0.0), 2)
                            nuevo_estado = "PENDIENTE" if nuevo_saldo > 0 else "PAGADO"
                        else:
                            nuevo_saldo, nuevo_estado = saldo_old, estado_old

                        sets = ["fecha = %s", "numero_factura = %s", "serie = %s", "tercero_nombre = %s", "tercero_nit = %s",
                                "subtotal = %s", "iva = %s", "total = %s",
                                "aplica_ret_isr = %s", "tasa_ret_isr = %s", "monto_ret_isr = %s",
                                "aplica_ret_iva = %s", "tasa_ret_iva = %s", "monto_ret_iva = %s",
                                "total_a_pagar_cobrar = %s", "saldo_pendiente = %s", "estado_pago = %s",
                                "cuenta_nomenclatura = %s", "cuenta_pago = %s"]
                        vals = [str(edit_fecha), num_new, edit_serie.strip(), cli_new, edit_nit.strip().upper(),
                                float(sub_mod), float(iva_mod), float(edit_tot),
                                1 if edit_m_isr > 0 else 0, float(t_isr_mod), float(edit_m_isr),
                                1 if edit_m_iva > 0 else 0, float(t_iva_mod), float(edit_m_iva),
                                float(liq_mod), float(nuevo_saldo), nuevo_estado, edit_chaber, edit_cdebe]
                        for col_x, val_x in (("firma_electronica", edit_firma.strip()), ("constancia_retencion", edit_cnum), ("constancia_fecha", edit_cfec),
                                             ("constancia_monto", round(edit_m_isr + edit_m_iva, 2)),
                                             ("comprobante_credito", edit_comp if es_cred_old else txt_seguro(row_e['_comp']))):
                            if col_x in fc_v:
                                sets.append(f"{col_x} = %s")
                                vals.append(val_x)
                        c.execute(f"UPDATE facturas SET {', '.join(sets)} WHERE id = %s AND empresa_id = %s", tuple(vals + [fac_edit_id, emp]))

                        p_old, borradas = borrar_partida_venta(c, emp, num_old, cli_old)
                        registrar_partida_venta(c, emp, edit_fecha, edit_cdebe, edit_chaber, sub_mod, iva_mod, edit_m_isr, edit_m_iva, liq_mod,
                                                num_new, cli_new, now_mod, const_num=edit_cnum, const_fecha=edit_cfec, partida_no=p_old)

                        if num_new != num_old or cli_new != cli_old:
                            for g_old, g_new in ((f"Cobro Factura {num_old} de {cli_old}", f"Cobro Factura {num_new} de {cli_new}"),
                                                 (glosa_costo_venta(num_old, cli_old), glosa_costo_venta(num_new, cli_new))):
                                c.execute("UPDATE libro_diario SET referencia_id = %s, concepto = %s WHERE empresa_id = %s AND referencia_id = %s AND concepto = %s",
                                          (num_new, g_new, emp, num_old, g_old))
                            if st.session_state.get("schema_kardex"):
                                c.execute("UPDATE kardex_mov SET referencia = %s WHERE factura_id = %s AND empresa_id = %s", (num_new, fac_edit_id, emp))
                        conn.commit()
                        conn.close()
                        st.cache_data.clear()
                        if borradas == 0:
                            st.session_state["v_flash_warn"] = "No se encontró el asiento anterior de esta factura (posiblemente creada con una versión previa); se generó una partida nueva. Revisa el Libro Diario por si quedó duplicada."
                        st.session_state["v_flash_ok"] = "✅ Factura de venta y asiento contable actualizados con éxito."
                        st.rerun()
                    except Exception as err:
                        try:
                            if conn:
                                conn.rollback()
                                conn.close()
                        except Exception:
                            pass
                        st.error(f"Error al guardar corrección (no se modificó nada): {err}")

            if is_admin:
                st.markdown("---")
                with st.expander("🗑️ Eliminar Factura (Solo Administrador)"):
                    st.caption("Elimina la factura, su partida, los cobros y el costo de ventas del Libro Diario, y devuelve al Kárdex los artículos descargados.")
                    fac_eliminar = st.selectbox("Selecciona factura a eliminar:", df_ventas['id'].tolist(),
                                                format_func=lambda x: f"DTE: {df_ventas[df_ventas['id']==x]['No. DTE'].values[0]} - {df_ventas[df_ventas['id']==x]['Cliente'].values[0]}",
                                                key="sel_fac_v_del")
                    if st.button("Confirmar Eliminación Definitiva Venta", type="secondary"):
                        conn = None
                        try:
                            conn = get_db_connection()
                            c = conn.cursor()
                            emp = str(selected_emp_id)
                            c.execute("SELECT numero_factura, tercero_nombre FROM facturas WHERE id = %s AND empresa_id = %s", (fac_eliminar, emp))
                            row_del = c.fetchone()
                            if row_del:
                                num_d, cli_d = str(row_del[0]).strip(), str(row_del[1]).strip()
                                borrar_partida_venta(c, emp, num_d, cli_d)
                                c.execute("DELETE FROM libro_diario WHERE empresa_id = %s AND referencia_id = %s AND concepto IN (%s, %s)",
                                          (emp, num_d, glosa_costo_venta(num_d, cli_d), f"Cobro Factura {num_d} de {cli_d}"))
                                if st.session_state.get("schema_items"):
                                    c.execute("SELECT producto_id, cantidad, costo_total FROM factura_items WHERE factura_id = %s AND empresa_id = %s", (fac_eliminar, emp))
                                    for pid_i, cant_i, costo_i in c.fetchall():
                                        aplicar_linea_kardex(c, pid_i, cant_i, costo_i,
                                                             mov=mk_mov(emp, hoy_gt(), fac_eliminar, num_d, "Anulación de venta"), tipo="ANULA SALIDA")
                                    c.execute("DELETE FROM factura_items WHERE factura_id = %s AND empresa_id = %s", (fac_eliminar, emp))
                            c.execute("DELETE FROM facturas WHERE id = %s AND empresa_id = %s", (fac_eliminar, emp))
                            conn.commit()
                            conn.close()
                            st.cache_data.clear()
                            st.success("Factura y asientos eliminados exitosamente.")
                            st.rerun()
                        except Exception as err:
                            try:
                                if conn:
                                    conn.rollback()
                                    conn.close()
                            except Exception:
                                pass
                            st.error(f"No se pudo eliminar (no se modificó nada): {err}")
        else:
            st.info("No hay facturas de ventas registradas en esta empresa.")

    with t_conciliar_v:
        ui_conciliacion_inventario(selected_emp_id, pfx="vconc")

# ==========================================
# 4A. CONTROL DE BANCOS
# ==========================================
elif selected_menu == "🏦 Control de Bancos":
    if not selected_emp_id:
        st.stop()
    st.title(f"🏦 Control de Bancos y Movimientos — {selected_empresa_info[1]}")

    conn = get_db_connection()
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS cuentas_bancarias (
            id TEXT PRIMARY KEY,
            empresa_id TEXT NOT NULL,
            banco TEXT NOT NULL,
            numero_cuenta TEXT NOT NULL,
            tipo_cuenta TEXT NOT NULL,
            moneda TEXT DEFAULT 'GTQ',
            cuenta_contable TEXT DEFAULT '1.1.01.02 - Bancos',
            saldo_inicial NUMERIC DEFAULT 0,
            saldo_actual NUMERIC DEFAULT 0,
            created_at TEXT
        );
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS movimientos_bancarios (
            id TEXT PRIMARY KEY,
            empresa_id TEXT NOT NULL,
            cuenta_id TEXT NOT NULL,
            fecha TEXT NOT NULL,
            tipo TEXT NOT NULL,
            referencia TEXT,
            beneficiario TEXT,
            concepto TEXT,
            monto NUMERIC NOT NULL,
            cuenta_contrapartida TEXT,
            partida_no INTEGER,
            usuario TEXT,
            created_at TEXT
        );
    """)
    # Asegurar que existan todas las columnas si la tabla cuentas_bancarias ya existia antes
    for sql_col in (
        "ALTER TABLE cuentas_bancarias ADD COLUMN IF NOT EXISTS banco TEXT",
        "ALTER TABLE cuentas_bancarias ADD COLUMN IF NOT EXISTS numero_cuenta TEXT",
        "ALTER TABLE cuentas_bancarias ADD COLUMN IF NOT EXISTS tipo_cuenta TEXT DEFAULT 'Monetaria'",
        "ALTER TABLE cuentas_bancarias ADD COLUMN IF NOT EXISTS moneda TEXT DEFAULT 'GTQ'",
        "ALTER TABLE cuentas_bancarias ADD COLUMN IF NOT EXISTS cuenta_contable TEXT DEFAULT '1.1.01.02 - Bancos'",
        "ALTER TABLE cuentas_bancarias ADD COLUMN IF NOT EXISTS saldo_inicial NUMERIC DEFAULT 0",
        "ALTER TABLE cuentas_bancarias ADD COLUMN IF NOT EXISTS saldo_actual NUMERIC DEFAULT 0",
    ):
        try:
            c.execute(sql_col)
            conn.commit()
        except Exception:
            conn.rollback()

    # Si existe la columna antigua nombre_banco, copiarla hacia banco
    try:
        c.execute("UPDATE cuentas_bancarias SET banco = nombre_banco WHERE (banco IS NULL OR banco = '') AND nombre_banco IS NOT NULL")
        conn.commit()
    except Exception:
        conn.rollback()

    conn.commit()
    conn.close()

    emp_str = str(selected_emp_id)
    df_bancos = pd.read_sql_query(
        "SELECT id, banco, numero_cuenta, tipo_cuenta, moneda, cuenta_contable, saldo_inicial, saldo_actual FROM cuentas_bancarias WHERE empresa_id = %s ORDER BY banco, numero_cuenta",
        get_engine(), params=(emp_str,)
    )
    df_nom_b = pd.read_sql_query(
        "SELECT codigo, nombre FROM nomenclatura WHERE empresa_id = %s ORDER BY codigo",
        get_engine(), params=(emp_str,)
    )
    opciones_cta_b = [f"{r['codigo']} - {r['nombre']}" for _, r in df_nom_b.iterrows()] if not df_nom_b.empty else ["1.1.01.02 - Bancos"]
    opciones_banco_cont = [x for x in opciones_cta_b if x.startswith("1.1.01")] or opciones_cta_b

    if not df_bancos.empty:
        for col_m in ("saldo_inicial", "saldo_actual"):
            df_bancos[col_m] = pd.to_numeric(df_bancos[col_m], errors="coerce").fillna(0.0)
        st.metric("Saldo Total en Bancos", f"Q {df_bancos['saldo_actual'].sum():,.2f}")
        df_b_vista = df_bancos.drop(columns=["id"]).rename(columns={
            "banco": "Banco", "numero_cuenta": "No. Cuenta", "tipo_cuenta": "Tipo",
            "moneda": "Moneda", "cuenta_contable": "Cuenta Contable",
            "saldo_inicial": "Saldo Inicial (Q)", "saldo_actual": "Saldo Actual (Q)"
        })
        st.dataframe(df_b_vista, use_container_width=True)
    else:
        st.info("No hay cuentas bancarias registradas en esta empresa. Crea una en la pestaña '➕ Registrar Cuenta Bancaria'.")

    t_b_mov, t_b_hist, t_b_cta = st.tabs(["💸 Registrar Movimiento Bancario", "📜 Estado de Cuenta / Movimientos", "➕ Registrar Cuenta Bancaria"])

    with t_b_mov:
        if df_bancos.empty:
            st.warning("Registra primero una cuenta bancaria.")
        else:
            if st.session_state.get("b_flash"):
                st.success(st.session_state.pop("b_flash"))
            dict_bancos = {
                f"{r['banco']} — {r['numero_cuenta']} ({r['tipo_cuenta']}) · Saldo: Q {r['saldo_actual']:,.2f}": r['id']
                for _, r in df_bancos.iterrows()
            }
            with st.form("form_mov_bancario"):
                c1, c2, c3 = st.columns([2, 1, 1])
                sel_b_lbl = c1.selectbox("Cuenta Bancaria *:", list(dict_bancos.keys()))
                tipo_mov_b = c2.selectbox("Tipo de Movimiento *:", ["Depósito / Ingreso (+)", "Transferencia Recibida (+)", "Cheque Emitido (-)", "Transferencia Enviada (-)", "Nota de Débito / Comisión (-)", "Nota de Crédito / Intereses (+)"])
                fecha_mov_b = c3.date_input("Fecha *:", value=hoy_gt())

                c4, c5, c6 = st.columns(3)
                ref_mov_b = c4.text_input("No. Boleta / Cheque / Transferencia *")
                ben_mov_b = c5.text_input("Beneficiario / Depositante *")
                monto_mov_b = c6.number_input("Monto (Q) *:", min_value=0.01, step=50.0, format="%.2f")

                concepto_mov_b = st.text_input("Concepto / Descripción *")
                asentar_b = st.checkbox("Asentar automáticamente en el Libro Diario", value=True)
                cta_contra_b = st.selectbox("Cuenta Contrapartida (Libro Diario):", opciones_cta_b)

                if st.form_submit_button("💾 Guardar Movimiento Bancario", type="primary"):
                    if not ref_mov_b.strip() or not concepto_mov_b.strip() or monto_mov_b <= 0:
                        st.error("Referencia, concepto y monto mayor a 0 son obligatorios.")
                    else:
                        conn = None
                        try:
                            conn = get_db_connection()
                            c = conn.cursor()
                            cta_id = dict_bancos[sel_b_lbl]
                            row_b = df_bancos[df_bancos["id"] == cta_id].iloc[0]
                            es_entrada = "(+)" in tipo_mov_b
                            delta = float(monto_mov_b) if es_entrada else -float(monto_mov_b)
                            nuevo_saldo = round(float(row_b["saldo_actual"]) + delta, 2)
                            now_b = datetime.now().isoformat()

                            p_no_b = None
                            if asentar_b:
                                c.execute("SELECT COALESCE(MAX(partida_no), 0) + 1 FROM libro_diario WHERE empresa_id = %s", (emp_str,))
                                p_no_b = int(c.fetchone()[0])
                                cod_b, nom_b = row_b["cuenta_contable"].split(" - ", 1) if " - " in str(row_b["cuenta_contable"]) else ("1.1.01.02", "Bancos")
                                cod_cp, nom_cp = cta_contra_b.split(" - ", 1) if " - " in cta_contra_b else (cta_contra_b, cta_contra_b)
                                glosa_b = f"{tipo_mov_b.split(' (')[0]} {ref_mov_b.strip()} ({row_b['banco']} {row_b['numero_cuenta']}) - {concepto_mov_b.strip()}"
                                q_ld = "INSERT INTO libro_diario (empresa_id, partida_no, fecha, codigo_cuenta, nombre_cuenta, debe, haber, concepto, referencia_id, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                                if es_entrada:
                                    c.execute(q_ld, (emp_str, p_no_b, str(fecha_mov_b), cod_b, nom_b, float(monto_mov_b), 0.0, glosa_b, ref_mov_b.strip(), now_b))
                                    c.execute(q_ld, (emp_str, p_no_b, str(fecha_mov_b), cod_cp, nom_cp, 0.0, float(monto_mov_b), glosa_b, ref_mov_b.strip(), now_b))
                                else:
                                    c.execute(q_ld, (emp_str, p_no_b, str(fecha_mov_b), cod_cp, nom_cp, float(monto_mov_b), 0.0, glosa_b, ref_mov_b.strip(), now_b))
                                    c.execute(q_ld, (emp_str, p_no_b, str(fecha_mov_b), cod_b, nom_b, 0.0, float(monto_mov_b), glosa_b, ref_mov_b.strip(), now_b))

                            c.execute(
                                "INSERT INTO movimientos_bancarios (id, empresa_id, cuenta_id, fecha, tipo, referencia, beneficiario, concepto, monto, cuenta_contrapartida, partida_no, usuario, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                                (f"mb-{uuid.uuid4().hex[:12]}", emp_str, cta_id, str(fecha_mov_b), tipo_mov_b, ref_mov_b.strip(), ben_mov_b.strip(), concepto_mov_b.strip(), float(monto_mov_b), cta_contra_b, p_no_b, curr_u["username"], now_b)
                            )
                            c.execute("UPDATE cuentas_bancarias SET saldo_actual = %s WHERE id = %s AND empresa_id = %s", (nuevo_saldo, cta_id, emp_str))
                            conn.commit()
                            conn.close()
                            st.session_state["b_flash"] = f"✅ Movimiento registrado. Nuevo saldo en {row_b['banco']}: Q {nuevo_saldo:,.2f}" + (f" · Partida #{p_no_b} asentada." if p_no_b else ".")
                            st.rerun()
                        except Exception as err:
                            if conn:
                                try:
                                    conn.rollback(); conn.close()
                                except Exception:
                                    pass
                            st.error(f"❌ Error al registrar movimiento: {err}")

    with t_b_hist:
        if df_bancos.empty:
            st.info("Sin cuentas bancarias.")
        else:
            filtro_cta = st.selectbox("Filtrar por cuenta bancaria:", ["Todas"] + [f"{r['banco']} - {r['numero_cuenta']}" for _, r in df_bancos.iterrows()], key="b_hist_flt")
            q_mb = """
                SELECT m.fecha AS "Fecha", b.banco AS "Banco", b.numero_cuenta AS "Cuenta",
                       m.tipo AS "Tipo", m.referencia AS "Referencia", m.beneficiario AS "Beneficiario / Origen",
                       m.concepto AS "Concepto", m.monto AS "Monto (Q)", m.partida_no AS "Partida #"
                FROM movimientos_bancarios m
                JOIN cuentas_bancarias b ON b.id = m.cuenta_id
                WHERE m.empresa_id = %s
                ORDER BY m.fecha DESC, m.created_at DESC
            """
            df_mb = pd.read_sql_query(q_mb, get_engine(), params=(emp_str,))
            if filtro_cta != "Todas" and not df_mb.empty:
                b_nom, b_num = filtro_cta.split(" - ", 1)
                df_mb = df_mb[(df_mb["Banco"] == b_nom) & (df_mb["Cuenta"] == b_num)]
            if df_mb.empty:
                st.info("No hay movimientos bancarios registrados para este filtro.")
            else:
                st.dataframe(df_mb, use_container_width=True)
                buf_b = io.BytesIO()
                df_mb.to_excel(buf_b, index=False, engine="openpyxl")
                st.download_button("📥 Descargar Movimientos Bancarios en Excel (.xlsx)", buf_b.getvalue(), f"Movimientos_Bancos_{selected_empresa_info[2]}.xlsx")

    with t_b_cta:
        with st.form("form_nueva_cuenta_banco"):
            c1, c2, c3 = st.columns(3)
            b_nombre = c1.text_input("Nombre del Banco *", placeholder="Ej. Banco Industrial / Banrural / G&T")
            b_num = c2.text_input("Número de Cuenta *")
            b_tipo = c3.selectbox("Tipo de Cuenta:", ["Monetaria", "Ahorro", "Tarjeta Corporativa"])
            c4, c5 = st.columns(2)
            b_cta_cont = c4.selectbox("Cuenta Contable Asociada:", opciones_banco_cont)
            b_saldo_ini = c5.number_input("Saldo Inicial (Q):", min_value=0.0, step=100.0, format="%.2f")
            if st.form_submit_button("💾 Guardar Cuenta Bancaria", type="primary"):
                if b_nombre.strip() and b_num.strip():
                    conn = get_db_connection()
                    c = conn.cursor()
                    c.execute(
                        "INSERT INTO cuentas_bancarias (id, empresa_id, banco, numero_cuenta, tipo_cuenta, moneda, cuenta_contable, saldo_inicial, saldo_actual, created_at) VALUES (%s, %s, %s, %s, %s, 'GTQ', %s, %s, %s, %s)",
                        (f"cta-{uuid.uuid4().hex[:10]}", emp_str, b_nombre.strip(), b_num.strip(), b_tipo, b_cta_cont, float(b_saldo_ini), float(b_saldo_ini), datetime.now().isoformat())
                    )
                    conn.commit(); conn.close()
                    st.success("✅ Cuenta bancaria creada."); st.rerun()
                else:
                    st.error("Nombre del banco y número de cuenta son obligatorios.")

# ==========================================
# 4B. PARTIDAS CONTABLES (MANUALES)
# ==========================================
elif selected_menu == "✍️ Partidas Contables (Manuales)":
    if not selected_emp_id:
        st.stop()
    st.title(f"✍️ Registro de Partidas Contables — {selected_empresa_info[1]}")
    st.caption("Asienta partidas de diario manuales (ajustes, apertura, depreciaciones, planillas, reclasificaciones) con validación de partida doble.")

    emp_str = str(selected_emp_id)
    if "pm_lineas" not in st.session_state:
        st.session_state.pm_lineas = []
    if "pm_nonce" not in st.session_state:
        st.session_state.pm_nonce = 0

    df_nom_pm = pd.read_sql_query("SELECT codigo, nombre FROM nomenclatura WHERE empresa_id = %s ORDER BY codigo", get_engine(), params=(emp_str,))
    opciones_pm = [f"{r['codigo']} - {r['nombre']}" for _, r in df_nom_pm.iterrows()] if not df_nom_pm.empty else ["1.1.01.01 - Caja General (Efectivo)"]

    if st.session_state.get("pm_flash"):
        st.success(st.session_state.pop("pm_flash"))

    t_pm_crear, t_pm_ver = st.tabs(["➕ Crear Partida Contable", "📖 Consultar / Eliminar Partidas"])

    with t_pm_crear:
        c1, c2, c3 = st.columns([1.2, 1.5, 2.3])
        pm_fecha = c1.date_input("Fecha de la Partida *:", value=hoy_gt(), key="pm_fecha")
        pm_ref = c2.text_input("Documento / Referencia:", placeholder="Ej. AJ-001 / Planilla Ene", key="pm_ref")
        pm_glosa = c3.text_input("Concepto / Glosa General *:", placeholder="Ej. Registro de planilla quincenal", key="pm_glosa")

        st.markdown("---")
        st.markdown("**Agregar líneas al asiento:**")
        ln = st.session_state.pm_nonce
        a1, a2, a3, a4 = st.columns([3, 1.3, 1.3, 1])
        pm_cta = a1.selectbox("Cuenta Contable:", opciones_pm, key=f"pm_cta_{ln}")
        pm_debe = a2.number_input("DEBE (Q):", min_value=0.0, step=50.0, format="%.2f", key=f"pm_debe_{ln}")
        pm_haber = a3.number_input("HABER (Q):", min_value=0.0, step=50.0, format="%.2f", key=f"pm_haber_{ln}")
        a4.markdown("&nbsp;", unsafe_allow_html=True)
        if a4.button("➕ Agregar", key=f"pm_add_{ln}"):
            if pm_debe > 0 and pm_haber > 0:
                st.error("Una línea no puede tener monto en DEBE y HABER al mismo tiempo.")
            elif pm_debe <= 0 and pm_haber <= 0:
                st.error("Ingresa un monto mayor a 0 en DEBE o en HABER.")
            else:
                st.session_state.pm_lineas.append({
                    "cuenta": pm_cta,
                    "debe": round(float(pm_debe), 2),
                    "haber": round(float(pm_haber), 2)
                })
                st.session_state.pm_nonce += 1
                st.rerun()

        if st.session_state.pm_lineas:
            st.markdown("**Detalle de la partida en construcción:**")
            for idx_l, lin in enumerate(st.session_state.pm_lineas):
                r1, r2, r3, r4 = st.columns([3.5, 1.3, 1.3, 0.7])
                r1.write(f"{idx_l + 1}. {lin['cuenta']}")
                r2.write(f"Q {lin['debe']:,.2f}")
                r3.write(f"Q {lin['haber']:,.2f}")
                if r4.button("❌", key=f"pm_del_{idx_l}_{ln}"):
                    st.session_state.pm_lineas.pop(idx_l)
                    st.rerun()

            tot_debe = round(sum(x["debe"] for x in st.session_state.pm_lineas), 2)
            tot_haber = round(sum(x["haber"] for x in st.session_state.pm_lineas), 2)
            diff = round(tot_debe - tot_haber, 2)

            m1, m2, m3 = st.columns(3)
            m1.metric("Total DEBE", f"Q {tot_debe:,.2f}")
            m2.metric("Total HABER", f"Q {tot_haber:,.2f}")
            m3.metric("Diferencia", f"Q {diff:,.2f}", delta="Cuadrada ✅" if abs(diff) < 0.01 and tot_debe > 0 else "Descuadrada ⚠️")

            col_b1, col_b2 = st.columns([2, 1])
            if col_b1.button("💾 Asentar Partida en Libro Diario", type="primary", key="pm_save_btn"):
                if len(st.session_state.pm_lineas) < 2:
                    st.error("Una partida contable debe tener al menos 2 líneas.")
                elif not pm_glosa.strip():
                    st.error("Ingresa el concepto o glosa de la partida.")
                elif abs(diff) >= 0.01 or tot_debe <= 0:
                    st.error(f"La partida no cuadra (Diferencia: Q {diff:,.2f}).")
                else:
                    conn = None
                    try:
                        conn = get_db_connection()
                        c = conn.cursor()
                        c.execute("SELECT COALESCE(MAX(partida_no), 0) + 1 FROM libro_diario WHERE empresa_id = %s", (emp_str,))
                        p_no = int(c.fetchone()[0])
                        now_pm = datetime.now().isoformat()
                        ref_final = pm_ref.strip() if pm_ref.strip() else f"P-{p_no}"
                        q_ld = "INSERT INTO libro_diario (empresa_id, partida_no, fecha, codigo_cuenta, nombre_cuenta, debe, haber, concepto, referencia_id, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                        for lin in st.session_state.pm_lineas:
                            cod_c, nom_c = lin["cuenta"].split(" - ", 1) if " - " in lin["cuenta"] else (lin["cuenta"], lin["cuenta"])
                            c.execute(q_ld, (emp_str, p_no, str(pm_fecha), cod_c, nom_c, lin["debe"], lin["haber"], pm_glosa.strip(), ref_final, now_pm))
                        conn.commit()
                        conn.close()
                        st.session_state.pm_lineas = []
                        st.session_state.pm_nonce += 1
                        st.session_state["pm_flash"] = f"✅ Partida #{p_no} asentada correctamente por Q {tot_debe:,.2f}."
                        st.rerun()
                    except Exception as err:
                        if conn:
                            try:
                                conn.rollback(); conn.close()
                            except Exception:
                                pass
                        st.error(f"❌ Error al guardar partida: {err}")

            if col_b2.button("🗑️ Limpiar líneas", key="pm_clear_btn"):
                st.session_state.pm_lineas = []
                st.session_state.pm_nonce += 1
                st.rerun()
        else:
            st.info("Agrega las cuentas del DEBE y HABER para armar la partida.")

    with t_pm_ver:
        df_p_list = pd.read_sql_query("""
            SELECT partida_no AS "Partida #", fecha AS "Fecha", codigo_cuenta AS "Código",
                   nombre_cuenta AS "Cuenta", debe AS "Debe (Q)", haber AS "Haber (Q)",
                   concepto AS "Glosa", referencia_id AS "Referencia"
            FROM libro_diario WHERE empresa_id = %s
            ORDER BY partida_no DESC, id ASC
        """, get_engine(), params=(emp_str,))
        if df_p_list.empty:
            st.info("No hay partidas registradas.")
        else:
            st.dataframe(df_p_list, use_container_width=True)
            if is_admin:
                with st.expander("🗑️ Eliminar Partida del Libro Diario (Solo Administrador)"):
                    partidas_unicas = sorted(df_p_list["Partida #"].unique().tolist(), reverse=True)
                    p_del = st.selectbox("Selecciona el número de partida a eliminar:", partidas_unicas, key="pm_del_sel")
                    if st.button("Confirmar Eliminación de Partida", type="secondary", key="pm_del_confirm"):
                        conn = get_db_connection()
                        c = conn.cursor()
                        c.execute("DELETE FROM libro_diario WHERE empresa_id = %s AND partida_no = %s", (emp_str, int(p_del)))
                        conn.commit(); conn.close()
                        st.success(f"Partida #{p_del} eliminada."); st.rerun()
# ==========================================
# 5. DIRECTORIO TERCEROS
# ==========================================
elif selected_menu == "👥 Directorio Terceros (Clientes/Proveedores)":
    st.title("👥 Directorio Corporativo de Clientes y Proveedores")
    df_terc = pd.read_sql_query("SELECT nit, nombre, tipo, direccion, telefono, email FROM terceros_corporativos ORDER BY nombre", get_engine())
    if not df_terc.empty:
        df_terc = df_terc.rename(columns={
            'nit': 'NIT',
            'nombre': 'Nombre / Razón Social',
            'tipo': 'Tipo',
            'direccion': 'Dirección',
            'telefono': 'Teléfono',
            'email': 'Correo'
        })
        st.dataframe(df_terc, use_container_width=True)
    with st.expander("➕ Registrar Nuevo Cliente / Proveedor"):
        with st.form("f_terc"):
            c1, c2 = st.columns(2)
            tnit = c1.text_input("NIT *")
            tnom = c2.text_input("Nombre *")
            c3, c4 = st.columns(2)
            ttipo = c3.selectbox("Tipo:", ["CLIENTE", "PROVEEDOR", "AMBOS"])
            tdir = c4.text_input("Dirección:", value="Guatemala")
            if st.form_submit_button("Guardar en Directorio", type="primary"):
                if tnit.strip() and tnom.strip():
                    conn = get_db_connection(); c = conn.cursor()
                    c.execute("INSERT INTO terceros_corporativos VALUES (%s, %s, %s, %s, %s, '', '', %s) ON CONFLICT (nit) DO UPDATE SET nombre = EXCLUDED.nombre",
                              (f"terc-{int(datetime.now().timestamp())}", tnit.strip().upper(), tnom.strip(), ttipo, tdir.strip(), datetime.now().isoformat()))
                    conn.commit(); conn.close()
                    st.cache_data.clear()
                    st.success("Registrado."); st.rerun()

# ==========================================
# 6. CUENTAS POR PAGAR (CXP)
# ==========================================
elif selected_menu == "💳 Cuentas por Pagar (Proveedores)":
    if not selected_emp_id: st.stop()
    st.title(f"💳 Cuentas por Pagar — {selected_empresa_info[1]}")

    df_comp = pd.read_sql_query("""
        SELECT id, fecha, serie, numero_factura, tercero_nit, tercero_nombre, total, saldo_pendiente, estado_pago, forma_pago
        FROM facturas WHERE empresa_id = %s AND tipo = 'COMPRA'
        ORDER BY fecha ASC, created_at ASC
    """, get_engine(), params=(str(selected_emp_id),))
    for col_n in ("total", "saldo_pendiente"):
        df_comp[col_n] = pd.to_numeric(df_comp[col_n], errors="coerce").fillna(0.0)
    df_comp["nit_key"] = df_comp["tercero_nit"].apply(_limpiar_nit)
    df_pend = df_comp[df_comp["estado_pago"] == "PENDIENTE"].copy()

    prov_dir = listar_proveedores(selected_emp_id)
    saldo_por_nit = df_pend.groupby("nit_key")["saldo_pendiente"].sum().to_dict() if not df_pend.empty else {}

    opciones_prov = {"📋 Todos los proveedores": None}
    for _, r_pv in prov_dir.iterrows():
        s_pv = float(saldo_por_nit.get(r_pv["nit_key"], 0.0))
        opciones_prov[f"{r_pv['nombre']} (NIT: {r_pv['nit']}) — Saldo Q{s_pv:,.2f}"] = r_pv["nit_key"]

    t_cxp1, t_cxp2, t_cxp3, t_cxp4 = st.tabs(["📋 Pendientes de Pago", "📊 Resumen por Proveedor", "🏭 Proveedores Registrados", "🛠️ Regularizar"])

    with t_cxp1:
        sel_prov_lbl = st.selectbox("🏭 Proveedor:", list(opciones_prov.keys()), key="cxp_prov_filter")
        nit_sel = opciones_prov[sel_prov_lbl]
        df_vista = df_pend if nit_sel is None else df_pend[df_pend["nit_key"] == nit_sel]

        m1, m2 = st.columns(2)
        m1.metric("Facturas pendientes", len(df_vista))
        m2.metric("Saldo pendiente", f"Q {df_vista['saldo_pendiente'].sum():,.2f}")

        if df_vista.empty:
            st.success("✨ ¡Al día! No hay facturas de proveedores pendientes de pago.")
        else:
            df_cxp = df_vista.rename(columns={
                "fecha": "Fecha", "serie": "Serie", "numero_factura": "No. Factura", "tercero_nombre": "Proveedor",
                "tercero_nit": "NIT", "total": "Total (Q)", "saldo_pendiente": "Saldo Pendiente (Q)"
            })[["id", "Fecha", "Serie", "No. Factura", "Proveedor", "NIT", "Total (Q)", "Saldo Pendiente (Q)"]].reset_index(drop=True)
            st.dataframe(df_cxp.drop(columns=["id"]), use_container_width=True)

            with st.form("form_abono_cxp"):
                st.subheader("Registrar Pago o Abono a Proveedor")
                c1, c2, c3, c4 = st.columns(4)
                fac_sel_p = c1.selectbox("Factura a Cancelar:", df_cxp['id'].tolist(),
                                         format_func=lambda x: f"Fac {df_cxp[df_cxp['id']==x]['No. Factura'].values[0]} - {df_cxp[df_cxp['id']==x]['Proveedor'].values[0]} (Saldo: Q{df_cxp[df_cxp['id']==x]['Saldo Pendiente (Q)'].values[0]:,.2f})")
                monto_abono = c2.number_input("Monto a Abonar (Q):", min_value=0.01, step=50.0)
                cta_salida_abono = c3.selectbox("Forma de Pago:", ["1.1.01.02 - Bancos (Transferencia)", "1.1.01.01 - Caja General (Efectivo)"])
                fecha_pago = c4.date_input("Fecha de Pago:", value=hoy_gt())

                if st.form_submit_button("Aplicar Pago al Proveedor", type="primary"):
                    row_sel = df_cxp[df_cxp['id'] == fac_sel_p].iloc[0]
                    saldo_actual = float(row_sel['Saldo Pendiente (Q)'])
                    if monto_abono > saldo_actual + 0.001:
                        st.error("El abono no puede superar el saldo pendiente.")
                    else:
                        nuevo_saldo = round(saldo_actual - float(monto_abono), 2)
                        nuevo_estado = "PAGADO" if nuevo_saldo <= 0 else "PENDIENTE"
                        conn = None
                        try:
                            conn = get_db_connection()
                            c = conn.cursor()
                            c.execute("UPDATE facturas SET saldo_pendiente = %s, estado_pago = %s WHERE id = %s AND empresa_id = %s",
                                      (nuevo_saldo, nuevo_estado, fac_sel_p, str(selected_emp_id)))
                            c.execute("SELECT COALESCE(MAX(partida_no), 0) + 1 FROM libro_diario WHERE empresa_id = %s", (str(selected_emp_id),))
                            p_no = int(c.fetchone()[0])
                            glosa_ab = f"Abono Factura {row_sel['No. Factura']} a {row_sel['Proveedor']}"
                            cod_sal, nom_sal = cta_salida_abono.split(" - ", 1)
                            q_ld = "INSERT INTO libro_diario (empresa_id, partida_no, fecha, codigo_cuenta, nombre_cuenta, debe, haber, concepto, referencia_id, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                            c.execute(q_ld, (str(selected_emp_id), p_no, str(fecha_pago), "2.1.01.01", "Proveedores / Cuentas por Pagar", float(monto_abono), 0.0, glosa_ab, str(row_sel['No. Factura']), datetime.now().isoformat()))
                            c.execute(q_ld, (str(selected_emp_id), p_no, str(fecha_pago), str(cod_sal), str(nom_sal), 0.0, float(monto_abono), glosa_ab, str(row_sel['No. Factura']), datetime.now().isoformat()))
                            conn.commit(); conn.close()
                            st.success("Pago aplicado y saldos actualizados."); st.rerun()
                        except Exception as err:
                            try:
                                if conn:
                                    conn.rollback(); conn.close()
                            except Exception:
                                pass
                            st.error(f"❌ No se pudo aplicar el pago: {err}")

    with t_cxp2:
        if df_pend.empty:
            st.info("No hay saldos pendientes con proveedores.")
        else:
            df_res = (df_pend.groupby("nit_key")
                      .agg(Proveedor=("tercero_nombre", "first"), NIT=("tercero_nit", "first"),
                           Facturas=("id", "count"), Saldo=("saldo_pendiente", "sum"), Mas_antigua=("fecha", "min"))
                      .reset_index(drop=True)
                      .sort_values("Saldo", ascending=False))
            df_res = df_res.rename(columns={"Saldo": "Saldo Pendiente (Q)", "Mas_antigua": "Factura más antigua"})
            st.dataframe(df_res, use_container_width=True)
            st.metric("Total por pagar a proveedores", f"Q {df_res['Saldo Pendiente (Q)'].sum():,.2f}")

    with t_cxp3:
        buscar_prov = st.text_input("🔎 Buscar proveedor (nombre o NIT):", key="cxp_buscar_prov")
        if prov_dir.empty:
            st.info("Aún no hay proveedores registrados. Se agregan automáticamente al guardar una factura de compra o desde el Directorio de Terceros.")
        else:
            df_reg = prov_dir[["nit", "nombre", "nit_key"]].copy()
            if df_comp.empty:
                df_reg["Facturas"] = 0
                df_reg["Total comprado (Q)"] = 0.0
            else:
                comp_res = (df_comp.groupby("nit_key").agg(Facturas=("id", "count"), **{"Total comprado (Q)": ("total", "sum")}).reset_index())
                df_reg = df_reg.merge(comp_res, on="nit_key", how="left")
                df_reg["Facturas"] = df_reg["Facturas"].fillna(0).astype(int)
                df_reg["Total comprado (Q)"] = df_reg["Total comprado (Q)"].fillna(0.0)
            df_reg["Saldo pendiente (Q)"] = df_reg["nit_key"].map(saldo_por_nit).fillna(0.0)
            df_reg = df_reg.drop(columns=["nit_key"]).rename(columns={"nit": "NIT", "nombre": "Proveedor"})
            if buscar_prov.strip():
                patron = re.escape(buscar_prov.strip())
                df_reg = df_reg[df_reg["Proveedor"].str.contains(patron, case=False, na=False) | df_reg["NIT"].str.contains(patron, case=False, na=False)]
            st.dataframe(df_reg, use_container_width=True)
            st.caption(f"{len(df_reg)} proveedor(es) · incluye los del Directorio de Terceros y los que ya tienen facturas en esta empresa.")

    with t_cxp4:
        if not is_admin:
            st.info("Solo un administrador puede regularizar facturas.")
        else:
            st.markdown("**Facturas a crédito que no aparecen como pendientes** (guardadas sin saldo o sin estado de pago y sin abonos registrados).")
            df_cand = pd.read_sql_query("""
                SELECT f.id, f.fecha, f.numero_factura, f.tercero_nombre, f.total, f.total_a_pagar_cobrar, f.estado_pago
                FROM facturas f
                WHERE f.empresa_id = %s AND f.tipo = 'COMPRA'
                  AND f.forma_pago LIKE 'Cr_dito%%'
                  AND COALESCE(f.estado_pago, '') <> 'PENDIENTE'
                  AND COALESCE(f.saldo_pendiente, 0) = 0
                  AND NOT EXISTS (SELECT 1 FROM libro_diario d
                                  WHERE d.empresa_id = f.empresa_id AND d.referencia_id = f.numero_factura
                                    AND d.concepto LIKE 'Abono Factura%%')
                ORDER BY f.fecha
            """, get_engine(), params=(str(selected_emp_id),))

            if df_cand.empty:
                st.success("No se encontraron facturas a crédito por regularizar.")
            else:
                st.dataframe(df_cand.drop(columns=["id"]), use_container_width=True)
                sel_ids = st.multiselect("Selecciona las facturas que realmente están pendientes de pago:", df_cand["id"].tolist(),
                                         format_func=lambda x: f"{df_cand[df_cand['id']==x]['numero_factura'].values[0]} - {df_cand[df_cand['id']==x]['tercero_nombre'].values[0]} (Q{float(df_cand[df_cand['id']==x]['total'].values[0]):,.2f})",
                                         key="cxp_reg_sel")
                if st.button("Marcar como pendientes de pago", type="primary", key="cxp_reg_btn") and sel_ids:
                    conn = get_db_connection(); c = conn.cursor()
                    c.execute("""
                        UPDATE facturas SET saldo_pendiente = COALESCE(NULLIF(total_a_pagar_cobrar, 0), total), estado_pago = 'PENDIENTE'
                        WHERE id = ANY(%s) AND empresa_id = %s AND tipo = 'COMPRA'
                    """, (sel_ids, str(selected_emp_id)))
                    conn.commit(); conn.close()
                    st.success(f"{len(sel_ids)} factura(s) restauradas en Cuentas por Pagar."); st.rerun()

            st.markdown("---")
            st.markdown("**Compras de contado sin estado de pago** (se marcan como PAGADO con saldo 0).")
            conn = get_db_connection(); c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM facturas WHERE empresa_id = %s AND tipo = 'COMPRA' AND estado_pago IS NULL AND forma_pago LIKE 'Contado%%'", (str(selected_emp_id),))
            n_contado = c.fetchone()[0]
            conn.close()
            st.write(f"Registros encontrados: **{n_contado}**")
            if n_contado > 0 and st.button("Normalizar compras de contado", key="cxp_norm_contado"):
                conn = get_db_connection(); c = conn.cursor()
                c.execute("UPDATE facturas SET estado_pago = 'PAGADO', saldo_pendiente = 0 WHERE empresa_id = %s AND tipo = 'COMPRA' AND estado_pago IS NULL AND forma_pago LIKE 'Contado%%'", (str(selected_emp_id),))
                conn.commit(); conn.close()
                st.success("Compras de contado normalizadas."); st.rerun()

# ==========================================
# 7. CUENTAS POR COBRAR (CXC)
# ==========================================
elif selected_menu == "💰 Cuentas por Cobrar (Clientes)":
    if not selected_emp_id: st.stop()
    st.title(f"💰 Cuentas por Cobrar — {selected_empresa_info[1]}")
    col_comp_sql = ', COALESCE(comprobante_credito, \'\') AS "Comprobante Crédito"' if "comprobante_credito" in st.session_state.get("fact_cols", set()) else ""
    df_cxc = pd.read_sql_query(f"""
        SELECT id, fecha AS "Fecha", serie AS "Serie", numero_factura AS "No. DTE",
               tercero_nombre AS "Cliente", total AS "Total (Q)", saldo_pendiente AS "Saldo Pendiente (Q)"{col_comp_sql}
        FROM facturas WHERE empresa_id = %s AND tipo = 'VENTA' AND estado_pago = 'PENDIENTE'
        ORDER BY fecha ASC
    """, get_engine(), params=(str(selected_emp_id),))

    if df_cxc.empty:
        st.success("✨ ¡Excelente! No hay facturas de clientes pendientes de cobro.")
    else:
        st.dataframe(df_cxc, use_container_width=True)
        with st.form("form_abono_cxc"):
            st.subheader("Registrar Cobro a Cliente")
            c1, c2, c3 = st.columns(3)
            fac_sel_c = c1.selectbox("Factura a Cobrar:", df_cxc['id'].tolist(),
                                     format_func=lambda x: f"DTE {df_cxc[df_cxc['id']==x]['No. DTE'].values[0]} - {df_cxc[df_cxc['id']==x]['Cliente'].values[0]} (Saldo: Q{df_cxc[df_cxc['id']==x]['Saldo Pendiente (Q)'].values[0]:,.2f})")
            monto_cobro = c2.number_input("Monto Cobrado (Q):", min_value=0.01, step=50.0)
            cta_ing_cobro = c3.selectbox("Cuenta de Destino:", ["1.1.01.02 - Bancos (Depósito / Transferencia)", "1.1.01.01 - Caja General (Efectivo)"])

            if st.form_submit_button("Aplicar Cobro del Cliente", type="primary"):
                row_c = df_cxc[df_cxc['id'] == fac_sel_c].iloc[0]
                saldo_c_act = float(row_c['Saldo Pendiente (Q)'])
                if monto_cobro > saldo_c_act:
                    st.error("El monto a cobrar no puede superar el saldo pendiente.")
                else:
                    nuevo_saldo_c = round(saldo_c_act - float(monto_cobro), 2)
                    nuevo_est_c = "PAGADO" if nuevo_saldo_c <= 0 else "PENDIENTE"
                    conn = get_db_connection()
                    c = conn.cursor()
                    c.execute("UPDATE facturas SET saldo_pendiente = %s, estado_pago = %s WHERE id = %s", (nuevo_saldo_c, nuevo_est_c, fac_sel_c))
                    c.execute("SELECT COALESCE(MAX(partida_no), 0) + 1 FROM libro_diario WHERE empresa_id = %s", (str(selected_emp_id),))
                    p_no_c = int(c.fetchone()[0])
                    glosa_cb = f"Cobro Factura {row_c['No. DTE']} de {row_c['Cliente']}"
                    cod_in, nom_in = cta_ing_cobro.split(" - ", 1)
                    q_ld = "INSERT INTO libro_diario (empresa_id, partida_no, fecha, codigo_cuenta, nombre_cuenta, debe, haber, concepto, referencia_id, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    c.execute(q_ld, (str(selected_emp_id), p_no_c, str(hoy_gt()), str(cod_in), str(nom_in), float(monto_cobro), 0.0, glosa_cb, str(row_c['No. DTE']), datetime.now().isoformat()))
                    c.execute(q_ld, (str(selected_emp_id), p_no_c, str(hoy_gt()), "1.1.02.01", "Clientes / Cuentas por Cobrar", 0.0, float(monto_cobro), glosa_cb, str(row_c['No. DTE']), datetime.now().isoformat()))
                    conn.commit(); conn.close()
                    st.success("Cobro registrado y saldos actualizados."); st.rerun()

# ==========================================
# 8. KÁRDEX / INVENTARIOS (CORPORATIVO CON EDICIÓN)
# ==========================================
elif selected_menu == "📦 Control de Inventarios (Kárdex)":
    st.title("📦 Catálogo e Inventario de Productos (Kárdex)")
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS productos (
            id TEXT PRIMARY KEY,
            empresa_id TEXT,
            codigo TEXT NOT NULL,
            descripcion TEXT NOT NULL,
            existencia NUMERIC DEFAULT 0,
            costo_promedio NUMERIC DEFAULT 0,
            precio_venta NUMERIC DEFAULT 0,
            created_at TEXT
        );
    """)
    conn.commit()

    c.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'productos'")
    info_cols = c.fetchall()
    nombres_cols = [r[0].lower() for r in info_cols]
    dict_tipos = {r[0].lower(): r[1].lower() for r in info_cols}
    conn.close()

    conn.close()
    # Catálogo corporativo completo (solo para calcular siguiente correlativo y poder editar)
    df_prod_corp = leer_productos()
    # Vista aislada del Kárdex: solo los datos e inventarios de la empresa activa
    df_prod = leer_kardex_por_empresa(selected_emp_id)

    if not df_prod.empty:
        df_inv_rep = df_prod.copy()
        df_inv_rep["existencia"] = pd.to_numeric(df_inv_rep.get("existencia", 0), errors="coerce").fillna(0.0)
        df_inv_rep["costo_promedio"] = pd.to_numeric(df_inv_rep.get("costo_promedio", 0), errors="coerce").fillna(0.0)
        df_inv_rep["precio_venta"] = pd.to_numeric(df_inv_rep.get("precio_venta", 0), errors="coerce").fillna(0.0)
        df_inv_rep["Valor Total (Q)"] = (df_inv_rep["existencia"] * df_inv_rep["costo_promedio"]).round(2)

        cols_mostrar = {
            'codigo': 'Código',
            'descripcion': 'Descripción',
            'existencia': 'Existencia',
            'costo_promedio': 'Costo Promedio (Q)',
            'precio_venta': 'Precio Venta Ref. (Q)'
        }
        df_vista = df_inv_rep.rename(columns=cols_mostrar)
        cols_finales = [c for c in ['Código', 'Descripción', 'Existencia', 'Costo Promedio (Q)', 'Precio Venta Ref. (Q)', 'Valor Total (Q)'] if c in df_vista.columns]
        df_tabla_inv = df_vista[cols_finales].copy()

        solo_disp = st.checkbox("Mostrar solo productos con existencia disponible (> 0)", value=False, key="k_solo_disp")
        if solo_disp:
            df_tabla_inv = df_tabla_inv[df_tabla_inv["Existencia"] > 0].reset_index(drop=True)

        m_inv1, m_inv2, m_inv3 = st.columns(3)
        m_inv1.metric("Productos listados", len(df_tabla_inv))
        m_inv2.metric("Unidades en existencia", f"{df_tabla_inv['Existencia'].sum():,.2f}")
        m_inv3.metric("Valor Total del Inventario", f"Q {df_tabla_inv['Valor Total (Q)'].sum():,.2f}")

        st.dataframe(df_tabla_inv, use_container_width=True)

        emp_nom_inv = selected_empresa_info[1] if selected_empresa_info else "Empresa"
        emp_nit_inv = selected_empresa_info[2] if selected_empresa_info else "S/N"
        d_inv1, d_inv2 = st.columns(2)
        buf_inv_xls = io.BytesIO()
        df_tabla_inv.to_excel(buf_inv_xls, index=False, engine="openpyxl")
        d_inv1.download_button(
            "📥 Descargar Inventario Disponible en Excel (.xlsx)",
            buf_inv_xls.getvalue(),
            f"Inventario_Disponible_{emp_nit_inv}_{hoy_gt()}.xlsx",
            key="dl_inv_xls"
        )
        pdf_inv = exportar_reporte_pdf(
            df_tabla_inv,
            "REPORTE DE INVENTARIO DISPONIBLE (KÁRDEX)",
            emp_nom_inv,
            emp_nit_inv,
            f"Al {hoy_gt():%d/%m/%Y}"
        )
        d_inv2.download_button(
            "📄 Descargar Inventario Disponible en PDF",
            pdf_inv,
            f"Inventario_Disponible_{emp_nit_inv}_{hoy_gt()}.pdf",
            "application/pdf",
            key="dl_inv_pdf"
        )
    else:
        st.info("No hay productos registrados en el catálogo.")

    t_crear_p, t_editar_p, t_bit, t_fac, t_conc = st.tabs([
        "➕ Crear Nuevo Producto",
        "✏️ Modificar / Editar Producto",
        "📜 Bitácora por Producto",
        "🧾 Facturas e Inventario",
        "🔄 Conciliar Inventario / Costo de Ventas"
    ])

    with t_crear_p:
        prox_cod = "1"
        if not df_prod_corp.empty and 'codigo' in df_prod_corp.columns:
            try:
                numeros = [int(re.sub(r'\D', '', str(x))) for x in df_prod_corp['codigo'] if re.sub(r'\D', '', str(x))]
                if numeros:
                    prox_cod = str(max(numeros) + 1)
            except Exception:
                prox_cod = str(len(df_prod_corp) + 1)

        with st.form("form_prod_corporativo"):
            c1, c2 = st.columns(2)
            pcod = c1.text_input("Código de Artículo (Secuencia 1 - 1,000,000) *", value=prox_cod, key="p_new_cod")
            pdesc = c2.text_input("Descripción del Producto *", placeholder="Ej. Cascarilla de arroz / Betaina al 96%", key="p_new_desc")
            c3, c4, c5 = st.columns(3)
            pexi = c3.number_input("Existencia Inicial:", min_value=0.0, step=1.0, value=0.0, key="p_new_exi")
            pcost = c4.number_input("Costo Unitario Referencial (Q):", min_value=0.0, step=10.0, value=0.0, key="p_new_cost")
            pprec = c5.number_input("Precio Venta Sugerido (Q):", min_value=0.0, step=10.0, value=0.0, key="p_new_prec")

            if st.form_submit_button("Guardar Producto en Catálogo", type="primary"):
                if pcod.strip() and pdesc.strip():
                    try:
                        conn = get_db_connection()
                        c = conn.cursor()
                        now_str = datetime.now().isoformat()
                        ts_num = int(datetime.now().timestamp())

                        campos = []
                        valores = []
                        placeholders = []

                        if 'id' in nombres_cols:
                            campos.append("id")
                            placeholders.append("%s")
                            t_id = dict_tipos.get('id', '')
                            if "int" in t_id or "serial" in t_id:
                                valores.append(ts_num % 2147483647)
                            else:
                                valores.append(f"prod-{ts_num}")

                        if 'empresa_id' in nombres_cols:
                            campos.append("empresa_id")
                            placeholders.append("%s")
                            valores.append(str(selected_emp_id) if selected_emp_id else "global")

                        campos.extend(["codigo", "descripcion", "existencia", "costo_promedio", "precio_venta"])
                        placeholders.extend(["%s", "%s", "%s", "%s", "%s"])
                        valores.extend([pcod.strip(), pdesc.strip(), float(pexi), float(pcost), float(pprec)])

                        if 'created_at' in nombres_cols:
                            campos.append("created_at")
                            placeholders.append("%s")
                            valores.append(now_str)

                        q_insert_prod = f"INSERT INTO productos ({', '.join(campos)}) VALUES ({', '.join(placeholders)})"
                        c.execute(q_insert_prod, tuple(valores))
                        if float(pexi) > 0 and 'id' in nombres_cols:
                            registrar_mov_kardex(c, mk_mov(selected_emp_id, hoy_gt(), None, "", "Existencia inicial al crear el producto"),
                                                 valores[0], "SALDO INICIAL", float(pexi), float(pexi) * float(pcost), float(pexi), float(pcost))
                        conn.commit()
                        conn.close()
                        st.cache_data.clear()
                        st.success(f"✅ Producto '{pdesc.strip()}' guardado exitosamente con código {pcod.strip()}.")
                        st.rerun()
                    except Exception as err:
                        st.error(f"❌ Error al guardar producto: {err}")
                else:
                    st.error("Código y Descripción son obligatorios.")

    with t_editar_p:
        if not df_prod.empty:
            dict_prods_edit = {f"Código {r['codigo']} — {r['descripcion']} (Existencia: {r.get('existencia', 0)})": r['id'] for _, r in df_prod.iterrows()}
            prod_sel_label = st.selectbox("Selecciona el producto a corregir o modificar:", list(dict_prods_edit.keys()), key="prod_sel_edit_box")
            prod_id_edit = dict_prods_edit[prod_sel_label]
            row_prod = df_prod[df_prod['id'] == prod_id_edit].iloc[0]

            with st.form(f"form_editar_producto_kardex_{prod_id_edit}"):
                st.subheader(f"Modificar datos del Producto")
                ce1, ce2 = st.columns(2)
                edit_pcod = ce1.text_input("Código de Artículo *", value=str(row_prod['codigo']), key=f"edit_prod_cod_{prod_id_edit}")
                edit_pdesc = ce2.text_input("Descripción del Producto *", value=str(row_prod['descripcion']), key=f"edit_prod_desc_{prod_id_edit}")

                ce3, ce4, ce5 = st.columns(3)
                edit_pexi = ce3.number_input("Existencia:", step=0.01, format="%.2f", value=float(row_prod.get('existencia', 0.0) or 0.0), key=f"edit_prod_exi_{prod_id_edit}")
                edit_pcost = ce4.number_input("Costo Promedio (Q):", min_value=0.0, step=10.0, format="%.2f", value=float(row_prod.get('costo_promedio', 0.0) or 0.0), key=f"edit_prod_cost_{prod_id_edit}")
                edit_pprec = ce5.number_input("Precio Venta Ref. (Q):", min_value=0.0, step=10.0, format="%.2f", value=float(row_prod.get('precio_venta', 0.0) or 0.0), key=f"edit_prod_prec_{prod_id_edit}")

                b_guardar_pe, b_eliminar_pe = st.columns([2, 1])
                btn_save_pe = b_guardar_pe.form_submit_button("💾 Guardar Corrección del Producto", type="primary")

                if btn_save_pe:
                    if edit_pcod.strip() and edit_pdesc.strip():
                        try:
                            conn = get_db_connection()
                            c = conn.cursor()
                            c.execute("""
                                UPDATE productos
                                SET codigo = %s, descripcion = %s, existencia = %s, costo_promedio = %s, precio_venta = %s
                                WHERE id = %s
                            """, (edit_pcod.strip(), edit_pdesc.strip(), float(edit_pexi), float(edit_pcost), float(edit_pprec), prod_id_edit))
                            dif_ex = float(edit_pexi) - num_seguro(row_prod.get('existencia', 0))
                            if abs(dif_ex) > 0.0001:
                                registrar_mov_kardex(c, mk_mov(selected_emp_id, hoy_gt(), None, "", "Ajuste manual de existencias desde el módulo Kárdex"),
                                                     prod_id_edit, "AJUSTE MANUAL (+)" if dif_ex > 0 else "AJUSTE MANUAL (-)",
                                                     abs(dif_ex), abs(dif_ex) * float(edit_pcost), float(edit_pexi), float(edit_pcost))
                            conn.commit()
                            conn.close()
                            st.cache_data.clear()
                            st.success(f"✅ Producto '{edit_pdesc.strip()}' actualizado exitosamente.")
                            st.rerun()
                        except Exception as err:
                            st.error(f"❌ Error al actualizar producto: {err}")
                    else:
                        st.error("Código y Descripción no pueden quedar vacíos.")

            if is_admin:
                with st.expander("🗑️ Eliminar Producto del Catálogo (Solo Administrador)"):
                    if st.button(f"Confirmar Eliminación Definitiva de '{row_prod['descripcion']}'", type="secondary", key="btn_del_prod"):
                        try:
                            conn = get_db_connection()
                            c = conn.cursor()
                            c.execute("DELETE FROM productos WHERE id = %s", (prod_id_edit,))
                            conn.commit()
                            conn.close()
                            st.cache_data.clear()
                            st.warning(f"Producto '{row_prod['descripcion']}' eliminado.")
                            st.rerun()
                        except Exception as err:
                            st.error(f"Error al eliminar: {err}")
        else:
            st.info("No hay productos disponibles para editar.")

    with t_bit:
        if not st.session_state.get("schema_kardex"):
            st.warning("Falta la tabla de bitácora `kardex_mov`. Recarga la página para que se cree.")
        elif df_prod.empty:
            st.info("No hay productos en el catálogo.")
        else:
            SENT_TODOS = "— Todos los productos —"
            dict_cod = {SENT_TODOS: None}
            for _, r_p in df_prod.iterrows():
                dict_cod[f"{r_p['codigo']} — {r_p['descripcion']}"] = r_p['id']
            sel_cod = st.selectbox("Código de producto:", list(dict_cod.keys()), key="kb_cod")
            b1, b2 = st.columns(2)
            f_desde = b1.date_input("Desde", value=date(hoy_gt().year, 1, 1), key="kb_desde")
            f_hasta = b2.date_input("Hasta", value=hoy_gt(), key="kb_hasta")
            pid_sel = dict_cod[sel_cod]

            q_mov = """
                SELECT m.fecha AS "Fecha", m.tipo AS "Movimiento", p.codigo AS "Código", p.descripcion AS "Producto",
                       m.referencia AS "Documento", m.descripcion AS "Detalle", m.cantidad AS "Cantidad",
                       m.costo_unitario AS "Costo unitario (Q)", m.costo_total AS "Costo total (Q)",
                       m.existencia_saldo AS "Existencia", m.costo_promedio_saldo AS "Costo promedio (Q)",
                       m.usuario AS "Usuario", m.factura_id AS _fid
                FROM kardex_mov m LEFT JOIN productos p ON CAST(p.id AS TEXT) = m.producto_id
                WHERE m.empresa_id = %s AND m.fecha >= %s AND m.fecha <= %s"""
            params_mov = [str(selected_emp_id), str(f_desde), str(f_hasta)]
            if pid_sel is not None:
                q_mov += " AND m.producto_id = %s"
                params_mov.append(str(pid_sel))
            q_mov += " ORDER BY m.fecha, m.created_at"
            df_mov = pd.read_sql_query(q_mov, get_engine(), params=tuple(params_mov))

            if pid_sel is not None:
                fila_p = df_prod[df_prod['id'] == pid_sel].iloc[0]
                ex_a, co_a = num_seguro(fila_p.get('existencia')), num_seguro(fila_p.get('costo_promedio'))
                k1, k2, k3 = st.columns(3)
                k1.metric("Existencia actual", f"{ex_a:,.2f}")
                k2.metric("Costo promedio actual", f"Q {co_a:,.2f}")
                k3.metric("Valor del inventario", f"Q {ex_a * co_a:,.2f}")

            if df_mov.empty:
                st.info("No hay movimientos en la bitácora para este filtro. Los movimientos se registran desde esta versión (compras, ventas, ajustes y altas de producto).")
            else:
                df_vista_mov = df_mov.drop(columns=["_fid"]).reset_index(drop=True)
                if pid_sel is not None:
                    df_vista_mov = df_vista_mov.drop(columns=["Código", "Producto"])
                fid_click = None
                try:
                    evento = st.dataframe(df_vista_mov, use_container_width=True, on_select="rerun", selection_mode="single-row", key="kb_tabla")
                    filas_sel = list(evento.selection.rows) if evento is not None and getattr(evento, "selection", None) else []
                    if filas_sel:
                        fid_click = df_mov.iloc[filas_sel[0]]["_fid"]
                except TypeError:
                    st.dataframe(df_vista_mov, use_container_width=True)
                st.caption("Haz clic en una fila para ver su factura, o elígela en la lista de abajo.")

                buff_k = io.BytesIO()
                df_vista_mov.to_excel(buff_k, index=False, engine='openpyxl')
                st.download_button("📥 Descargar bitácora en Excel (.xlsx)", buff_k.getvalue(), "Bitacora_Kardex.xlsx", key="kb_xls")

                fact_en_mov = df_mov.dropna(subset=["_fid"]).drop_duplicates(subset=["_fid"])
                etq_fact = {r_m["_fid"]: f"{r_m['Documento']} · {r_m['Movimiento']} · {r_m['Fecha']}" for _, r_m in fact_en_mov.iterrows()}
                opciones_fact = ["—"] + list(etq_fact.keys())
                sel_fact_box = st.selectbox("Factura de la bitácora:", opciones_fact, format_func=lambda x: "— Selecciona una factura —" if x == "—" else etq_fact.get(x, x), key="kb_fact_sel")
                fid_final = fid_click if (fid_click is not None and str(fid_click) != "nan") else (sel_fact_box if sel_fact_box != "—" else None)
                if fid_final:
                    st.markdown("---")
                    panel_detalle_factura(str(fid_final), "kb", selected_emp_id)

    with t_fac:
        if not st.session_state.get("schema_items"):
            st.warning("Falta la tabla `factura_items`. Recarga la página para que se cree.")
        else:
            g1, g2, g3 = st.columns(3)
            fd_desde = g1.date_input("Desde", value=date(hoy_gt().year, 1, 1), key="kf_desde")
            fd_hasta = g2.date_input("Hasta", value=hoy_gt(), key="kf_hasta")
            fd_tipo = g3.selectbox("Tipo de factura:", ["Todas", "Compras", "Ventas"], key="kf_tipo")
            solo_sin = st.checkbox("Mostrar solo facturas sin líneas en el Kárdex", value=True, key="kf_solo_sin")

            q_fac = """
                SELECT f.id, f.fecha AS "Fecha", f.tipo AS "Tipo", f.numero_factura AS "Documento", f.tercero_nombre AS "Tercero",
                       f.total AS "Total (Q)", f.cuenta_nomenclatura AS "Cuenta", COALESCE(n.cnt, 0) AS "Líneas Kárdex"
                FROM facturas f
                LEFT JOIN (SELECT factura_id, COUNT(*) AS cnt FROM factura_items WHERE empresa_id = %s GROUP BY factura_id) n ON n.factura_id = f.id
                WHERE f.empresa_id = %s AND f.fecha >= %s AND f.fecha <= %s"""
            params_fac = [str(selected_emp_id), str(selected_emp_id), str(fd_desde), str(fd_hasta)]
            if fd_tipo != "Todas":
                q_fac += " AND f.tipo = %s"
                params_fac.append("COMPRA" if fd_tipo == "Compras" else "VENTA")
            q_fac += " ORDER BY f.fecha DESC"
            df_fac = pd.read_sql_query(q_fac, get_engine(), params=tuple(params_fac))
            df_fac["Líneas Kárdex"] = pd.to_numeric(df_fac["Líneas Kárdex"], errors="coerce").fillna(0).astype(int)
            df_fac["Toca inventario"] = df_fac.apply(
                lambda r_f: ("Sí" if str(r_f["Cuenta"] or "").startswith("1.1.04") else "No") if r_f["Tipo"] == "COMPRA" else "—", axis=1)
            if solo_sin:
                df_fac = df_fac[df_fac["Líneas Kárdex"] == 0]
            df_fac = df_fac.reset_index(drop=True)

            if df_fac.empty:
                st.success("No hay facturas que cumplan el filtro.")
            else:
                df_fac_vista = df_fac.drop(columns=["id"])
                fid_click_f = None
                try:
                    evento_f = st.dataframe(df_fac_vista, use_container_width=True, on_select="rerun", selection_mode="single-row", key="kf_tabla")
                    filas_f = list(evento_f.selection.rows) if evento_f is not None and getattr(evento_f, "selection", None) else []
                    if filas_f:
                        fid_click_f = df_fac.iloc[filas_f[0]]["id"]
                except TypeError:
                    st.dataframe(df_fac_vista, use_container_width=True)
                st.caption("Haz clic en una fila para ver su detalle, o elige la factura en la lista de abajo.")
                sel_fac_box = st.selectbox("Factura:", ["—"] + df_fac["id"].tolist(),
                                           format_func=lambda x: "— Selecciona una factura —" if x == "—" else
                                           f"{df_fac[df_fac['id']==x]['Fecha'].values[0]} · {df_fac[df_fac['id']==x]['Tipo'].values[0]} · {df_fac[df_fac['id']==x]['Documento'].values[0]} · {df_fac[df_fac['id']==x]['Tercero'].values[0]}",
                                           key="kf_fact_sel")
                fid_final_f = fid_click_f if fid_click_f is not None else (sel_fac_box if sel_fac_box != "—" else None)
                if fid_final_f:
                    st.markdown("---")
                    panel_detalle_factura(str(fid_final_f), "kf", selected_emp_id)
    with t_conc:
        if selected_emp_id:
            ui_conciliacion_inventario(selected_emp_id, pfx="kconc")
        else:
            st.warning("Selecciona una empresa activa en la barra lateral para conciliar su inventario.")

# ==========================================
# 9. LIBRO DE COMPRAS (SAT)
# ==========================================
elif selected_menu == "📋 Libro de Compras (SAT)":
    if not selected_emp_id: st.stop()
    st.title(f"📋 Libro de Compras Tributario — {selected_empresa_info[1]}")
    df_c_sat = df_libro_compras(selected_emp_id)

    if not df_c_sat.empty:
        st.dataframe(df_c_sat, use_container_width=True)
        buff_c = io.BytesIO()
        df_c_sat.to_excel(buff_c, index=False, engine='openpyxl')
        st.download_button("📥 Descargar Libro en Excel (.xlsx)", buff_c.getvalue(), f"Libro_Compras_{selected_empresa_info[2]}.xlsx")
        st.markdown("---")
        st.subheader("🖨️ Imprimir en PDF por mes (con folios)")
        ui_imprimir_libro("compras", df_c_sat, selected_emp_id, selected_empresa_info)
    else:
        st.info("Sin registros de compras.")

# ==========================================
# 10. LIBRO DE VENTAS (SAT)
# ==========================================
elif selected_menu == "📋 Libro de Ventas (SAT)":
    if not selected_emp_id: st.stop()
    st.title(f"📋 Libro de Ventas Tributario — {selected_empresa_info[1]}")
    df_v_sat = df_libro_ventas(selected_emp_id)

    if not df_v_sat.empty:
        st.dataframe(df_v_sat, use_container_width=True)
        buff_v = io.BytesIO()
        df_v_sat.to_excel(buff_v, index=False, engine='openpyxl')
        st.download_button("📥 Descargar Libro en Excel (.xlsx)", buff_v.getvalue(), f"Libro_Ventas_{selected_empresa_info[2]}.xlsx")
        st.markdown("---")
        st.subheader("🖨️ Imprimir en PDF por mes (con folios)")
        ui_imprimir_libro("ventas", df_v_sat, selected_emp_id, selected_empresa_info)
    else:
        st.info("Sin registros de ventas.")

# ==========================================
# 11. LIBRO DE RETENCIONES
# ==========================================
elif selected_menu == "📑 Libro de Retenciones":
    if not selected_emp_id: st.stop()
    st.title(f"📑 Libro de Retenciones Fiscales (SAT) — {selected_empresa_info[1]}")
    col_const_sql = (', COALESCE(constancia_retencion, \'\') AS "No. Constancia", COALESCE(constancia_fecha, \'\') AS "Fecha Constancia"'
                     if "constancia_retencion" in st.session_state.get("fact_cols", set()) and "constancia_fecha" in st.session_state.get("fact_cols", set()) else "")
    df_ret = pd.read_sql_query(f"""
        SELECT tipo AS "Operación", fecha AS "Fecha", numero_factura AS "Documento",
               tercero_nombre AS "Tercero", subtotal AS "Base (Q)", monto_ret_isr AS "Retención ISR (Q)", monto_ret_iva AS "Retención IVA (Q)"{col_const_sql}
        FROM facturas WHERE empresa_id = %s AND (monto_ret_isr > 0 OR monto_ret_iva > 0)
        ORDER BY fecha DESC
    """, get_engine(), params=(str(selected_emp_id),))
    if not df_ret.empty:
        st.dataframe(df_ret, use_container_width=True)
    else:
        st.info("No hay retenciones registradas.")

# ==========================================
# 12. LIBRO DIARIO
# ==========================================
elif selected_menu == "📖 Libro Diario":
    if not selected_emp_id: st.stop()
    st.title(f"📖 Libro Diario — {selected_empresa_info[1]}")
    df_ld = pd.read_sql_query("""
        SELECT partida_no AS "Partida #", fecha AS "Fecha", codigo_cuenta AS "Código",
               nombre_cuenta AS "Cuenta", debe AS "Debe (Q)", haber AS "Haber (Q)",
               concepto AS "Glosa", referencia_id AS "Documento"
        FROM libro_diario WHERE empresa_id = %s
        ORDER BY partida_no ASC, id ASC
    """, get_engine(), params=(str(selected_emp_id),))

    if not df_ld.empty:
        c1, c2 = st.columns(2)
        c1.metric("Total DEBE", f"Q {df_ld['Debe (Q)'].sum():,.2f}")
        c2.metric("Total HABER", f"Q {df_ld['Haber (Q)'].sum():,.2f}")
        st.dataframe(df_ld, use_container_width=True)
    else:
        st.info("No hay partidas registradas.")

# ==========================================
# 13. LIBRO MAYOR
# ==========================================
elif selected_menu == "📚 Libro Mayor":
    if not selected_emp_id: st.stop()
    st.title(f"📚 Libro Mayor — {selected_empresa_info[1]}")
    df_ld_m = pd.read_sql_query("SELECT codigo_cuenta, nombre_cuenta, debe, haber FROM libro_diario WHERE empresa_id = %s", get_engine(), params=(str(selected_emp_id),))

    if not df_ld_m.empty:
        df_may = df_ld_m.groupby(['codigo_cuenta', 'nombre_cuenta']).agg({'debe': 'sum', 'haber': 'sum'}).reset_index()
        df_may['Saldo Deudor (Q)'] = df_may.apply(lambda r: round(r['debe'] - r['haber'], 2) if r['debe'] >= r['haber'] else 0.0, axis=1)
        df_may['Saldo Acreedor (Q)'] = df_may.apply(lambda r: round(r['haber'] - r['debe'], 2) if r['haber'] > r['debe'] else 0.0, axis=1)
        df_may.rename(columns={'codigo_cuenta': 'Código', 'nombre_cuenta': 'Cuenta', 'debe': 'Debe Acumulado (Q)', 'haber': 'Haber Acumulado (Q)'}, inplace=True)
        st.dataframe(df_may, use_container_width=True)
    else:
        st.info("Sin partidas para mayorizar.")

# ==========================================
# 14. BALANCE GENERAL (SALDOS)
# ==========================================
elif selected_menu == "⚖️ Balance General (Saldos)":
    if not selected_emp_id: st.stop()
    st.title(f"⚖️ Balance General de Saldos — {selected_empresa_info[1]}")

    engine = get_engine()
    df_anios_b = pd.read_sql_query("SELECT DISTINCT SUBSTRING(fecha FROM 1 FOR 4) AS anio FROM libro_diario WHERE empresa_id = %s ORDER BY anio DESC", engine, params=(str(selected_emp_id),))
    anios_b = df_anios_b['anio'].dropna().tolist() if not df_anios_b.empty else [str(datetime.now().year)]

    col_b1, col_b2, col_b3 = st.columns([2, 1.5, 1])
    modo_b = col_b1.radio("Visualizar Balance por:", ["📅 Por Mes", "📆 Por Año", "🌐 Saldo Acumulado (Mes a Mes)"], horizontal=True, key="bal_modo_rad")
    anio_b = col_b2.selectbox("Año Fiscal:", anios_b, key="bal_anio_sel")
    col_b3.color_picker("Color del Año:", value="#1E3A8A", key="bal_col_pic")

    meses_nombres = {"01":"Enero", "02":"Febrero", "03":"Marzo", "04":"Abril", "05":"Mayo", "06":"Junio", "07":"Julio", "08":"Agosto", "09":"Septiembre", "10":"Octubre", "11":"Noviembre", "12":"Diciembre"}

    if modo_b == "🌐 Saldo Acumulado (Mes a Mes)":
        q_b_acum = """
            SELECT d.codigo_cuenta AS "Código", d.nombre_cuenta AS "Cuenta",
                   SUBSTRING(d.fecha FROM 6 FOR 2) AS mes,
                   SUM(d.debe) AS tot_debe, SUM(d.haber) AS tot_haber
            FROM libro_diario d
            WHERE d.empresa_id = %s AND SUBSTRING(d.fecha FROM 1 FOR 4) = %s
            GROUP BY d.codigo_cuenta, d.nombre_cuenta, SUBSTRING(d.fecha FROM 6 FOR 2)
            ORDER BY d.codigo_cuenta
        """
        df_raw_b = pd.read_sql_query(q_b_acum, engine, params=(str(selected_emp_id), str(anio_b)))

        if not df_raw_b.empty:
            df_raw_b['neto'] = df_raw_b['tot_debe'] - df_raw_b['tot_haber']
            pivot_b = df_raw_b.pivot_table(index=['Código', 'Cuenta'], columns='mes', values='neto', aggfunc='sum', fill_value=0.0).reset_index()
            for m_num, m_nom in meses_nombres.items():
                if m_num not in pivot_b.columns:
                    pivot_b[m_num] = 0.0
            cols_ord = [m for m in sorted(meses_nombres.keys())]
            pivot_b['TOTAL ANUAL ACUMULADO (Q)'] = pivot_b[cols_ord].sum(axis=1)
            pivot_b.rename(columns=meses_nombres, inplace=True)
            st.dataframe(pivot_b, use_container_width=True)

            b_xls = io.BytesIO()
            pivot_b.to_excel(b_xls, index=False, engine='openpyxl')
            st.download_button("📥 Descargar Balance Acumulado en Excel (.xlsx)", b_xls.getvalue(), f"Balance_Acumulado_{anio_b}.xlsx")
        else:
            st.info("Sin registros en este ejercicio fiscal.")
    else:
        cond_b = "d.empresa_id = %s AND SUBSTRING(d.fecha FROM 1 FOR 4) = %s"
        params_b = [str(selected_emp_id), str(anio_b)]
        if modo_b == "📅 Por Mes":
            mes_b = st.selectbox("Seleccionar Mes:", list(meses_nombres.keys()), format_func=lambda x: f"{x} - {meses_nombres[x]}", key="b_mes_sel")
            cond_b += " AND SUBSTRING(d.fecha FROM 6 FOR 2) = %s"
            params_b.append(mes_b)

        q_b = f"""
            SELECT codigo_cuenta AS "Código", nombre_cuenta AS "Cuenta",
                   SUM(debe) AS "Total Debe (Q)", SUM(haber) AS "Total Haber (Q)"
            FROM libro_diario d
            WHERE {cond_b}
            GROUP BY codigo_cuenta, nombre_cuenta ORDER BY codigo_cuenta
        """
        df_b = pd.read_sql_query(q_b, engine, params=tuple(params_b))

        if not df_b.empty:
            df_b['Saldo Deudor (Q)'] = df_b.apply(lambda r: round(r['Total Debe (Q)'] - r['Total Haber (Q)'], 2) if r['Total Debe (Q)'] >= r['Total Haber (Q)'] else 0.0, axis=1)
            df_b['Saldo Acreedor (Q)'] = df_b.apply(lambda r: round(r['Total Haber (Q)'] - r['Total Debe (Q)'], 2) if r['Total Haber (Q)'] > r['Total Debe (Q)'] else 0.0, axis=1)
            st.dataframe(df_b, use_container_width=True)

            c1, c2 = st.columns(2)
            c1.metric("Sumas Deudoras", f"Q {df_b['Saldo Deudor (Q)'].sum():,.2f}")
            c2.metric("Sumas Acreedoras", f"Q {df_b['Saldo Acreedor (Q)'].sum():,.2f}")

            b_xls2 = io.BytesIO()
            df_b.to_excel(b_xls2, index=False, engine='openpyxl')
            st.download_button("📥 Descargar Balance en Excel (.xlsx)", b_xls2.getvalue(), f"Balance_{anio_b}.xlsx")
        else:
            st.info("Sin registros en el período seleccionado.")
    ui_pdf_rango_fechas(
        empresa_id=selected_emp_id,
        empresa_nom=selected_empresa_info[1],
        empresa_nit=selected_empresa_info[2],
        tipo_reporte="balance_saldos",
        key_prefix="bsal"
    )
# ==========================================
# 15. BALANCE DE SITUACIÓN FINANCIERA (CLASIFICADO CON GANANCIA)
# ==========================================
elif selected_menu == "🏛️ Balance Situación Financiera":
    if not selected_emp_id: st.stop()
    st.title(f"🏛️ Balance de Situación Financiera — {selected_empresa_info[1]}")
    st.caption(f"Régimen Fiscal: {selected_empresa_info[3]}")

    engine = get_engine()
    df_anios_s = pd.read_sql_query("SELECT DISTINCT SUBSTRING(fecha FROM 1 FOR 4) AS anio FROM libro_diario WHERE empresa_id = %s ORDER BY anio DESC", engine, params=(str(selected_emp_id),))
    anios_s = df_anios_s['anio'].dropna().tolist() if not df_anios_s.empty else [str(datetime.now().year)]

    col_s1, col_s2, col_s3 = st.columns([2, 1.5, 1])
    modo_sit = col_s1.radio("Visualizar Situación Financiera por:", ["📅 Por Mes", "📆 Por Año", "🌐 Saldo Acumulado (Mes a Mes)"], horizontal=True, key="sit_modo_rad")
    anio_sit = col_s2.selectbox("Año Fiscal:", anios_s, key="sit_anio_sel")
    col_s3.color_picker("Color de Cabecera:", value="#1E3A8A", key="sit_col_pic")

    meses_nombres = {"01":"Enero", "02":"Febrero", "03":"Marzo", "04":"Abril", "05":"Mayo", "06":"Junio", "07":"Julio", "08":"Agosto", "09":"Septiembre", "10":"Octubre", "11":"Noviembre", "12":"Diciembre"}

    if modo_sit == "🌐 Saldo Acumulado (Mes a Mes)":
        q_sit_acum = """
            SELECT d.codigo_cuenta, d.nombre_cuenta, n.tipo,
                   SUBSTRING(d.fecha FROM 6 FOR 2) AS mes,
                   SUM(d.debe) AS tot_debe, SUM(d.haber) AS tot_haber
            FROM libro_diario d
            JOIN nomenclatura n ON d.codigo_cuenta = n.codigo AND d.empresa_id = n.empresa_id
            WHERE d.empresa_id = %s AND SUBSTRING(d.fecha FROM 1 FOR 4) = %s
            GROUP BY d.codigo_cuenta, d.nombre_cuenta, n.tipo, SUBSTRING(d.fecha FROM 6 FOR 2)
            ORDER BY d.codigo_cuenta
        """
        df_sit_raw = pd.read_sql_query(q_sit_acum, engine, params=(str(selected_emp_id), str(anio_sit)))

        if not df_sit_raw.empty:
            df_sit_raw['saldo'] = df_sit_raw.apply(
                lambda r: (r['tot_debe'] - r['tot_haber']) if r['tipo'] in ('Activo', 'Gasto', 'Costo') else (r['tot_haber'] - r['tot_debe']), axis=1
            )
            piv_sit = df_sit_raw[df_sit_raw['tipo'].isin(['Activo', 'Pasivo', 'Capital'])].pivot_table(
                index=['codigo_cuenta', 'nombre_cuenta', 'tipo'], columns='mes', values='saldo', aggfunc='sum', fill_value=0.0
            ).reset_index()
            for m_num in sorted(meses_nombres.keys()):
                if m_num not in piv_sit.columns: piv_sit[m_num] = 0.0

            cols_m = sorted(meses_nombres.keys())
            piv_sit['TOTAL ANUAL ACUMULADO (Q)'] = piv_sit[cols_m].sum(axis=1)

            fila_ganancia = {"codigo_cuenta": "3.2.01.01", "nombre_cuenta": "Ganancia Neta del Ejercicio (Después de ISR)", "tipo": "Capital"}
            for m_k in cols_m:
                sub_m = df_sit_raw[df_sit_raw['mes'] == m_k]
                ing_m = sub_m[sub_m['tipo'] == 'Ingreso']['saldo'].sum()
                gas_m = sub_m[sub_m['tipo'].isin(['Gasto', 'Costo'])]['saldo'].sum()
                ut_m = ing_m - gas_m
                imp_m, gan_m, _, _, _ = calcular_impuesto_renta(selected_empresa_info[3], ing_m, ut_m)
                fila_ganancia[m_k] = gan_m
            fila_ganancia['TOTAL ANUAL ACUMULADO (Q)'] = sum([fila_ganancia[m] for m in cols_m])

            piv_sit = pd.concat([piv_sit, pd.DataFrame([fila_ganancia])], ignore_index=True)
            piv_sit.rename(columns={'codigo_cuenta': 'Código', 'nombre_cuenta': 'Rubro / Cuenta', 'tipo': 'Clasificación'}, inplace=True)
            piv_sit.rename(columns=meses_nombres, inplace=True)
            st.dataframe(piv_sit, use_container_width=True)

            s_xls = io.BytesIO()
            piv_sit.to_excel(s_xls, index=False, engine='openpyxl')
            st.download_button("📥 Descargar Balance de Situación en Excel (.xlsx)", s_xls.getvalue(), f"Situacion_Financiera_{anio_sit}.xlsx")
        else:
            st.info("Sin registros en este ejercicio fiscal.")
    else:
        cond_sit = "d.empresa_id = %s AND SUBSTRING(d.fecha FROM 1 FOR 4) = %s"
        params_sit = [str(selected_emp_id), str(anio_sit)]
        periodo_label = f"Año Fiscal {anio_sit}"
        if modo_sit == "📅 Por Mes":
            mes_sit = st.selectbox("Seleccionar Mes:", list(meses_nombres.keys()), format_func=lambda x: f"{x} - {meses_nombres[x]}", key="sit_mes_sel")
            cond_sit += " AND SUBSTRING(d.fecha FROM 6 FOR 2) = %s"
            params_sit.append(mes_sit)
            periodo_label = f"{meses_nombres[mes_sit]} {anio_sit}"

        q_s_rep = f"""
            SELECT n.codigo, n.nombre, n.tipo,
                   SUM(d.debe) AS tot_debe, SUM(d.haber) AS tot_haber
            FROM libro_diario d
            JOIN nomenclatura n ON d.codigo_cuenta = n.codigo AND d.empresa_id = n.empresa_id
            WHERE {cond_sit}
            GROUP BY n.codigo, n.nombre, n.tipo
            ORDER BY n.codigo ASC
        """
        df_s_rep = pd.read_sql_query(q_s_rep, engine, params=tuple(params_sit))

        if not df_s_rep.empty:
            df_s_rep['Saldo'] = df_s_rep.apply(
                lambda r: (r['tot_debe'] - r['tot_haber']) if r['tipo'] in ('Activo', 'Gasto', 'Costo') else (r['tot_haber'] - r['tot_debe']), axis=1
            )
            tot_ing = df_s_rep[df_s_rep['tipo'] == 'Ingreso']['Saldo'].sum()
            tot_gas = df_s_rep[df_s_rep['tipo'].isin(['Gasto', 'Costo'])]['Saldo'].sum()
            ut_ant = tot_ing - tot_gas
            m_imp, ganancia_neta_sit, tasa_txt, reserva_legal_sit, _ = calcular_impuesto_renta(selected_empresa_info[3], tot_ing, ut_ant)

            activos = df_s_rep[df_s_rep['tipo'] == 'Activo'].copy()
            pasivos = df_s_rep[df_s_rep['tipo'] == 'Pasivo'].copy()
            capital = df_s_rep[df_s_rep['tipo'] == 'Capital'].copy()

            # Compensación automática de IVA al cierre mensual
            activos, pasivos = aplicar_compensacion_iva_balance(activos, pasivos)

            # Fecha de emisión independiente
            fecha_emision_bal = st.date_input("Fecha de emisión / firma del reporte:", value=date.today(), key="fec_emision_bal")
            tot_act = float(activos['Saldo'].sum())
            tot_pas = float(pasivos['Saldo'].sum()) + m_imp
if reserva_legal_sit > 0:
                capital = pd.concat([capital, pd.DataFrame([{
                    "codigo": "3.1.02.01", "nombre": "Reserva Legal (5%)", "tipo": "Capital", "Saldo": reserva_legal_sit
                }])], ignore_index=True)
            tot_pat = float(capital['Saldo'].sum()) + ganancia_neta_sit
    capital = pd.concat([capital, pd.DataFrame([{
        "codigo": "3.1.02.01", "nombre": "Reserva Legal (5%)", "tipo": "Capital", "Saldo": reserva_legal_sit
    }])], ignore_index=True)
            tot_pat = float(capital['Saldo'].sum()) + ganancia_neta_sit + reserva_legal_sit
            tot_pas_pat = tot_pas + tot_pat

            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Total ACTIVO", f"Q {tot_act:,.2f}")
            c2.metric("Total PASIVO", f"Q {tot_pas:,.2f}")
            c3.metric("Total PATRIMONIO (con Ganancia)", f"Q {tot_pat:,.2f}")
            diff_cuad = round(tot_act - tot_pas_pat, 2)
            c4.metric("Diferencia de Cuadratura", f"Q {diff_cuad:,.2f}", delta="Cuadrado ✅" if abs(diff_cuad) < 0.05 else "Revisar ⚠️")

            st.markdown("---")
            bal = armar_balance_situacion(activos, pasivos, capital, m_imp, ganancia_neta_sit, tasa_txt)
            f_ini_b, f_fin_b = periodo_fechas(anio_sit, mes_sit if modo_sit == "📅 Por Mes" else None)
            periodo_bal = f"Al {f_fin_b:%d/%m/%Y}"
            st.markdown(html_estado_financiero(bal["lineas"], "BALANCE DE SITUACIÓN FINANCIERA", selected_empresa_info[1], selected_empresa_info[2], periodo_bal, nivel=4),
                        unsafe_allow_html=True)
            df_sit_final = lineas_a_df(bal["lineas"])
            with st.expander("📋 Ver como tabla"):
                st.dataframe(df_sit_final, use_container_width=True)

            opts_bal = ui_opciones_impresion("bal")
            cert_bal = {"nombre": opts_bal["nombre"], "sat": opts_bal["sat"]} if opts_bal["incluir"] else None
            col_ds1, col_ds2 = st.columns(2)
            s_xls2 = io.BytesIO()
            df_sit_final.to_excel(s_xls2, index=False, engine='openpyxl')
            col_ds1.download_button("📥 Descargar Balance Situación en Excel (.xlsx)", s_xls2.getvalue(), f"Situacion_Financiera_{periodo_label}.xlsx")
            pdf_s = exportar_estado_financiero_pdf(bal["lineas"], "BALANCE DE SITUACIÓN FINANCIERA", selected_empresa_info[1], selected_empresa_info[2],
                                                   periodo_bal, opts_bal["folio"], cert_bal, nivel=4, fecha_cierre=fecha_emision_bal, tipo_cert="situacion")
            col_ds2.download_button("📄 Descargar Balance Situación en PDF", pdf_s, f"Situacion_Financiera_{periodo_label}.pdf", "application/pdf")
        else:
            st.info("Sin registros en este período.")
    ui_pdf_rango_fechas(
        empresa_id=selected_emp_id,
        empresa_nom=selected_empresa_info[1],
        empresa_nit=selected_empresa_info[2],
        tipo_reporte="balance_situacion",
        key_prefix="bsit"
    )

# ==========================================
# 16. ESTADO DE RESULTADOS (OFICIAL GUATEMALA)
# ==========================================
elif selected_menu == "📉 Estado de Resultados":
    if not selected_emp_id: st.stop()
    st.title(f"📉 Estado de Resultados Oficial — {selected_empresa_info[1]}")
    st.caption(f"Régimen Fiscal: {selected_empresa_info[3]}")

    engine = get_engine()
    df_anios_er = pd.read_sql_query("SELECT DISTINCT SUBSTRING(fecha FROM 1 FOR 4) AS anio FROM libro_diario WHERE empresa_id = %s ORDER BY anio DESC", engine, params=(str(selected_emp_id),))
    anios_er = df_anios_er['anio'].dropna().tolist() if not df_anios_er.empty else [str(datetime.now().year)]

    col_e1, col_e2, col_e3 = st.columns([2, 1.5, 1])
    modo_er = col_e1.radio("Visualizar Estado de Resultados por:", ["📅 Mes Específico", "📆 Año Completo", "🌐 Histórico Acumulado (Mes a Mes)"], horizontal=True, key="er_modo_rad")
    anio_er = col_e2.selectbox("Año Fiscal:", anios_er, key="er_anio_sel")
    col_e3.color_picker("Color de Cabecera:", value="#1E3A8A", key="er_col_pic")

    meses_nombres = {"01":"Enero", "02":"Febrero", "03":"Marzo", "04":"Abril", "05":"Mayo", "06":"Junio", "07":"Julio", "08":"Agosto", "09":"Septiembre", "10":"Octubre", "11":"Noviembre", "12":"Diciembre"}
    mes_er = None
    if modo_er == "📅 Mes Específico":
        mes_er = st.selectbox("Seleccionar Mes:", list(meses_nombres.keys()), index=hoy_gt().month - 1,
                              format_func=lambda x: f"{x} - {meses_nombres[x]}", key="er_mes_sel")

    q_er = """
        SELECT d.codigo_cuenta AS codigo, d.nombre_cuenta AS cuenta, n.tipo AS tipo,
               SUBSTRING(d.fecha FROM 6 FOR 2) AS mes,
               SUM(CASE WHEN n.tipo = 'Ingreso' THEN (d.haber - d.debe) ELSE (d.debe - d.haber) END) AS total_mov
        FROM libro_diario d
        JOIN nomenclatura n ON d.codigo_cuenta = n.codigo AND d.empresa_id = n.empresa_id
        WHERE d.empresa_id = %s AND SUBSTRING(d.fecha FROM 1 FOR 4) = %s AND n.tipo IN ('Ingreso', 'Costo', 'Gasto')
        GROUP BY d.codigo_cuenta, d.nombre_cuenta, n.tipo, SUBSTRING(d.fecha FROM 6 FOR 2)
        ORDER BY d.codigo_cuenta"""
    df_er = pd.read_sql_query(q_er, engine, params=(str(selected_emp_id), str(anio_er)))

    if df_er.empty:
        st.info("Sin operaciones registradas en este ejercicio fiscal.")
    else:
        df_er["total_mov"] = pd.to_numeric(df_er["total_mov"], errors="coerce").fillna(0.0)
        df_er["seccion"] = [seccion_er(c_, t_) for c_, t_ in zip(df_er["codigo"], df_er["tipo"])]
        regimen_er = selected_empresa_info[3]

        if (df_er["seccion"] == "COS").sum() == 0:
            _, df_v_pend, df_v_cero = obtener_diagnostico_conciliacion(selected_emp_id)
            if not df_v_pend.empty or not df_v_cero.empty:
                st.warning(f"⚠️ El **Costo de Ventas** aparece en Q 0.00 porque hay **{len(df_v_pend)} venta(s) sin descargar del Kárdex** y **{len(df_v_cero)} venta(s) con costo sin calcular**. Ve a **Kárdex → 🔄 Conciliar Inventario / Costo de Ventas** para actualizarlo.")

        if modo_er == "🌐 Histórico Acumulado (Mes a Mes)":
            cols_meses = sorted(meses_nombres.keys())
            vacio = {m: "" for m in cols_meses}
            filas = []

            def monto_sec(sec, m):
                return round(float(df_er[(df_er["seccion"] == sec) & (df_er["mes"] == m)]["total_mov"].sum()), 2)

            def fila_valores(concepto, valores):
                f = {"Concepto": concepto}
                f.update({m: valores[m] for m in cols_meses})
                f["TOTAL ACUMULADO (Q)"] = round(sum(valores[m] for m in cols_meses), 2)
                return f

            def bloque_sec(titulo, sec, total_txt):
                filas.append({"Concepto": titulo, **vacio, "TOTAL ACUMULADO (Q)": ""})
                sub = df_er[df_er["seccion"] == sec]
                cuentas = sorted({(r.codigo, r.cuenta) for r in sub.itertuples()}, key=lambda x: orden_codigo(x[0]))
                for cod_, cta_ in cuentas:
                    g = sub[(sub["codigo"] == cod_) & (sub["cuenta"] == cta_)]
                    filas.append(fila_valores(f"      {cta_}", {m: round(float(g[g["mes"] == m]["total_mov"].sum()), 2) for m in cols_meses}))
                filas.append(fila_valores(total_txt, {m: monto_sec(sec, m) for m in cols_meses}))

            ing_m = {m: monto_sec("ING", m) for m in cols_meses}
            oin_m = {m: monto_sec("OIN", m) for m in cols_meses}
            cos_m = {m: monto_sec("COS", m) for m in cols_meses}
            gas_m = {m: monto_sec("GAS", m) for m in cols_meses}
            oga_m = {m: monto_sec("OGA", m) for m in cols_meses}
            mar_m = {m: round(ing_m[m] - cos_m[m], 2) for m in cols_meses}
            ope_m = {m: round(mar_m[m] - gas_m[m], 2) for m in cols_meses}
            otr_m = {m: round(oin_m[m] - oga_m[m], 2) for m in cols_meses}
            ant_m = {m: round(ope_m[m] + otr_m[m], 2) for m in cols_meses}
            isr_m, net_m = {}, {}
            for m in cols_meses:
                isr_m[m], net_m[m], _, _, _ = calcular_impuesto_renta(regimen_er, ing_m[m] + oin_m[m], ant_m[m])

            bloque_sec("INGRESOS OPERACIONALES", "ING", "TOTAL INGRESOS OPERACIONALES (VENTAS Y SERVICIOS)")
            bloque_sec("COSTO DE VENTAS", "COS", "TOTAL COSTO DE VENTAS")
            filas.append(fila_valores("UTILIDAD BRUTA (GANANCIA / MARGEN BRUTO EN VENTAS)", mar_m))
            bloque_sec("GASTOS DE OPERACIÓN", "GAS", "TOTAL GASTOS DE OPERACIÓN")
            filas.append(fila_valores("UTILIDAD / PÉRDIDA EN OPERACIÓN", ope_m))
            if (df_er["seccion"].isin(["OIN", "OGA"])).any():
                bloque_sec("OTROS INGRESOS", "OIN", "TOTAL OTROS INGRESOS")
                bloque_sec("OTROS GASTOS Y GASTOS FINANCIEROS", "OGA", "TOTAL OTROS GASTOS")
                filas.append(fila_valores("NETO OTROS INGRESOS Y GASTOS", otr_m))
            filas.append(fila_valores("UTILIDAD / PÉRDIDA ANTES DE ISR", ant_m))
            filas.append(fila_valores(f"(-) IMPUESTO SOBRE LA RENTA (ISR) — {regimen_er}", isr_m))
            filas.append(fila_valores("UTILIDAD / PÉRDIDA NETA DEL EJERCICIO", net_m))

            df_er_display = pd.DataFrame(filas).rename(columns=meses_nombres)
            st.dataframe(df_er_display, use_container_width=True)
            er_xls = io.BytesIO()
            df_er_display.to_excel(er_xls, index=False, engine='openpyxl')
            st.download_button("📥 Descargar Estado de Resultados Matricial en Excel (.xlsx)", er_xls.getvalue(), f"Estado_Resultados_Acumulado_{anio_er}.xlsx")
        else:
            df_p = df_er[df_er["mes"] == mes_er] if mes_er else df_er
            lbl_periodo = f"{meses_nombres[mes_er]} {anio_er}" if mes_er else f"Año Fiscal Completo {anio_er}"
            if df_p.empty:
                st.info("Sin operaciones registradas en el período.")
            else:
                res_er = armar_estado_resultados(df_p, regimen_er)
                f_ini, f_fin = periodo_fechas(anio_er, mes_er)
                periodo_txt = f"Período: {f_ini:%d/%m/%Y} al {f_fin:%d/%m/%Y}"
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("(+) Ingresos Operacionales", f"Q {res_er['ing']:,.2f}")
                c2.metric("(=) Margen Bruto en Ventas", f"Q {res_er['margen']:,.2f}")
                c3.metric(f"(-) ISR ({res_er['tasa_desc']})", f"Q {res_er['isr']:,.2f}")
                c4.metric("(=) Utilidad / Pérdida Neta", f"Q {res_er['neta']:,.2f}", delta="Utilidad" if res_er['neta'] >= 0 else "Pérdida")

                st.markdown("---")
                st.markdown(html_estado_financiero(res_er["lineas"], "ESTADO DE RESULTADOS", selected_empresa_info[1], selected_empresa_info[2], periodo_txt, nivel=4),
                            unsafe_allow_html=True)
                df_er_vert = lineas_a_df(res_er["lineas"])
                with st.expander("📋 Ver como tabla"):
                    st.dataframe(df_er_vert, use_container_width=True)

                opts_er = ui_opciones_impresion("er")
                cert_er = {"nombre": opts_er["nombre"], "sat": opts_er["sat"]} if opts_er["incluir"] else None
                col_de1, col_de2 = st.columns(2)
                er_xls2 = io.BytesIO()
                df_er_vert.to_excel(er_xls2, index=False, engine='openpyxl')
                col_de1.download_button("📥 Descargar Estado de Resultados en Excel (.xlsx)", er_xls2.getvalue(), f"Estado_Resultados_{lbl_periodo}.xlsx")
                pdf_er = exportar_estado_financiero_pdf(res_er["lineas"], "ESTADO DE RESULTADOS", selected_empresa_info[1], selected_empresa_info[2],
                                                        periodo_txt, opts_er["folio"], cert_er, nivel=4, fecha_cierre=f_fin, tipo_cert="resultados")
                col_de2.download_button("📄 Descargar Estado de Resultados en PDF", pdf_er, f"Estado_Resultados_{lbl_periodo}.pdf", "application/pdf")
    ui_pdf_rango_fechas(
        empresa_id=selected_emp_id,
        empresa_nom=selected_empresa_info[1],
        empresa_nit=selected_empresa_info[2],
        tipo_reporte="estado_resultados",
        key_prefix="eres"
    )
# ==========================================
# 17. NOMENCLATURA CONTABLE
# ==========================================
elif selected_menu == "🗂️ Nomenclatura Contable":
    if not selected_emp_id: st.stop()
    st.title(f"🗂️ Nomenclatura Contable — {selected_empresa_info[1]}")
    st.caption("Estructura: 1 Activo (1.1 Corriente, 1.2 No Corriente) · 2 Pasivo (2.1 Corriente, 2.2 No Corriente) · 3 Patrimonio / Capital · 4 Ingresos · 5 Costos (5.1 Costo de Ventas) · 6 Gastos (6.1 Gastos de Operación)")
    df_nom = pd.read_sql_query("SELECT codigo, nombre, tipo FROM nomenclatura WHERE empresa_id = %s ORDER BY codigo", get_engine(), params=(str(selected_emp_id),))

    if not df_nom.empty:
        df_nom = df_nom.sort_values("codigo", key=lambda s: s.map(orden_codigo)).reset_index(drop=True)
        df_nom["Grupo"] = [grupo_cuenta(c_)[0] for c_ in df_nom["codigo"]]
        df_nom["Subgrupo"] = [grupo_cuenta(c_)[1] for c_ in df_nom["codigo"]]
        df_nom = df_nom.rename(columns={'codigo': 'Código', 'nombre': 'Nombre de Cuenta', 'tipo': 'Tipo'})
        st.dataframe(df_nom[["Grupo", "Subgrupo", "Código", "Nombre de Cuenta", "Tipo"]], use_container_width=True)

    with st.expander("➕ Crear Nueva Cuenta Contable"):
        with st.form("form_nueva_cta"):
            c1, c2, c3 = st.columns(3)
            cod_c = c1.text_input("Código (ej: 6.1.01.06)")
            nom_c = c2.text_input("Nombre de Cuenta")
            tip_c = c3.selectbox("Clasificación:", ["Activo", "Pasivo", "Capital", "Ingreso", "Costo", "Gasto"])
            if st.form_submit_button("Guardar Cuenta", type="primary"):
                cod_n = cod_c.strip()
                if not cod_n or not nom_c.strip():
                    st.error("Código y nombre son obligatorios.")
                elif not re.fullmatch(r"[1-6](\.\d+)+", cod_n):
                    st.error("El código debe iniciar con 1 a 6 y usar puntos, por ejemplo 6.1.01.06.")
                elif TIPO_POR_GRUPO.get(cod_n[:1]) != tip_c:
                    st.error(f"El código {cod_n} pertenece al grupo «{GRUPOS_CUENTA[cod_n[:1]]}»: su clasificación debe ser «{TIPO_POR_GRUPO[cod_n[:1]]}».")
                else:
                    conn = get_db_connection(); c = conn.cursor()
                    c.execute("SELECT 1 FROM nomenclatura WHERE empresa_id = %s AND codigo = %s", (str(selected_emp_id), cod_n))
                    if c.fetchone():
                        conn.close()
                        st.error("Ya existe una cuenta con ese código.")
                    else:
                        c.execute("INSERT INTO nomenclatura (empresa_id, codigo, nombre, tipo) VALUES (%s, %s, %s, %s)",
                                  (str(selected_emp_id), cod_n, nom_c.strip(), tip_c))
                        conn.commit(); conn.close()
                        st.cache_data.clear()
                        st.success("Cuenta agregada exitosamente."); st.rerun()

    if is_admin:
        with st.expander("🛠️ Estructura formal: completar cuentas y migrar (Administrador)"):
            if st.session_state.get("nom_flash"):
                st.success(st.session_state.pop("nom_flash"))
            vp = vista_previa_migracion(selected_emp_id)
            st.markdown(f"- Cuentas antiguas de gasto `5.1.02.xx` por renumerar a `6.1.01.xx`: **{len(vp['cuentas_gasto'])}** ({vp['lineas_gasto']} líneas del Libro Diario)")
            st.markdown(f"- Compras registradas directamente en `5.1.01.01` (para que el Costo de Ventas quede solo con lo descargado del Kárdex): **{vp['lineas_compras_5101']}** líneas")
            st.markdown(f"- Cuentas de la estructura formal que faltan: **{len(vp['faltantes'])}**" + (f" ({', '.join(vp['faltantes'])})" if vp['faltantes'] else ""))
            reclas = st.checkbox("Reclasificar las compras registradas en 5.1.01.01 hacia 6.1.01.05 «Compras Directas a Gasto»", value=True, key="nom_reclas")
            ca, cb = st.columns(2)
            if ca.button("➕ Solo completar cuentas faltantes", key="nom_btn_completar"):
                try:
                    n_nuevas = completar_nomenclatura(selected_emp_id)
                    st.session_state["nom_flash"] = f"✅ Se agregaron {n_nuevas} cuenta(s) de la estructura formal."
                    st.rerun()
                except Exception as err:
                    st.error(f"❌ No se pudo completar la nomenclatura: {err}")
            confirmar = st.checkbox("Entiendo que la migración modifica códigos en nomenclatura, Libro Diario y facturas, y ya tengo respaldo de la base de datos.", key="nom_confirmar")
            if cb.button("🔄 Migrar a la estructura formal", type="primary", key="nom_btn_migrar"):
                if not confirmar:
                    st.error("Marca la casilla de confirmación antes de migrar.")
                else:
                    try:
                        r_m = migrar_nomenclatura(selected_emp_id, reclasificar_compras=reclas)
                        st.session_state["nom_flash"] = (f"✅ Migración lista: {len(r_m['renumeradas'])} cuenta(s) renumerada(s), {r_m['lineas_diario']} línea(s) del Libro Diario, "
                                                         f"{r_m['facturas']} factura(s), {r_m['compras_reclasificadas']} compra(s) reclasificada(s), {r_m['cuentas_nuevas']} cuenta(s) nueva(s)."
                                                         + (f" Omitidas: {', '.join(r_m['omitidas'])}." if r_m['omitidas'] else ""))
                        st.rerun()
                    except Exception as err:
                        st.error(f"❌ La migración no se aplicó (no se modificó nada): {err}")

# ==========================================
# 18. CONTROL DE USUARIOS (ADMIN) — CON EDICIÓN Y ASIGNACIÓN DE EMPRESAS
# ==========================================
elif selected_menu == "👤 Control de Usuarios (Admin)":
    if not is_admin: st.error("Acceso restringido."); st.stop()
    st.title("👤 Control de Usuarios del Sistema")

    engine = get_engine()
    df_users = pd.read_sql_query("SELECT id, username, name, email, role, status, assigned_empresas FROM users ORDER BY name", engine)
    df_emp_all = pd.read_sql_query("SELECT id, nombre, nit FROM empresas ORDER BY nombre", engine)

    mapa_emp = {r['id']: f"{r['nombre']} (NIT: {r['nit']})" for _, r in df_emp_all.iterrows()}

    def nombres_empresas_usuario(asig, rol):
        a = str(asig or "").strip()
        if str(rol) == "admin" or a == "all":
            return "Todas las empresas"
        ids_u = [x.strip() for x in a.split(",") if x.strip()]
        return ", ".join(mapa_emp.get(i, f"(empresa eliminada: {i})") for i in ids_u) or "— Sin empresas asignadas —"

    if not df_users.empty:
        df_users_vista = df_users.copy()
        df_users_vista["Empresas con acceso"] = df_users_vista.apply(lambda r: nombres_empresas_usuario(r['assigned_empresas'], r['role']), axis=1)
        df_users_vista = df_users_vista.drop(columns=["id", "assigned_empresas"]).rename(columns={
            'username': 'Usuario', 'name': 'Nombre', 'email': 'Correo', 'role': 'Rol', 'status': 'Estado'
        })
        st.dataframe(df_users_vista, use_container_width=True)
    else:
        st.info("No hay usuarios registrados.")

    t_edit_u, t_new_u = st.tabs(["✏️ Editar Usuario / Accesos a Empresas", "➕ Crear Usuario"])

    with t_edit_u:
        if df_users.empty:
            st.info("No hay usuarios para editar.")
        else:
            sel_uid = st.selectbox(
                "Selecciona el usuario a modificar:", df_users['id'].tolist(),
                format_func=lambda x: f"@{df_users[df_users['id']==x]['username'].values[0]} — {df_users[df_users['id']==x]['name'].values[0]}",
                key="usr_edit_sel"
            )
            ru = df_users[df_users['id'] == sel_uid].iloc[0]
            asig_actual = str(ru['assigned_empresas'] or "").strip()
            ids_actuales = [] if asig_actual == "all" else [x.strip() for x in asig_actual.split(",") if x.strip() and x.strip() in mapa_emp]

            roles_op = ["operador", "admin"]
            if ru['role'] and ru['role'] not in roles_op:
                roles_op.append(ru['role'])
            estados_op = ["active", "inactive"]
            if ru['status'] and ru['status'] not in estados_op:
                estados_op.append(ru['status'])

            with st.form(f"form_edit_user_{sel_uid}"):
                e1, e2 = st.columns(2)
                e_name = e1.text_input("Nombre completo *", value=str(ru['name'] or ""), key=f"eu_name_{sel_uid}")
                e_email = e2.text_input("Correo", value=str(ru['email'] or ""), key=f"eu_email_{sel_uid}")
                e3, e4 = st.columns(2)
                e_role = e3.selectbox("Rol:", roles_op, index=roles_op.index(ru['role']) if ru['role'] in roles_op else 0, key=f"eu_role_{sel_uid}")
                e_status = e4.selectbox("Estado:", estados_op, index=estados_op.index(ru['status']) if ru['status'] in estados_op else 0, key=f"eu_status_{sel_uid}")

                st.markdown("**Acceso a empresas**")
                e_todas = st.checkbox("Acceso a TODAS las empresas", value=(asig_actual == "all"), key=f"eu_todas_{sel_uid}")
                e_emps = st.multiselect("O selecciona las empresas específicas:", list(mapa_emp.keys()), default=ids_actuales,
                                        format_func=lambda i: mapa_emp[i], key=f"eu_emps_{sel_uid}")
                st.caption("Los usuarios con rol admin ven todas las empresas. Los cambios aplican de inmediato, sin que el usuario tenga que volver a iniciar sesión.")

                e_pass = st.text_input("Nueva contraseña (dejar vacío para no cambiarla)", type="password", key=f"eu_pass_{sel_uid}")

                if st.form_submit_button("💾 Guardar Cambios del Usuario", type="primary"):
                    es_yo = str(ru['username']).lower() == str(curr_u['username']).lower()
                    if not e_name.strip():
                        st.error("El nombre es obligatorio.")
                    elif e_pass and len(e_pass) < 8:
                        st.error("La nueva contraseña debe tener al menos 8 caracteres.")
                    elif es_yo and (e_role != "admin" or e_status.lower() in STATUS_BLOQUEADOS):
                        st.error("No puedes quitarte tu propio rol de administrador ni desactivar tu propia cuenta.")
                    else:
                        try:
                            conn = get_db_connection()
                            c = conn.cursor()
                            if ru['role'] == "admin" and (e_role != "admin" or e_status.lower() in STATUS_BLOQUEADOS):
                                c.execute("SELECT COUNT(*) FROM users WHERE role = 'admin' AND id <> %s AND LOWER(COALESCE(status, 'active')) <> ALL(%s)",
                                          (sel_uid, list(STATUS_BLOQUEADOS)))
                                if c.fetchone()[0] == 0:
                                    conn.close()
                                    st.error("Debe quedar al menos un administrador activo en el sistema.")
                                    st.stop()
                            asig_nuevo = "all" if e_todas else ",".join(e_emps)
                            if e_pass:
                                c.execute("UPDATE users SET name = %s, email = %s, role = %s, status = %s, assigned_empresas = %s, password_hash = %s WHERE id = %s",
                                          (e_name.strip(), e_email.strip(), e_role, e_status, asig_nuevo, hash_password(e_pass), sel_uid))
                            else:
                                c.execute("UPDATE users SET name = %s, email = %s, role = %s, status = %s, assigned_empresas = %s WHERE id = %s",
                                          (e_name.strip(), e_email.strip(), e_role, e_status, asig_nuevo, sel_uid))
                            conn.commit()
                            conn.close()
                            st.cache_data.clear()
                            st.success(f"✅ Usuario @{ru['username']} actualizado.")
                            st.rerun()
                        except Exception as err:
                            try:
                                conn.rollback(); conn.close()
                            except Exception:
                                pass
                            st.error(f"❌ Error al actualizar el usuario: {err}")

    with t_new_u:
        with st.form("form_new_user"):
            n1, n2 = st.columns(2)
            n_user = n1.text_input("Usuario (sin espacios) *", key="nu_user")
            n_name = n2.text_input("Nombre completo *", key="nu_name")
            n3, n4 = st.columns(2)
            n_email = n3.text_input("Correo", key="nu_email")
            n_role = n4.selectbox("Rol:", ["operador", "admin"], key="nu_role")
            n5, n6 = st.columns(2)
            n_pass = n5.text_input("Contraseña (mín. 8 caracteres) *", type="password", key="nu_pass")
            n_pass2 = n6.text_input("Confirmar contraseña *", type="password", key="nu_pass2")
            n_todas = st.checkbox("Acceso a TODAS las empresas", value=False, key="nu_todas")
            n_emps = st.multiselect("O selecciona las empresas específicas:", list(mapa_emp.keys()), format_func=lambda i: mapa_emp[i], key="nu_emps")

            if st.form_submit_button("Crear Usuario", type="primary"):
                usuario_nuevo = n_user.strip()
                if not usuario_nuevo or not n_name.strip() or not n_pass:
                    st.error("Usuario, nombre y contraseña son obligatorios.")
                elif not re.fullmatch(r"[A-Za-z0-9._-]{3,30}", usuario_nuevo):
                    st.error("El usuario debe tener de 3 a 30 caracteres: letras, números, punto, guion o guion bajo.")
                elif len(n_pass) < 8:
                    st.error("La contraseña debe tener al menos 8 caracteres.")
                elif n_pass != n_pass2:
                    st.error("Las contraseñas no coinciden.")
                elif not n_todas and not n_emps and n_role != "admin":
                    st.error("Asigna al menos una empresa o marca acceso a todas.")
                elif not df_users.empty and usuario_nuevo.lower() in [str(x).lower() for x in df_users['username'].tolist()]:
                    st.error("Ya existe un usuario con ese nombre.")
                else:
                    try:
                        conn = get_db_connection()
                        c = conn.cursor()
                        c.execute("""
                            INSERT INTO users (id, username, password_hash, name, email, role, status, assigned_empresas, created_at)
                            VALUES (%s, %s, %s, %s, %s, %s, 'active', %s, %s)
                        """, (f"usr-{uuid.uuid4().hex[:12]}", usuario_nuevo, hash_password(n_pass), n_name.strip(), n_email.strip(),
                              n_role, "all" if n_todas else ",".join(n_emps), datetime.now().isoformat()))
                        conn.commit()
                        conn.close()
                        st.cache_data.clear()
                        st.success(f"✅ Usuario @{usuario_nuevo} creado.")
                        st.rerun()
                    except Exception as err:
                        try:
                            conn.rollback(); conn.close()
                        except Exception:
                            pass
                        st.error(f"❌ Error al crear el usuario: {err}")

# ==========================================
# 19. GESTIÓN DE EMPRESAS (ADMIN)
# ==========================================
elif selected_menu == "🏢 Gestión de Empresas (Admin)":
    if not is_admin: st.error("Acceso restringido."); st.stop()
    st.title("🏢 Gestión de Empresas")
    df_e = pd.read_sql_query("SELECT id, nombre, nit, regimen_isr FROM empresas ORDER BY nombre", get_engine())
    if not df_e.empty:
        df_e = df_e.rename(columns={
            'nombre': 'Razón Social',
            'nit': 'NIT',
            'regimen_isr': 'Régimen ISR'
        })
        st.dataframe(df_e, use_container_width=True)

    with st.expander("➕ Registrar Nueva Empresa"):
        with st.form("form_reg_empresa"):
            c1, c2, c3 = st.columns(3)
            nom_emp = c1.text_input("Nombre o Razón Social *")
            nit_emp = c2.text_input("NIT *")
            reg_emp = c3.selectbox("Régimen Fiscal:", ["Pequeño Contribuyente (5%)", "Opcional Simplificado (5% / 7%)", "General sobre Utilidades (25%)"])
            if st.form_submit_button("Guardar Empresa", type="primary"):
                if nom_emp.strip() and nit_emp.strip():
                    conn = get_db_connection(); c = conn.cursor()
                    emp_uid = f"emp-{int(datetime.now().timestamp())}"
                    c.execute("""
                        INSERT INTO empresas (id, nombre, nit, direccion, telefono, regimen_isr, actividad_economica, created_at)
                        VALUES (%s, %s, %s, 'Guatemala', '', %s, 'General', %s)
                    """, (emp_uid, nom_emp.strip(), nit_emp.strip().upper(), reg_emp, datetime.now().isoformat()))
                    conn.commit(); conn.close()
                    st.cache_data.clear()
                    sembrar_nomenclatura_inicial(emp_uid)
                    st.success("Empresa creada y configurada exitosamente."); st.rerun()
