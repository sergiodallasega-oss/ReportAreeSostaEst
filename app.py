import os
import re
import json
import math
import hashlib
from datetime import date, datetime
from io import BytesIO

import pandas as pd
import requests
import streamlit as st
from geopy.geocoders import Nominatim
from geopy.extra.rate_limiter import RateLimiter
import folium
from streamlit_folium import st_folium

# ---------------------------------------------------------------------------
# CONFIGURAZIONE PAGINA E COSTANTI
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="🌲 Report Giornaliero Aree di Sosta — Trentino Est",
    page_icon="🌲",
    layout="wide",
)

DATA_FILE = os.path.join("data", "aree_sosta_trentino_est.xlsx")
GEO_CACHE_FILE = os.path.join("data", "geocache.json")
ASSETS_DIR = "assets"

LAVORAZIONI_DISPONIBILI = [
    "taglio erba",
    "controllo-rifiuti",
    "manutenzione arredi",
    "manutenzione staccionate",
    "spazzamento foglie",
]

LAVORAZIONI_META = {
    "taglio erba": {"emoji": "🌱", "label": "🌱 Taglio erba", "icon": os.path.join(ASSETS_DIR, "taglio_erba.svg")},
    "controllo-rifiuti": {"emoji": "♻️", "label": "♻️ Controllo-rifiuti", "icon": os.path.join(ASSETS_DIR, "controllo_rifiuti.svg")},
    "manutenzione arredi": {"emoji": "🪑", "label": "🪑 Manutenzione arredi", "icon": os.path.join(ASSETS_DIR, "manutenzione_arredi.svg")},
    "manutenzione staccionate": {"emoji": "🪵", "label": "🪵 Manutenzione staccionate", "icon": os.path.join(ASSETS_DIR, "manutenzione_staccionate.svg")},
    "spazzamento foglie": {"emoji": "🍂", "label": "🍂 Spazzamento foglie", "icon": os.path.join(ASSETS_DIR, "spazzamento_foglie.svg")},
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


def find_col(df: pd.DataFrame, candidates: list[str], default: str | None = None) -> str | None:
    cols_lower = {str(c).strip().lower(): c for c in df.columns}
    for cand in candidates:
        c_low = cand.strip().lower()
        if c_low in cols_lower:
            return cols_lower[c_low]
    for cand in candidates:
        c_low = cand.strip().lower()
        for orig_low, orig_col in cols_lower.items():
            if c_low in orig_low:
                return orig_col
    return default


def normalize_secret_value(val) -> str:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return ""
    if isinstance(val, (int, float)):
        if float(val).is_integer():
            return str(int(val))
        return str(val).strip()
    s = str(val).strip()
    if re.fullmatch(r"\d+\.0", s):
        return s[:-2]
    return s


def verify_password(plain_password: str, stored_hash: str) -> bool:
    plain_norm = normalize_secret_value(plain_password)
    stored_norm = normalize_secret_value(stored_hash)
    if not plain_norm or not stored_norm:
        return False
    if "$" in stored_norm:
        salt, digest = stored_norm.split("$", 1)
        check_1 = hashlib.sha256((salt + plain_norm).encode("utf-8")).hexdigest()
        check_2 = hashlib.sha256((plain_norm + salt).encode("utf-8")).hexdigest()
        return digest in (check_1, check_2)
    simple_sha = hashlib.sha256(plain_norm.encode("utf-8")).hexdigest()
    return plain_norm == stored_norm or simple_sha == stored_norm


def format_lavorazioni_con_emoji(lav_string: str) -> str:
    if not isinstance(lav_string, str) or not lav_string.strip():
        return "—"
    parti = [p.strip() for p in lav_string.split(",") if p.strip()]
    formattate = []
    for p in parti:
        meta = LAVORAZIONI_META.get(p.lower())
        if meta:
            formattate.append(f"{meta['emoji']} {p}")
        else:
            formattate.append(f"🛠️ {p}")
    return ", ".join(formattate)


def render_legenda_lavorazioni():
    st.markdown("##### 🎨 Legenda Lavorazioni")
    cols = st.columns(len(LAVORAZIONI_DISPONIBILI))
    for idx, lav in enumerate(LAVORAZIONI_DISPONIBILI):
        meta = LAVORAZIONI_META[lav]
        with cols[idx]:
            if os.path.exists(meta["icon"]):
                st.image(meta["icon"], width=36)
            st.caption(f"{meta['emoji']} **{lav}**")


def generate_next_report_id(df_rep: pd.DataFrame, data_report: date) -> str:
    prefix = f"REP-{data_report.strftime('%Y%m%d')}-"
    max_num = len(df_rep) if df_rep is not None else 0
    if df_rep is not None and not df_rep.empty and "ID_Report" in df_rep.columns:
        for val in df_rep["ID_Report"].dropna().astype(str):
            if val.startswith(prefix):
                tail = val[len(prefix):]
                if tail.isdigit():
                    max_num = max(max_num, int(tail))
    return f"{prefix}{max_num + 1:03d}"


def load_geocache() -> dict:
    if os.path.exists(GEO_CACHE_FILE):
        try:
            with open(GEO_CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_geocache(cache: dict) -> None:
    os.makedirs(os.path.dirname(GEO_CACHE_FILE), exist_ok=True)
    with open(GEO_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)


def parse_direct_coords(text: str) -> tuple[float, float] | None:
    if not isinstance(text, str):
        return None
    match = re.match(r"^\s*(-?\d{1,2}\.\d+)\s*[,;\s]\s*(-?\d{1,3}\.\d+)\s*$", text.strip())
    if match:
        lat, lon = float(match.group(1)), float(match.group(2))
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return lat, lon
    return None


def resolve_location(
    value: str,
    lat_col=None,
    lon_col=None,
    fallback_comune: str = ""
) -> tuple[float, float, str]:
    if pd.notna(lat_col) and pd.notna(lon_col):
        try:
            return float(lat_col), float(lon_col), "coordinate_excel"
        except ValueError:
            pass

    direct = parse_direct_coords(str(value))
    if direct is not None:
        return direct[0], direct[1], "coordinate_nella_cella"

    query = str(value).strip()
    cache = load_geocache()
    norm_key = query.upper()
    if norm_key in cache:
        lat, lon = cache[norm_key]
        return float(lat), float(lon), "cache_indirizzo"

    if query:
        try:
            geolocator = Nominatim(user_agent="trentino_est_aree_sosta_app_v10", timeout=5)
            geocode = RateLimiter(geolocator.geocode, min_delay_seconds=1.0)
            search_str = query if "italia" in query.lower() else f"{query}, Trentino-Alto Adige, Italia"
            loc = geocode(search_str)
            if loc:
                cache[norm_key] = [loc.latitude, loc.longitude]
                save_geocache(cache)
                return float(loc.latitude), float(loc.longitude), "geocoding_indirizzo"
        except Exception:
            pass

    comune_key = fallback_comune.strip().upper() if fallback_comune else norm_key
    for k, coords in COMUNI_COORDS_FALLBACK.items():
        if k in comune_key or comune_key in k:
            return coords[0], coords[1], "fallback_comune"

    return 46.1500, 11.6000, "fallback_generico"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    dist = 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return round(dist * 1.25, 2)


def calculate_route_km(waypoints: list[tuple[float, float]]) -> tuple[float, list[tuple[float, float]], str]:
    if len(waypoints) < 2:
        return 0.0, waypoints, "nessun_spostamento"

    coords_str = ";".join([f"{lon:.6f},{lat:.6f}" for lat, lon in waypoints])
    url = f"https://router.project-osrm.org/route/v1/driving/{coords_str}?overview=full&geometries=geojson"

    try:
        resp = requests.get(url, timeout=6)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("code") == "Ok" and data.get("routes"):
                route = data["routes"][0]
                dist_km = round(route["distance"] / 1000.0, 2)
                geom_coords = [(lat, lon) for lon, lat in route["geometry"]["coordinates"]]
                return dist_km, geom_coords, "OSRM (percorso stradale)"
    except Exception:
        pass

    total_km = 0.0
    for i in range(len(waypoints) - 1):
        total_km += haversine_km(
            waypoints[i][0], waypoints[i][1],
            waypoints[i + 1][0], waypoints[i + 1][1]
        )
    return round(total_km, 2), waypoints, "Stima geodetica (offline)"


def compute_trip_km_background(
    df_aree_source: pd.DataFrame,
    selected_area_ids: list,
    sede_partenza: str,
    lat_sede_cfg=None,
    lon_sede_cfg=None,
    sede_profilo: str = "",
    rientro_sede: bool = True,
) -> tuple[float, list[tuple[float, float]], str]:
    if not selected_area_ids:
        return 0.0, [], "nessuna_area"

    if sede_partenza.strip() == sede_profilo.strip():
        lat_sede, lon_sede, _ = resolve_location(sede_partenza, lat_sede_cfg, lon_sede_cfg, sede_partenza)
    else:
        lat_sede, lon_sede, _ = resolve_location(sede_partenza, None, None, sede_partenza)

    col_id = find_col(df_aree_source, ["ID", "Id", "Codice"], df_aree_source.columns[0])
    col_com = find_col(df_aree_source, ["Comune", "COMUNE"], "Comune")
    col_nom = find_col(df_aree_source, ["Nome", "Area", "Denominazione"], "Area")
    col_lat = find_col(df_aree_source, ["Latitudine", "Lat", "LAT"])
    col_lon = find_col(df_aree_source, ["Longitudine", "Lon", "Lng", "LON"])

    waypoints = [(lat_sede, lon_sede)]
    for aid in selected_area_ids:
        matches = df_aree_source[df_aree_source[col_id] == aid]
        if matches.empty:
            continue
        row_area = matches.iloc[0]
        com_val = str(row_area.get(col_com, "")) if col_com else ""
        nom_val = str(row_area.get(col_nom, aid)) if col_nom else str(aid)
        query_geo = f"{nom_val}, {com_val}".strip(", ")
        lat_val = row_area.get(col_lat) if col_lat else None
        lon_val = row_area.get(col_lon) if col_lon else None
        lat_a, lon_a, _ = resolve_location(query_geo, lat_val, lon_val, com_val)
        waypoints.append((lat_a, lon_a))

    if rientro_sede and len(waypoints) > 1:
        waypoints.append((lat_sede, lon_sede))

    return calculate_route_km(waypoints)


def load_all_sheets() -> dict[str, pd.DataFrame]:
    xls = pd.ExcelFile(DATA_FILE)
    sheets = {}
    for name in xls.sheet_names:
        sheets[name] = pd.read_excel(xls, sheet_name=name)
    return sheets


def save_all_sheets(sheets: dict[str, pd.DataFrame]) -> None:
    os.makedirs(os.path.dirname(DATA_FILE), exist_ok=True)
    with pd.ExcelWriter(DATA_FILE, engine="openpyxl") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name, index=False)


def export_excel_bytes(sheets: dict[str, pd.DataFrame]) -> bytes:
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name, index=False)
    return output.getvalue()


