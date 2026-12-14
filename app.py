import hashlib
import json
import math
import os
import re
from datetime import date, datetime
from io import BytesIO

import folium
import gspread
from google.oauth2.service_account import Credentials
from geopy.extra.rate_limiter import RateLimiter
from geopy.geocoders import Nominatim
import pandas as pd
import requests
import streamlit as st
from streamlit_folium import st_folium

# ---------------------------------------------------------------------------
# CONFIGURAZIONE PAGINA E COSTANTI
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="🌲 Report Giornaliero Aree di Sosta — Trentino Est",
    page_icon="🌲",
    layout="wide",
)

GEO_CACHE_FILE = os.path.join("data", "geocache.json")
ASSETS_DIR = "assets"
REPORT_SHEET_NAME = "report"

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

REPORT_COLUMNS = [
    "ID_Report",
    "Data",
    "Utente",
    "Squadra",
    "Sede_Partenza",
    "ID_Area",
    "Comune",
    "Nome_Area",
    "Lavorazioni",
    "Note",
    "Ordine_Visita",
    "Km_Giornalieri_Totali",
    "Rientro_In_Sede",
    "Timestamp_Invio",
]

LAVORAZIONI_DISPONIBILI = [
    "taglio erba",
    "controllo-rifiuti",
    "manutenzione arredi",
    "manutenzione staccionate",
    "spazzamento foglie",
]

LAVORAZIONI_META = {
    "taglio erba": {
        "emoji": "🌱",
        "label": "🌱 Taglio erba",
        "icon": os.path.join(ASSETS_DIR, "taglio_erba.svg"),
    },
    "controllo-rifiuti": {
        "emoji": "♻️",
        "label": "♻️ Controllo-rifiuti",
        "icon": os.path.join(ASSETS_DIR, "controllo_rifiuti.svg"),
    },
    "manutenzione arredi": {
        "emoji": "🪑",
        "label": "🪑 Manutenzione arredi",
        "icon": os.path.join(ASSETS_DIR, "manutenzione_arredi.svg"),
    },
    "manutenzione staccionate": {
        "emoji": "🪵",
        "label": "🪵 Manutenzione staccionate",
        "icon": os.path.join(ASSETS_DIR, "manutenzione_staccionate.svg"),
    },
    "spazzamento foglie": {
        "emoji": "🍂",
        "label": "🍂 Spazzamento foglie",
        "icon": os.path.join(ASSETS_DIR, "spazzamento_foglie.svg"),
    },
}

COMUNI_COORDS_FALLBACK = {
    "CANAZEI": (46.4769, 11.7725),
    "CASTELLO-MOLINA DI FIEMME": (46.2797, 11.4339),
    "CAVALESE": (46.2903, 11.4606),
    "MOENA": (46.3775, 11.6633),
    "PANCHIA' / ZIANO": (46.2861, 11.5644),
    "PREDAZZO": (46.3133, 11.6019),
    "SAN JAN DI FASSA": (46.4258, 11.6897),
    "SORAGA": (46.3958, 11.6675),
    "TESERO": (46.2897, 11.5117),
    "VILLE DI FIEMME": (46.3025, 11.4839),
    "VIGO DI FASSA": (46.4189, 11.6744),
    "CAPRIANA": (46.2619, 11.3364),
    "ZIANO": (46.2861, 11.5644),
    "MASI DI CAVALESE": (46.2825, 11.4647),
    "CANAL SAN BOVO": (46.1564, 11.7336),
    "IMER": (46.1503, 11.7944),
    "MEZZANO": (46.1558, 11.8092),
    "TRANSACQUA": (46.1764, 11.8306),
    "TONADICO": (46.1825, 11.8414),
    "SIROR": (46.1869, 11.8297),
    "SAGRON MIS": (46.1961, 11.9436),
    "PRIMIERO SAN MARTINO DI CASTROZZA": (46.1772, 11.8297),
    "BIENO": (46.0825, 11.5572),
    "BORGO VALSUGANA": (46.0522, 11.4553),
    "CASTEL IVANO": (46.0683, 11.5214),
    "CASTELLO TESINO": (46.0647, 11.6336),
    "PIEVE TESINO": (46.0692, 11.6114),
    "RONCHI VALSUGANA": (46.0694, 11.4361),
    "SCURELLE": (46.0653, 11.5067),
    "TELVE": (46.0717, 11.4806),
    "TORCEGNO": (46.0753, 11.4508),
    "GRIGNO": (46.0172, 11.6378),
    "NOVALEDO": (46.0231, 11.3669),
}