def get_zone_sheet_name(squadra: str, available_sheets: list[str]) -> str:
    s = str(squadra).strip().upper()
    candidates = {
        "C1": ["areesostaC1", "areesostac1", "AreeSostaC1"],
        "C2": ["areesostaC2", "areesostac2", "AreeSostaC2"],
        "C3": ["areesostaC3", "areesostac3", "AreeSostaC3"],
    }.get(s, [])
    for c in candidates:
        if c in available_sheets:
            return c
    for sh in available_sheets:
        if s and s.lower() in sh.lower():
            return sh
    return available_sheets[0] if available_sheets else ""


def get_all_zones_df(sheets: dict[str, pd.DataFrame]) -> pd.DataFrame:
    frames = []
    for z in ["areesostaC1", "areesostaC2", "areesostaC3"]:
        if z in sheets and not sheets[z].empty:
            temp = sheets[z].copy()
            temp["_Zona"] = z
            frames.append(temp)
    if not frames:
        return pd.DataFrame(columns=["ID", "Comune", "Nome", "Latitudine", "Longitudine", "_Zona"])
    return pd.concat(frames, ignore_index=True)


# ---------------------------------------------------------------------------
# GESTIONE STATO SESSIONE E LOGIN
# ---------------------------------------------------------------------------
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False
if "user_info" not in st.session_state:
    st.session_state.user_info = {}
if "form_reset_counter" not in st.session_state:
    st.session_state.form_reset_counter = 0
if "flash_success_msg" not in st.session_state:
    st.session_state.flash_success_msg = ""

sheets = load_all_sheets()
sheet_utenti_name = find_col(pd.DataFrame(columns=list(sheets.keys())), ["utenti", "Utenti"], "utenti")
df_utenti = sheets[sheet_utenti_name]

col_u_nome = find_col(df_utenti, ["Utente", "utente", "Username", "User"], df_utenti.columns[0])
col_u_pwd = find_col(df_utenti, ["Password_hash", "password_hash", "Password", "PIN", "Pin"], df_utenti.columns[1] if len(df_utenti.columns) > 1 else df_utenti.columns[0])
col_u_sq = find_col(df_utenti, ["Squadra", "squadra", "Zona"], df_utenti.columns[2] if len(df_utenti.columns) > 2 else col_u_nome)
col_u_ruolo = find_col(df_utenti, ["Ruolo", "ruolo", "Role"], df_utenti.columns[3] if len(df_utenti.columns) > 3 else col_u_nome)
col_u_sede = find_col(df_utenti, ["Sede", "sede", "Indirizzo"])
col_u_lat = find_col(df_utenti, ["Latitudine_Sede", "Lat_Sede", "Latitudine"])
col_u_lon = find_col(df_utenti, ["Longitudine_Sede", "Lon_Sede", "Longitudine"])

if not st.session_state.authenticated:
    st.title("🌲🏔️ Gestione Aree di Sosta — Trentino Est")
    st.subheader("🔐 Accesso Operatori e Amministrazione")

    col1, col2 = st.columns([1, 1])
    with col1:
        with st.form("login_form"):
            username = st.selectbox("👤 Seleziona Utente", options=df_utenti[col_u_nome].dropna().tolist())
            password = st.text_input("🔑 Password / PIN", type="password", placeholder="Inserisci PIN o password")
            submit_login = st.form_submit_button("🚀 Accedi", use_container_width=True)

            if submit_login:
                user_row = df_utenti[df_utenti[col_u_nome] == username].iloc[0]
                if verify_password(password, user_row[col_u_pwd]):
                    st.session_state.authenticated = True
                    st.session_state.user_info = user_row.to_dict()
                    st.session_state.flash_success_msg = ""
                    st.rerun()
                else:
                    st.error("❌ Password o PIN non valido. Riprova.")
    with col2:
        st.info(
            "**📌 Guida rapida:**\n"
            "- 👤 Seleziona il tuo account (`squadra_c1`, `squadra_c2`, `squadra_c3` o `Admin`).\n"
            "- 🗺️ Ogni squadra visualizza le aree di sosta della propria zona.\n"
            "- 📝 Compila le lavorazioni con le relative icone ed invia il report."
        )
    st.stop()

# ---------------------------------------------------------------------------
# UTENTE AUTENTICATO
# ---------------------------------------------------------------------------
user = st.session_state.user_info
utente_nome = str(user.get(col_u_nome, "Utente"))
squadra = str(user.get(col_u_sq, "")).strip().upper()
ruolo = str(user.get(col_u_ruolo, "")).strip().lower()
is_admin = (ruolo == "admin" or squadra == "EST" or "admin" in utente_nome.lower())
sede_utente = str(user.get(col_u_sede, "Borgo Valsugana (TN)")).strip() if col_u_sede else "Borgo Valsugana (TN)"
lat_sede_cfg = user.get(col_u_lat) if col_u_lat else None
lon_sede_cfg = user.get(col_u_lon) if col_u_lon else None