# ---------------------------------------------------------------------------
# CONNESSIONE GOOGLE SHEETS (LETTURA E SCRITTURA)
# ---------------------------------------------------------------------------
@st.cache_resource
def get_gspread_client() -> gspread.Client:
    creds = Credentials.from_service_account_info(
        dict(st.secrets["gcp_service_account"]),
        scopes=SCOPES,
    )
    return gspread.authorize(creds)


def get_spreadsheet_id() -> str:
    return st.secrets["sheet"]["spreadsheet_id"]


@st.cache_data(ttl=120)
def load_all_sheets() -> dict[str, pd.DataFrame]:
    gc = get_gspread_client()
    sh = gc.open_by_key(get_spreadsheet_id())
    sheets: dict[str, pd.DataFrame] = {}

    for ws in sh.worksheets():
        values = ws.get_all_values()
        if not values:
            sheets[ws.title] = pd.DataFrame()
            continue
        headers = values[0]
        rows = values[1:]
        df = pd.DataFrame(rows, columns=headers)
        df.replace("", pd.NA, inplace=True)
        for col in [
            "ID",
            "ID_originale",
            "Latitudine",
            "Longitudine",
            "Ordine_Visita",
            "Km_Giornalieri_Totali",
        ]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="ignore")
        sheets[ws.title] = df

    if REPORT_SHEET_NAME not in sheets:
        sheets[REPORT_SHEET_NAME] = pd.DataFrame(columns=REPORT_COLUMNS)

    return sheets


def append_report_rows_to_sheet(nuove_righe: list[dict]) -> None:
    """Accoda le nuove righe al tab 'report' del Google Sheet senza sovrascrivere i dati esistenti."""
    gc = get_gspread_client()
    sh = gc.open_by_key(get_spreadsheet_id())

    try:
        ws = sh.worksheet(REPORT_SHEET_NAME)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(
            title=REPORT_SHEET_NAME, rows=2000, cols=len(REPORT_COLUMNS)
        )
        ws.append_row(REPORT_COLUMNS, value_input_option="USER_ENTERED")

    existing_values = ws.get_all_values()
    if not existing_values:
        ws.append_row(REPORT_COLUMNS, value_input_option="USER_ENTERED")
        headers = REPORT_COLUMNS
    else:
        headers = existing_values[0]

    rows_to_append = [
        [
            str(riga.get(col, "")) if riga.get(col) is not None else ""
            for col in headers
        ]
        for riga in nuove_righe
    ]

    ws.append_rows(rows_to_append, value_input_option="USER_ENTERED")
    load_all_sheets.clear()


def overwrite_worksheet_df(sheet_name: str, df: pd.DataFrame) -> None:
    """Aggiorna un tab di configurazione (es. 'utenti' o una zona) su Google Sheets."""
    gc = get_gspread_client()
    sh = gc.open_by_key(get_spreadsheet_id())
    try:
        ws = sh.worksheet(sheet_name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(
            title=sheet_name,
            rows=max(100, len(df) + 10),
            cols=max(10, len(df.columns)),
        )

    df_clean = df.fillna("")
    payload = [df_clean.columns.tolist()] + df_clean.astype(str).values.tolist()
    ws.clear()
    ws.update(range_name="A1", values=payload, value_input_option="USER_ENTERED")
    load_all_sheets.clear()


def export_excel_bytes(sheets: dict[str, pd.DataFrame]) -> bytes:
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name[:31], index=False)
    return output.getvalue()


# ---------------------------------------------------------------------------
# FUNZIONI DI SUPPORTO
# ---------------------------------------------------------------------------
def find_col(
    df: pd.DataFrame, candidates: list[str], default: str | None = None
) -> str | None:
    cols_lower = {str(c).strip().lower(): c for c in df.columns}
    for cand in candidates:
        c_low = cand.strip().lower()
        if c_low in cols_lower:
            return cols_lower[c_low]
    for cand in candidates:
        c_low = cand.strip().lower()
        for orig_low, orig_col in cols_lower