with st.sidebar:
    st.markdown(f"### 👤 {utente_nome}")
    st.markdown(f"- 🛡️ Squadra: **{squadra}**")
    st.markdown(f"- 🏷️ Ruolo: **{ruolo}**")
    if is_admin:
        st.markdown(f"- 📍 Sede: **{sede_utente}**")
    st.divider()

    excel_bytes = export_excel_bytes(sheets)
    st.download_button(
        label="📥 Scarica Excel Completo (.xlsx)",
        data=excel_bytes,
        file_name=f"aree_sosta_trentino_est_{date.today().isoformat()}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True,
    )

    if st.button("🚪 Esci (Logout)", use_container_width=True):
        st.session_state.authenticated = False
        st.session_state.user_info = {}
        st.session_state.flash_success_msg = ""
        st.rerun()

st.title("📋🌲 Report Giornaliero Manutenzione Aree di Sosta")

zone_sheets_all = [s for s in sheets.keys() if s.lower().startswith("areesosta")]
if not zone_sheets_all:
    zone_sheets_all = [s for s in sheets.keys() if s not in (sheet_utenti_name, "report_giornalieri")]

if is_admin:
    zona_selezionata = st.selectbox("🗺️ Seleziona Zona da visualizzare / rendicontare", zone_sheets_all)
else:
    zona_selezionata = get_zone_sheet_name(squadra, zone_sheets_all)
    st.caption(f"📍 Zona assegnata: **{zona_selezionata}** · 👷 Squadra **{squadra}**")

df_aree = sheets[zona_selezionata].copy()
col_a_id = find_col(df_aree, ["ID", "Id", "Codice"], df_aree.columns[0])
col_a_com = find_col(df_aree, ["Comune", "COMUNE"], df_aree.columns[1] if len(df_aree.columns) > 1 else df_aree.columns[0])
col_a_nom = find_col(df_aree, ["Nome", "Area", "Denominazione"], df_aree.columns[2] if len(df_aree.columns) > 2 else df_aree.columns[0])
col_a_lat = find_col(df_aree, ["Latitudine", "Lat", "LAT"])
col_a_lon = find_col(df_aree, ["Longitudine", "Lon", "Lng", "LON"])

df_aree[col_a_com] = df_aree[col_a_com].fillna("NON SPECIFICATO").astype(str).str.strip()
df_aree[col_a_nom] = df_aree[col_a_nom].fillna("").astype(str).str.strip()

if is_admin:
    tab_report, tab_storico, tab_admin = st.tabs([
        "📝 Nuovo Report Giornaliero",
        "📊 Storico Report & Km",
        "⚙️ Gestione Sedi & Coordinate",
    ])
else:
    tab_report, tab_storico = st.tabs([
        "📝 Nuovo Report Giornaliero",
        "📊 Storico Report Giornalieri",
    ])
    tab_admin = None

# ---------------------------------------------------------------------------
# TAB 1: NUOVO REPORT GIORNALIERO
# ---------------------------------------------------------------------------
with tab_report:
    if st.session_state.flash_success_msg:
        st.success(st.session_state.flash_success_msg)
        st.session_state.flash_success_msg = ""

    reset_id = st.session_state.form_reset_counter

    if is_admin:
        col_sx, col_dx = st.columns([1.2, 1])
    else:
        col_sx = st.container()
        col_dx = None

    aree_selezionate_dati = []

    with col_sx:
        st.subheader("📅 1. Data e Dettagli Giornata")
        if is_admin:
            c1, c2 = st.columns(2)
            with c1:
                data_report = st.date_input("🗓️ Data intervento", value=date.today(), key=f"data_report_{reset_id}")
            with c2:
                sede_partenza = st.text_input(
                    "📍 Sede di partenza (indirizzo o lat, lon)",
                    value=sede_utente,
                    key=f"sede_partenza_{reset_id}",
                )
            rientro_sede = st.checkbox("🔄 Includi rientro in sede nel calcolo dei Km", value=True, key=f"rientro_{reset_id}")
        else:
            data_report = st.date_input("🗓️ Data intervento", value=date.today(), key=f"data_report_{reset_id}")
            sede_partenza = sede_utente
            rientro_sede = True

        st.divider()
        render_legenda_lavorazioni()
        st.divider()

        st.subheader("🏡 2. Seleziona Aree per Comune e Inserisci Lavorazioni")
        comuni_ordinati = sorted(df_aree[col_a_com].unique().tolist())

        for comune in comuni_ordinati:
            df_comune = df_aree[df_aree[col_a_com] == comune].sort_values(by=col_a_nom)
            selezionate_in_comune = []

            for _, row_a in df_comune.iterrows():
                area_id = row_a[col_a_id]
                chk_key = f"chk_{reset_id}_{zona_selezionata}_{area_id}"
                if st.session_state.get(chk_key, False):
                    selezionate_in_comune.append(row_a)

            badge_count = f" · ✅ {len(selezionate_in_comune)} selezionate" if selezionate_in_comune else ""
            with st.expander(f"🏘️ **{comune}** ({len(df_comune)} aree){badge_count}", expanded=bool(selezionate_in_comune)):
                for _, row_a in df_comune.iterrows():
                    area_id = row_a[col_a_id]
                    nome_area = row_a[col_a_nom]
                    chk_key = f"chk_{reset_id}_{zona_selezionata}_{area_id}"
                    nota_key = f"nota_{reset_id}_{zona_selezionata}_{area_id}"

                    is_checked = st.checkbox(
                        f"📍 **[{area_id}]** {nome_area}",
                        key=chk_key,
                    )

                    if is_checked:
                        st.caption("🛠️ Seleziona le lavorazioni (solo icone):")
                        icon_pick_cols = st.columns(len(LAVORAZIONI_DISPONIBILI))
                        lav_scelte = []
                        for idx_l, l_code in enumerate(LAVORAZIONI_DISPONIBILI):
                            m_info = LAVORAZIONI_META[l_code]
                            btn_key = f"lav_icon_{reset_id}_{zona_selezionata}_{area_id}_{idx_l}"
                            with icon_pick_cols[idx_l]:
                                if os.path.exists(m_info["icon"]):
                                    st.image(m_info["icon"], width=40)
                                picked = st.checkbox(m_info["emoji"], key=btn_key)
                                if picked:
                                    lav_scelte.append(l_code)

                        nota_val = st.text_input(
                            "📝 Note (opzionale)",
                            key=nota_key,
                            placeholder="Es. erba alta, panchina...",
                        )

                        aree_selezionate_dati.append({
                            "row": row_a,
                            "lavorazioni": lav_scelte,
                            "note": nota_val,
                        })

        st.divider()
        if st.button("💾 Invia Report Giornaliero", type="primary", use_container_width=True):
            if not aree_selezionate_dati:
                st.warning("⚠️ Seleziona almeno un'area di sosta prima di inviare il report.")
            else:
                aree_senza_lav = [
                    f"[{item['row'][col_a_id]}] {item['row'][col_a_com]} — {item['row'][col_a_nom]}"
                    for item in aree_selezionate_dati
                    if not item["lavorazioni"]
                ]
                if aree_senza_lav:
                    st.warning("⚠️ Seleziona almeno una lavorazione per: " + ", ".join(aree_senza_lav))
                else:
                    selected_ids = [item["row"][col_a_id] for item in aree_selezionate_dati]
                    with st.spinner("⏳ Salvataggio report e calcolo percorso in background..."):
                        km_totali, _, _ = compute_trip_km_background(
                            df_aree_source=df_aree,
                            selected_area_ids=selected_ids,
                            sede_partenza=sede_partenza,
                            lat_sede_cfg=lat_sede_cfg,
                            lon_sede_cfg=lon_sede_cfg,
                            sede_profilo=sede_utente,
                            rientro_sede=rientro_sede,
                        )

                        df_rep = sheets.get("report_giornalieri", pd.DataFrame())
                        id_report = generate_next_report_id(df_rep, data_report)
                        timestamp_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                        nuove_righe = []
                        for ordine, item in enumerate(aree_selezionate_dati, start=1):
                            r_a = item["row"]
                            nuove_righe.append({
                                "ID_Report": id_report,
                                "Data": data_report.isoformat(),
                                "Utente": utente_nome,
                                "Squadra": squadra,
                                "Sede_Partenza": sede_partenza,
                                "ID_Area": r_a[col_a_id],
                                "Comune": r_a[col_a_com],
                                "Nome_Area": r_a[col_a_nom],
                                "Lavorazioni": ", ".join(item["lavorazioni"]),
                                "Note": item["note"],
                                "Ordine_Visita": ordine,
                                "Km_Giornalieri_Totali": km_totali,
                                "Rientro_In_Sede": "Sì" if rientro_sede else "No",
                                "Timestamp_Invio": timestamp_now,
                            })

                        df_rep_agg = pd.concat([df_rep, pd.DataFrame(nuove_righe)], ignore_index=True)
                        sheets["report_giornalieri"] = df_rep_agg
                        save_all_sheets(sheets)

                    st.session_state.form_reset_counter += 1
                    st.session_state.flash_success_msg = (
                        f"✅ Inserimento completato correttamente! Salvate {len(nuove_righe)} aree "
                        f"per il giorno {data_report.strftime('%d/%m/%Y')}. Puoi inserire una nuova giornata."
                    )
                    st.rerun()

    if is_admin and col_dx is not None:
        with col_dx:
            st.subheader("🗺️ Calcolo Percorso e Km (Solo Admin)")
            if not aree_selezionate_dati:
                st.info("ℹ️ Seleziona una o più aree a sinistra per visualizzare percorso e chilometri.")
            else:
                if sede_partenza.strip() == sede_utente.strip():
                    lat_sede, lon_sede, src_sede = resolve_location(sede_partenza, lat_sede_cfg, lon_sede_cfg, sede_partenza)
                else:
                    lat_sede, lon_sede, src_sede = resolve_location(sede_partenza, None, None, sede_partenza)

                waypoints = [(lat_sede, lon_sede)]
                tappe_dettaglio = [{
                    "Tappa": "🏠 Partenza (Sede)",
                    "Luogo": sede_partenza,
                    "Lat": lat_sede,
                    "Lon": lon_sede,
                    "Fonte": src_sede,
                }]

                for idx_t, item in enumerate(aree_selezionate_dati, start=1):
                    r_a = item["row"]
                    com_v = str(r_a.get(col_a_com, ""))
                    nom_v = str(r_a.get(col_a_nom, ""))
                    q_geo = f"{nom_v}, {com_v}".strip(", ")
                    lat_v = r_a.get(col_a_lat) if col_a_lat else None
                    lon_v = r_a.get(col_a_lon) if col_a_lon else None
                    lat_a, lon_a, src_a = resolve_location(q_geo, lat_v, lon_v, com_v)
                    waypoints.append((lat_a, lon_a))
                    tappe_dettaglio.append({
                        "Tappa": f"📍 Tappa {idx_t}",
                        "Luogo": f"{com_v} — {nom_v}",
                        "Lat": lat_a,
                        "Lon": lon_a,
                        "Fonte": src_a,
                    })

                if rientro_sede and len(waypoints) > 1:
                    waypoints.append((lat_sede, lon_sede))
                    tappe_dettaglio.append({
                        "Tappa": "🔄 Rientro (Sede)",
                        "Luogo": sede_partenza,
                        "Lat": lat_sede,
                        "Lon": lon_sede,
                        "Fonte": src_sede,
                    })

                km_tot, route_geom, metodo = calculate_route_km(waypoints)
                m1, m2 = st.columns(2)
                m1.metric("🛣️ Km Totali Stimati", f"{km_tot:.2f} km")
                m2.metric("📌 Aree Selezionate", f"{len(aree_selezionate_dati)}")
                st.caption(f"📡 Metodo: **{metodo}**")

                fmap = folium.Map(location=[lat_sede, lon_sede], zoom_start=11)
                folium.Marker(
                    [lat_sede, lon_sede],
                    popup=f"Sede: {sede_partenza}",
                    tooltip="Sede di partenza",
                    icon=folium.Icon(color="red", icon="home", prefix="fa"),
                ).add_to(fmap)

                for t in tappe_dettaglio[1:]:
                    if "Rientro" in t["Tappa"]:
                        continue
                    folium.Marker(
                        [t["Lat"], t["Lon"]],
                        popup=f"{t['Tappa']}: {t['Luogo']}",
                        tooltip=f"{t['Tappa']}: {t['Luogo']}",
                        icon=folium.Icon(color="green", icon="tree", prefix="fa"),
                    ).add_to(fmap)

                if len(route_geom) >= 2:
                    folium.PolyLine(route_geom, color="#1f77b4", weight=4, opacity=0.85).add_to(fmap)

                st_folium(fmap, height=340, use_container_width=True)

                with st.expander("🧭 Dettaglio coordinate tappe"):
                    st.dataframe(pd.DataFrame(tappe_dettaglio), use_container_width=True, hide_index=True)

# ---------------------------------------------------------------------------
# TAB 2: STORICO REPORT E MODIFICA
# ---------------------------------------------------------------------------
with tab_storico:
    df_rep = sheets.get("report_giornalieri", pd.DataFrame()).copy()

    if df_rep.empty:
        st.info("📭 Nessun report giornaliero ancora registrato.")
    else:
        if not is_admin:
            df_view = df_rep[df_rep["Utente"] == utente_nome].copy()
        else:
            df_view = df_rep.copy()

        if df_view.empty:
            st.info("📭 Non hai ancora inserito alcun report giornaliero.")
        else:
            df_view["Data_str"] = df_view["Data"].astype(str).str.slice(0, 10)
            giornate_disp = sorted(df_view["Data_str"].unique().tolist(), reverse=True)
            comuni_disp = ["Tutti i Comuni"] + sorted(df_view["Comune"].dropna().astype(str).unique().tolist())

            f1, f2 = st.columns(2)
            with f1:
                filtro_giornata = st.selectbox("📅 Filtra per giornata", options=["Tutte le giornate"] + giornate_disp)
            with f2:
                filtro_comune = st.selectbox("🏘️ Filtra per Comune", options=comuni_disp)

            df_filtrato = df_view.copy()
            if filtro_giornata != "Tutte le giornate":
                df_filtrato = df_filtrato[df_filtrato["Data_str"] == filtro_giornata]
            if filtro_comune != "Tutti i Comuni":
                df_filtrato = df_filtrato[df_filtrato["Comune"] == filtro_comune]

            if is_admin:
                df_uniche = df_filtrato.drop_duplicates(subset=["ID_Report"])
                k1, k2, k3 = st.columns(3)
                k1.metric("📅 Giornate Rendicontate", df_filtrato["Data_str"].nunique())
                k2.metric("🏡 Aree Lavorate", len(df_filtrato))
                k3.metric("🛣️ Km Totali", f"{df_uniche['Km_Giornalieri_Totali'].sum():.2f} km")
            else:
                k1, k2, k3 = st.columns(3)
                k1.metric("📅 Giornate Rendicontate", df_filtrato["Data_str"].nunique())
                k2.metric("🏡 Totale Aree Lavorate", len(df_filtrato))
                k3.metric("🏘️ Comuni Coinvolti", df_filtrato["Comune"].nunique())

            st.markdown("### 📑 Riepilogo Giornaliero")
            for g_day in sorted(df_filtrato["Data_str"].unique().tolist(), reverse=True):
                df_g = df_filtrato[df_filtrato["Data_str"] == g_day].sort_values(by=["ID_Report", "Ordine_Visita"])
                try:
                    g_label = datetime.strptime(g_day, "%Y-%m-%d").strftime("%d/%m/%Y")
                except Exception:
                    g_label = g_day

                with st.expander(f"📆 Giornata del **{g_label}** — {len(df_g)} interventi", expanded=(g_day == giornate_disp[0])):
                    tabella_g = pd.DataFrame({
                        "🏘️ Comune": df_g["Comune"],
                        "🏡 Area di Sosta": df_g.apply(lambda r: f"[{r['ID_Area']}] {r['Nome_Area']}", axis=1),
                        "🛠️ Lavorazioni Svolte": df_g["Lavorazioni"].apply(format_lavorazioni_con_emoji),
                        "📝 Note": df_g["Note"].fillna(""),
                        "👷 Operatore": df_g["Utente"],
                    })
                    st.dataframe(tabella_g, use_container_width=True, hide_index=True)

            st.divider()
            st.markdown("### ✏️ Modifica, Aggiungi o Cancella Interventi di una Giornata")
            giornata_edit = st.selectbox("🗓️ Seleziona la giornata da modificare", options=giornate_disp, key="sel_giornata_edit")
            mask_edit = (df_rep["Data"].astype(str).str.slice(0, 10) == giornata_edit)
            if not is_admin:
                mask_edit = mask_edit & (df_rep["Utente"] == utente_nome)

            df_day_rows = df_rep[mask_edit].copy().sort_values(by=["ID_Report", "Ordine_Visita"])

            if not df_day_rows.empty:
                st.caption("✏️ Puoi aggiornare le lavorazioni o le note, oppure spuntare **🗑️ Elimina** sulle righe da rimuovere.")
                modifiche_righe = []
                for idx_r, r_row in df_day_rows.iterrows():
                    with st.container(border=True):
                        c_a, c_b, c_c = st.columns([1.2, 1.5, 0.5])
                        with c_a:
                            st.markdown(f"**📍 [{r_row['ID_Area']}] {r_row['Nome_Area']}**")
                            st.caption(f"🏘️ {r_row['Comune']} · 🧾 `{r_row['ID_Report']}`")
                        with c_b:
                            lav_attuali = [x.strip() for x in str(r_row["Lavorazioni"]).split(",") if x.strip() in LAVORAZIONI_DISPONIBILI]
                            nuove_lav = st.multiselect(
                                "🛠️ Lavorazioni",
                                options=LAVORAZIONI_DISPONIBILI,
                                default=lav_attuali,
                                format_func=lambda x: LAVORAZIONI_META[x]["label"],
                                key=f"edit_lav_{giornata_edit}_{idx_r}",
                            )
                            nuova_nota = st.text_input(
                                "📝 Note",
                                value="" if pd.isna(r_row["Note"]) else str(r_row["Note"]),
                                key=f"edit_nota_{giornata_edit}_{idx_r}",
                            )
                        with c_c:
                            elimina_flag = st.checkbox("🗑️ Elimina", key=f"edit_del_{giornata_edit}_{idx_r}")

                        modifiche_righe.append({
                            "orig_index": idx_r,
                            "row_data": r_row,
                            "nuove_lav": nuove_lav,
                            "nuova_nota": nuova_nota,
                            "elimina": elimina_flag,
                        })

                if st.button("💾 Salva Modifiche Giornata", type="primary", key="btn_save_day_edits"):
                    righe_mancanti_lav = [m for m in modifiche_righe if not m["elimina"] and not m["nuove_lav"]]
                    if righe_mancanti_lav:
                        st.warning("⚠️ Ogni area non eliminata deve avere almeno una lavorazione selezionata.")
                    else:
                        df_new_rep = df_rep.copy()
                        indices_to_drop = [m["orig_index"] for m in modifiche_righe if m["elimina"]]
                        if indices_to_drop:
                            df_new_rep = df_new_rep.drop(index=indices_to_drop)

                        for m in modifiche_righe:
                            if not m["elimina"] and m["orig_index"] in df_new_rep.index:
                                df_new_rep.loc[m["orig_index"], "Lavorazioni"] = ", ".join(m["nuove_lav"])
                                df_new_rep.loc[m["orig_index"], "Note"] = m["nuova_nota"]

                        all_zones = get_all_zones_df(sheets)
                        imp_reports = df_new_rep[df_new_rep["Data"].astype(str).str.slice(0, 10) == giornata_edit]["ID_Report"].unique().tolist()
                        for rep_id in imp_reports:
                            sub_rep = df_new_rep[df_new_rep["ID_Report"] == rep_id].sort_values(by="Ordine_Visita")
                            if sub_rep.empty:
                                continue
                            first_r = sub_rep.iloc[0]
                            sede_r = str(first_r.get("Sede_Partenza", sede_utente))
                            rientro_r = str(first_r.get("Rientro_In_Sede", "Sì")).strip().lower() in ("sì", "si", "true", "1")
                            ids_seq = sub_rep["ID_Area"].tolist()
                            km_agg, _, _ = compute_trip_km_background(
                                df_aree_source=all_zones,
                                selected_area_ids=ids_seq,
                                sede_partenza=sede_r,
                                lat_sede_cfg=lat_sede_cfg,
                                lon_sede_cfg=lon_sede_cfg,
                                sede_profilo=sede_utente,
                                rientro_sede=rientro_r,
                            )
                            for ord_idx, r_idx in enumerate(sub_rep.index, start=1):
                                df_new_rep.loc[r_idx, "Ordine_Visita"] = ord_idx
                                df_new_rep.loc[r_idx, "Km_Giornalieri_Totali"] = km_agg

                        sheets["report_giornalieri"] = df_new_rep.reset_index(drop=True)
                        save_all_sheets(sheets)
                        st.session_state.flash_success_msg = f"✅ Modifiche alla giornata {giornata_edit} salvate correttamente!"
                        st.rerun()

            with st.expander("➕ Aggiungi Nuove Aree a Questa Giornata"):
                add_aree_labels = st.multiselect(
                    "🏡 Seleziona aree da aggiungere",
                    options=df_aree.apply(lambda r: f"[{r[col_a_id]}] {r[col_a_com]} — {r[col_a_nom]}", axis=1).tolist(),
                    key=f"add_areas_{giornata_edit}",
                )
                add_lavs = st.multiselect(
                    "🛠️ Lavorazioni svolte sulle aree aggiunte",
                    options=LAVORAZIONI_DISPONIBILI,
                    format_func=lambda x: LAVORAZIONI_META[x]["label"],
                    key=f"add_lavs_{giornata_edit}",
                )
                add_nota = st.text_input("📝 Note aggiuntive", key=f"add_nota_{giornata_edit}")

                if st.button("➕ Aggiungi alla Giornata", key=f"btn_add_to_day_{giornata_edit}"):
                    if not add_aree_labels or not add_lavs:
                        st.warning("⚠️ Seleziona almeno un'area e almeno una lavorazione da aggiungere.")
                    else:
                        df_new_rep = df_rep.copy()
                        existing_day = df_new_rep[df_new_rep["Data"].astype(str).str.slice(0, 10) == giornata_edit]
                        if not existing_day.empty:
                            rep_id_target = existing_day.iloc[0]["ID_Report"]
                            sede_target = str(existing_day.iloc[0].get("Sede_Partenza", sede_utente))
                            rientro_target = str(existing_day.iloc[0].get("Rientro_In_Sede", "Sì")).strip().lower() in ("sì", "si", "true", "1")
                            next_ord = int(existing_day["Ordine_Visita"].max()) + 1
                        else:
                            rep_id_target = generate_next_report_id(df_new_rep, datetime.strptime(giornata_edit, "%Y-%m-%d").date())
                            sede_target = sede_utente
                            rientro_target = True
                            next_ord = 1

                        righe_da_aggiungere = []
                        for lbl in add_aree_labels:
                            r_a = df_aree[df_aree.apply(lambda r: f"[{r[col_a_id]}] {r[col_a_com]} — {r[col_a_nom]}", axis=1) == lbl].iloc[0]
                            righe_da_aggiungere.append({
                                "ID_Report": rep_id_target,
                                "Data": giornata_edit,
                                "Utente": utente_nome,
                                "Squadra": squadra,
                                "Sede_Partenza": sede_target,
                                "ID_Area": r_a[col_a_id],
                                "Comune": r_a[col_a_com],
                                "Nome_Area": r_a[col_a_nom],
                                "Lavorazioni": ", ".join(add_lavs),
                                "Note": add_nota,
                                "Ordine_Visita": next_ord,
                                "Km_Giornalieri_Totali": 0.0,
                                "Rientro_In_Sede": "Sì" if rientro_target else "No",
                                "Timestamp_Invio": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            })
                            next_ord += 1

                        df_new_rep = pd.concat([df_new_rep, pd.DataFrame(righe_da_aggiungere)], ignore_index=True)
                        all_zones = get_all_zones_df(sheets)
                        sub_rep = df_new_rep[df_new_rep["ID_Report"] == rep_id_target].sort_values(by="Ordine_Visita")
                        km_agg, _, _ = compute_trip_km_background(
                            df_aree_source=all_zones,
                            selected_area_ids=sub_rep["ID_Area"].tolist(),
                            sede_partenza=sede_target,
                            lat_sede_cfg=lat_sede_cfg,
                            lon_sede_cfg=lon_sede_cfg,
                            sede_profilo=sede_utente,
                            rientro_sede=rientro_target,
                        )
                        for r_idx in sub_rep.index:
                            df_new_rep.loc[r_idx, "Km_Giornalieri_Totali"] = km_agg

                        sheets["report_giornalieri"] = df_new_rep
                        save_all_sheets(sheets)
                        st.session_state.flash_success_msg = f"✅ Aggiunte {len(righe_da_aggiungere)} aree alla giornata {giornata_edit}!"
                        st.rerun()

            st.divider()
            df_export = df_filtrato.drop(columns=["Data_str"], errors="ignore")
            if not is_admin:
                df_export = df_export.drop(columns=["Km_Giornalieri_Totali"], errors="ignore")
            csv_bytes = df_export.to_csv(index=False).encode("utf-8-sig")
            st.download_button(
                label="📄 Scarica Report Filtrato (CSV)",
                data=csv_bytes,
                file_name=f"report_aree_sosta_{utente_nome}_{date.today().isoformat()}.csv",
                mime="text/csv",
            )

# ---------------------------------------------------------------------------
# TAB 3 (SOLO ADMIN): GESTIONE SEDI E COORDINATE
# ---------------------------------------------------------------------------
if tab_admin is not None:
    with tab_admin:
        st.subheader("📍 Configurazione Sedi Operatori (Tab 'utenti')")
        cols_utenti_edit = [c for c in [col_u_nome, col_u_sq, col_u_ruolo, col_u_sede, col_u_lat, col_u_lon] if c and c in df_utenti.columns]
        edited_utenti = st.data_editor(
            df_utenti[cols_utenti_edit],
            use_container_width=True,
            hide_index=True,
            key="editor_utenti",
        )
        if st.button("💾 Aggiorna Sedi Utenti"):
            for col in [c for c in [col_u_sede, col_u_lat, col_u_lon] if c and c in edited_utenti.columns]:
                sheets[sheet_utenti_name][col] = edited_utenti[col]
            save_all_sheets(sheets)
            st.success("✅ Sedi utenti aggiornate con successo!")
            st.rerun()

        st.divider()
        st.subheader(f"🗺️ Anagrafica e Coordinate ({zona_selezionata})")
        edited_aree = st.data_editor(
            sheets[zona_selezionata],
            use_container_width=True,
            hide_index=True,
            key=f"editor_{zona_selezionata}",
        )
        if st.button(f"💾 Salva Modifiche {zona_selezionata}"):
            sheets[zona_selezionata] = edited_aree
            save_all_sheets(sheets)
            st.success(f"✅ Foglio {zona_selezionata} aggiornato!")
            st.rerun()
