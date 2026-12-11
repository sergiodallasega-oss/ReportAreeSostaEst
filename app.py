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
    page_title="Report Giornaliero Aree di Sosta - Trentino Est",
    page_icon="🌲",
    layout="wide",
)

DATA_FILE = os.path.join("data", "aree_sosta_trentino_est.xlsx")
GEO_CACHE_FILE = os.path.join("data", "geocache.json")

LAVORAZIONI_DISPONIBILI = [
    "taglio erba",
    "controllo-rifiuti",
    "manutenzione arredi",
    "manutenzione staccionate",
    "spazzamento foglie",
]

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
# FUNZIONI DI UTILITÀ: AUTENTICAZIONE, DATI E GEOLOCALIZZAZIONE
# ---------------------------------------------------------------------------
def verify_password(plain_password: str, stored_hash) -> bool:
    if stored_hash is None or (isinstance(stored_hash, float) and pd.isna(stored_hash)):
        return False
    stored_str = str(stored_hash).strip()
    if not stored_str or stored_str.lower() == "nan":
        return False
    # Se Excel legge un PIN numerico come float (es. "1111.0"), rimuove ".0"
    if stored_str.endswith(".0") and stored_str[:-2].isdigit():
        stored_str = stored_str[:-2]
    plain_clean = str(plain_password).strip()
    if "$" in stored_str:
        salt, digest = stored_str.split("$", 1)
        check_1 = hashlib.sha256((salt + plain_clean).encode("utf-8")).hexdigest()
        check_2 = hashlib.sha256((plain_clean + salt).encode("utf-8")).hexdigest()
        return digest in (check_1, check_2)
    simple_sha = hashlib.sha256(plain_clean.encode("utf-8")).hexdigest()
    return plain_clean == stored_str or simple_sha == stored_str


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
    """
    Riconosce se una stringa contiene già coordinate 'lat, lon' o 'lat; lon'
    (es. '46.2903, 11.4606').
    """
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
    """
    Risolve le coordinate (lat, lon, fonte) con la seguente priorità:
    1. Colonne numeriche esplicite (Latitudine_Sede / Longitudine_Sede o Latitudine / Longitudine)
    2. Stringa di coordinate dirette nella cella (es. '46.2903, 11.4606')
    3. Cache locale del geocoding
    4. Geocoding indirizzo tramite Nominatim (OpenStreetMap)
    5. Fallback sulle coordinate del Comune
    """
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
            geolocator = Nominatim(user_agent="trentino_est_aree_sosta_app_v2", timeout=5)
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


def load_all_sheets() -> dict[str, pd.DataFrame]:
    xls = pd.ExcelFile(DATA_FILE)
    sheets = {}
    for name in xls.sheet_names:
        sheets[name] = pd.read_excel(xls, sheet_name=name)
    return sheets


def save_all_sheets(sheets: dict[str, pd.DataFrame]) -> None:
    with pd.ExcelWriter(DATA_FILE, engine="openpyxl") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name, index=False)


def export_excel_bytes(sheets: dict[str, pd.DataFrame]) -> bytes:
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name, index=False)
    return output.getvalue()


def get_zone_sheet_name(squadra: str) -> str:
    s = str(squadra).strip().upper()
    if s == "C1":
        return "areesostaC1"
    if s == "C2":
        return "areesostaC2"
    if s == "C3":
        return "areesostaC3"
    return ""


# ---------------------------------------------------------------------------
# GESTIONE STATO SESSIONE E LOGIN
# ---------------------------------------------------------------------------
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False
    st.session_state.user_info = {}

sheets = load_all_sheets()
df_utenti = sheets["utenti"]

if not st.session_state.authenticated:
    st.title("🌲 Gestione Aree di Sosta — Trentino Est")
    st.subheader("Accesso Operatori e Amministrazione")

    col1, col2 = st.columns([1, 1])
    with col1:
        with st.form("login_form"):
            username = st.selectbox("Seleziona Utente", options=df_utenti["Utente"].tolist())
            password = st.text_input("PIN di accesso", type="password", placeholder="Inserisci il PIN (es. 1111)")
            submit_login = st.form_submit_button("Accedi", use_container_width=True)

            if submit_login:
                user_row = df_utenti[df_utenti["Utente"] == username].iloc[0]
                if verify_password(password, str(user_row["Password_hash"])):
                    st.session_state.authenticated = True
                    st.session_state.user_info = user_row.to_dict()
                    st.rerun()
                else:
                    st.error("Password non corretta. Riprova.")
    with col2:
        st.info('''**Istruzioni rapide:**
- Seleziona il tuo account (`squadra_c1`, `squadra_c2`, `squadra_c3` o `Admin`).
- Ogni squadra accede esclusivamente alle aree di sosta della propria zona.
- I chilometri giornalieri vengono calcolati partendo dalla **Sede** associata al tuo profilo (supporta sia coordinate GPS che indirizzo).''')
    st.stop()

# ---------------------------------------------------------------------------
# UTENTE AUTENTICATO
# ---------------------------------------------------------------------------
user = st.session_state.user_info
utente_nome = user["Utente"]
squadra = str(user["Squadra"]).strip().upper()
ruolo = str(user["Ruolo"]).strip().lower()
sede_utente = str(user.get("Sede", "Borgo Valsugana (TN)")).strip()
lat_sede_cfg = user.get("Latitudine_Sede")
lon_sede_cfg = user.get("Longitudine_Sede")

with st.sidebar:
    st.markdown(f"### 👤 {utente_nome}")
    st.markdown(f"- **Squadra:** `{squadra}`")
    st.markdown(f"- **Ruolo:** `{ruolo}`")
    st.markdown(f"- **Sede:** `{sede_utente}`")
    if pd.notna(lat_sede_cfg) and pd.notna(lon_sede_cfg):
        st.caption(f"Coord. Sede: `{lat_sede_cfg}, {lon_sede_cfg}`")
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
        st.rerun()

st.title("📋 Report Giornaliero Manutenzione Aree di Sosta")

if ruolo == "admin" or squadra == "EST":
    zone_disponibili = ["areesostaC1", "areesostaC2", "areesostaC3"]
    zona_selezionata = st.selectbox("Seleziona Zona da visualizzare/rendicontare", zone_disponibili)
else:
    zona_selezionata = get_zone_sheet_name(squadra)
    st.caption(f"Zona assegnata: **{zona_selezionata}** (Squadra {squadra})")

df_aree = sheets[zona_selezionata].copy()
df_aree["Label_Area"] = df_aree.apply(
    lambda r: f"[{r['ID']}] {r['Comune']} — {r['Nome']}", axis=1
)

is_admin_user = (ruolo == "admin" or squadra == "EST")

if is_admin_user:
    tab_report, tab_storico, tab_admin = st.tabs([
        "📝 Nuovo Report Giornaliero",
        "📊 Storico Report Giornalieri",
        "⚙️ Gestione Sedi & Coordinate"
    ])
else:
    tab_report, tab_storico = st.tabs([
        "📝 Nuovo Report Giornaliero",
        "📊 Storico Report Giornalieri"
    ])
    tab_admin = None

# ---------------------------------------------------------------------------
# FUNZIONE CALCOLO KM IN BACKGROUND
# ---------------------------------------------------------------------------
def compute_trip_km(
    sede_txt: str,
    lat_sede_val,
    lon_sede_val,
    aree_records: list,
    include_return: bool,
) -> tuple[float, list, list, str]:
    """Calcola i km stradali della giornata a partire dalla sede e dalle aree selezionate."""
    if sede_txt.strip() == sede_utente:
        lat_s, lon_s, src_s = resolve_location(sede_txt, lat_sede_val, lon_sede_val, sede_txt)
    else:
        lat_s, lon_s, src_s = resolve_location(sede_txt, None, None, sede_txt)

    pts = [(lat_s, lon_s)]
    dettaglio = [{
        "Tappa": "Partenza (Sede)",
        "Luogo": sede_txt,
        "Lat": lat_s,
        "Lon": lon_s,
        "Fonte_Coord": src_s,
    }]

    for idx, r_area in enumerate(aree_records, start=1):
        q_geo = f"{r_area['Nome']}, {r_area['Comune']}"
        lat_a, lon_a, src_a = resolve_location(
            q_geo,
            r_area.get("Latitudine"),
            r_area.get("Longitudine"),
            str(r_area["Comune"]),
        )
        pts.append((lat_a, lon_a))
        dettaglio.append({
            "Tappa": f"Tappa {idx}",
            "Luogo": f"{r_area['Comune']} - {r_area['Nome']}",
            "Lat": lat_a,
            "Lon": lon_a,
            "Fonte_Coord": src_a,
        })

    if include_return:
        pts.append((lat_s, lon_s))
        dettaglio.append({
            "Tappa": "Rientro (Sede)",
            "Luogo": sede_txt,
            "Lat": lat_s,
            "Lon": lon_s,
            "Fonte_Coord": src_s,
        })

    km_tot, geom, metodo = calculate_route_km(pts)
    return km_tot, geom, dettaglio, metodo


def reset_inserimento_giornaliero(zona_key: str, df_zone_aree: pd.DataFrame) -> None:
    """Azzera tutte le selezioni, le lavorazioni, le note e reimposta la data per una nuova giornata."""
    for _, r in df_zone_aree.iterrows():
        aid = r["ID"]
        for prefix in ("sel", "lav", "nota"):
            k = f"{prefix}_{zona_key}_{aid}"
            if k in st.session_state:
                del st.session_state[k]
    # Rimuove anche eventuali widget residui legati al form di inserimento
    for k in list(st.session_state.keys()):
        if k.startswith(("sel_", "lav_", "nota_")):
            del st.session_state[k]
    if "data_intervento_input" in st.session_state:
        del st.session_state["data_intervento_input"]


# ---------------------------------------------------------------------------
# TAB 1: COMPILAZIONE REPORT GIORNALIERO
# ---------------------------------------------------------------------------
with tab_report:
    # Mostra messaggio di conferma persistente dopo il rerun di azzeramento
    if st.session_state.get("report_saved_msg"):
        st.success(st.session_state["report_saved_msg"])
        st.balloons()
        del st.session_state["report_saved_msg"]

    if is_admin_user:
        col_sx, col_dx = st.columns([1.25, 1])
    else:
        col_sx = st.container()
        col_dx = None

    with col_sx:
        st.subheader("1. Dati dell'uscita")
        c1, c2 = st.columns(2)
        with c1:
            data_report = st.date_input(
                "Data intervento",
                value=date.today(),
                key="data_intervento_input",
            )
        with c2:
            if is_admin_user:
                sede_partenza = st.text_input(
                    "Sede di partenza (indirizzo o lat, lon)",
                    value=sede_utente,
                    help="Puoi inserire un indirizzo (es. Via Roma 1, Cavalese) oppure coordinate dirette (es. 46.2903, 11.4606)."
                )
            else:
                sede_partenza = sede_utente

        if is_admin_user:
            rientro_sede = st.checkbox("Includi rientro in sede nel calcolo dei Km giornalieri", value=True)
        else:
            rientro_sede = True

        st.subheader("2. Selezione Aree e Lavorazioni (raggruppate per Comune)")
        st.caption("Apri il Comune interessato, seleziona le aree visitate e indica le lavorazioni svolte.")

        comuni_ordinati = sorted(df_aree["Comune"].dropna().astype(str).unique().tolist())

        aree_selezionate_records = []
        lavorazioni_per_id = {}
        note_per_id = {}

        for comune in comuni_ordinati:
            df_comune = df_aree[df_aree["Comune"].astype(str) == comune]
            count_sel = sum(
                1 for _, r in df_comune.iterrows()
                if st.session_state.get(f"sel_{zona_selezionata}_{r['ID']}", False)
            )
            badge = f" — ✅ {count_sel} selezionate" if count_sel > 0 else ""

            with st.expander(f"📍 {comune} ({len(df_comune)} aree){badge}", expanded=(count_sel > 0)):
                for _, row_area in df_comune.iterrows():
                    area_id = row_area["ID"]
                    chk_key = f"sel_{zona_selezionata}_{area_id}"
                    selezionata = st.checkbox(
                        f"[{area_id}] {row_area['Nome']}",
                        key=chk_key,
                    )
                    if selezionata:
                        lavs = st.multiselect(
                            "Lavorazioni eseguite",
                            options=LAVORAZIONI_DISPONIBILI,
                            key=f"lav_{zona_selezionata}_{area_id}",
                        )
                        nota = st.text_input(
                            "Note / segnalazioni (opzionale)",
                            key=f"nota_{zona_selezionata}_{area_id}",
                            placeholder="Es. Cestino danneggiato, erba alta..."
                        )
                        aree_selezionate_records.append(row_area)
                        lavorazioni_per_id[area_id] = lavs
                        note_per_id[area_id] = nota
                        st.markdown("---")

        # Pulsante invio per utenti non-admin
        if not is_admin_user and aree_selezionate_records:
            st.divider()
            if st.button("💾 Salva Report Giornaliero", type="primary", use_container_width=True):
                aree_senza_lav = [
                    f"[{r['ID']}] {r['Comune']} — {r['Nome']}"
                    for r in aree_selezionate_records
                    if not lavorazioni_per_id.get(r["ID"])
                ]
                if aree_senza_lav:
                    st.warning(f"Seleziona almeno una lavorazione per: {', '.join(aree_senza_lav)}")
                else:
                    km_bg, _, _, _ = compute_trip_km(
                        sede_partenza, lat_sede_cfg, lon_sede_cfg, aree_selezionate_records, rientro_sede
                    )
                    df_rep = sheets.get("report_giornalieri", pd.DataFrame())
                    nuovo_id_base = len(df_rep) + 1
                    id_rep = f"REP-{data_report.strftime('%Y%m%d')}-{nuovo_id_base:03d}"
                    timestamp_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    nuove_righe = []

                    for idx, row_area in enumerate(aree_selezionate_records, start=1):
                        area_id = row_area["ID"]
                        nuove_righe.append({
                            "ID_Report": id_rep,
                            "Data": data_report.isoformat(),
                            "Utente": utente_nome,
                            "Squadra": squadra,
                            "Sede_Partenza": sede_partenza,
                            "ID_Area": area_id,
                            "Comune": row_area["Comune"],
                            "Nome_Area": row_area["Nome"],
                            "Lavorazioni": ", ".join(lavorazioni_per_id[area_id]),
                            "Note": note_per_id[area_id],
                            "Ordine_Visita": idx,
                            "Km_Giornalieri_Totali": km_bg,
                            "Rientro_In_Sede": "Sì" if rientro_sede else "No",
                            "Timestamp_Invio": timestamp_now,
                        })

                    df_rep_aggiornato = pd.concat([df_rep, pd.DataFrame(nuove_righe)], ignore_index=True)
                    sheets["report_giornalieri"] = df_rep_aggiornato
                    save_all_sheets(sheets)

                    n_aree = len(aree_selezionate_records)
                    reset_inserimento_giornaliero(zona_selezionata, df_aree)
                    st.session_state["report_saved_msg"] = (
                        f"✅ Inserimento completato correttamente! Registrato il report del **{data_report.strftime('%d/%m/%Y')}** "
                        f"({n_aree} aree). Tutti i campi sono stati azzerati per inserire una nuova giornata."
                    )
                    st.rerun()

    if is_admin_user and col_dx is not None:
        with col_dx:
            st.subheader("🗺️ Calcolo Percorso e Chilometri (Solo Admin)")
            if not aree_selezionate_records:
                st.info("Seleziona almeno un'area di sosta nei Comuni a sinistra per visualizzare percorso e chilometri.")
            else:
                km_totali, route_geom, tappe_dettaglio, metodo_calcolo = compute_trip_km(
                    sede_partenza, lat_sede_cfg, lon_sede_cfg, aree_selezionate_records, rientro_sede
                )
                lat_sede, lon_sede = tappe_dettaglio[0]["Lat"], tappe_dettaglio[0]["Lon"]

                m1, m2 = st.columns(2)
                m1.metric("Chilometri Totali Stimati", f"{km_totali:.2f} km")
                m2.metric("Aree Visitate", f"{len(aree_selezionate_records)}")
                st.caption(f"Metodo di calcolo: **{metodo_calcolo}**")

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

                with st.expander("Dettaglio coordinate utilizzate per le tappe"):
                    st.dataframe(pd.DataFrame(tappe_dettaglio), use_container_width=True, hide_index=True)

                st.divider()
                if st.button("💾 Salva Report Giornaliero", type="primary", use_container_width=True):
                    aree_senza_lav = [
                        f"[{r['ID']}] {r['Comune']} — {r['Nome']}"
                        for r in aree_selezionate_records
                        if not lavorazioni_per_id.get(r["ID"])
                    ]
                    if aree_senza_lav:
                        st.warning(f"Seleziona almeno una lavorazione per: {', '.join(aree_senza_lav)}")
                    else:
                        df_rep = sheets.get("report_giornalieri", pd.DataFrame())
                        nuovo_id_base = len(df_rep) + 1
                        id_rep = f"REP-{data_report.strftime('%Y%m%d')}-{nuovo_id_base:03d}"
                        timestamp_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        nuove_righe = []

                        for idx, row_area in enumerate(aree_selezionate_records, start=1):
                            area_id = row_area["ID"]
                            nuove_righe.append({
                                "ID_Report": id_rep,
                                "Data": data_report.isoformat(),
                                "Utente": utente_nome,
                                "Squadra": squadra,
                                "Sede_Partenza": sede_partenza,
                                "ID_Area": area_id,
                                "Comune": row_area["Comune"],
                                "Nome_Area": row_area["Nome"],
                                "Lavorazioni": ", ".join(lavorazioni_per_id[area_id]),
                                "Note": note_per_id[area_id],
                                "Ordine_Visita": idx,
                                "Km_Giornalieri_Totali": km_totali,
                                "Rientro_In_Sede": "Sì" if rientro_sede else "No",
                                "Timestamp_Invio": timestamp_now,
                            })

                        df_rep_aggiornato = pd.concat([df_rep, pd.DataFrame(nuove_righe)], ignore_index=True)
                        sheets["report_giornalieri"] = df_rep_aggiornato
                        save_all_sheets(sheets)

                        n_aree = len(aree_selezionate_records)
                        reset_inserimento_giornaliero(zona_selezionata, df_aree)
                        st.session_state["report_saved_msg"] = (
                            f"✅ Inserimento completato correttamente! Report del **{data_report.strftime('%d/%m/%Y')}** "
                            f"({n_aree} aree — {km_totali:.2f} km) salvato. Tutti i campi sono stati azzerati per una nuova giornata."
                        )
                        st.rerun()

# ---------------------------------------------------------------------------
# TAB 2: STORICO REPORT GIORNALIERI (SENZA KM, LEGGIBILE E MODIFICABILE)
# ---------------------------------------------------------------------------
with tab_storico:
    st.subheader("Storico Report Giornalieri")

    if st.session_state.get("storico_msg"):
        st.success(st.session_state["storico_msg"])
        del st.session_state["storico_msg"]

    df_rep = sheets.get("report_giornalieri", pd.DataFrame())

    if df_rep.empty:
        st.info("Nessun report giornaliero ancora registrato.")
    else:
        if not is_admin_user:
            df_rep_view = df_rep[df_rep["Utente"] == utente_nome].copy()
        else:
            df_rep_view = df_rep.copy()

        if df_rep_view.empty:
            st.info("Non hai ancora inserito report giornalieri.")
        else:
            # KPI essenziali senza Km
            n_giornate = df_rep_view["Data"].nunique()
            n_interventi = len(df_rep_view)
            n_comuni = df_rep_view["Comune"].nunique()

            k1, k2, k3 = st.columns(3)
            k1.metric("Giornate Rendicontate", n_giornate)
            k2.metric("Totale Aree Lavorate", n_interventi)
            k3.metric("Comuni Coinvolti", n_comuni)

            st.divider()

            # Filtri rapidi per consultazione immediata
            f1, f2 = st.columns([1, 1])
            with f1:
                date_disponibili = sorted(df_rep_view["Data"].astype(str).unique().tolist(), reverse=True)
                filtro_data = st.selectbox(
                    "Filtra per giornata",
                    options=["Tutte le giornate"] + date_disponibili,
                    index=0,
                )
            with f2:
                comuni_storico = sorted(df_rep_view["Comune"].dropna().astype(str).unique().tolist())
                filtro_comune = st.selectbox(
                    "Filtra per Comune",
                    options=["Tutti i Comuni"] + comuni_storico,
                    index=0,
                )

            df_filtrato = df_rep_view.copy()
            if filtro_data != "Tutte le giornate":
                df_filtrato = df_filtrato[df_filtrato["Data"].astype(str) == filtro_data]
            if filtro_comune != "Tutti i Comuni":
                df_filtrato = df_filtrato[df_filtrato["Comune"].astype(str) == filtro_comune]

            # Vista riepilogativa raggruppata per giornata (facilmente interpretabile)
            st.markdown("### 📅 Riepilogo per Giornata")
            for giorno in sorted(df_filtrato["Data"].astype(str).unique().tolist(), reverse=True):
                df_g = df_filtrato[df_filtrato["Data"].astype(str) == giorno].sort_values(
                    by=["Ordine_Visita", "Comune", "Nome_Area"]
                )
                squadre_g = ", ".join(sorted(df_g["Squadra"].astype(str).unique().tolist()))
                with st.expander(
                    f"🗓️ {giorno} — {len(df_g)} aree lavorate (Squadra: {squadre_g})",
                    expanded=(filtro_data != "Tutte le giornate"),
                ):
                    tabella_leggibile = df_g[["Comune", "Nome_Area", "Lavorazioni", "Note", "Utente"]].rename(
                        columns={
                            "Comune": "Comune",
                            "Nome_Area": "Area di Sosta",
                            "Lavorazioni": "Lavorazioni Svolte",
                            "Note": "Note",
                            "Utente": "Operatore",
                        }
                    )
                    st.dataframe(tabella_leggibile, use_container_width=True, hide_index=True)

            st.divider()

            # Sezione di modifica / integrazione / cancellazione per singola giornata
            st.markdown("### ✏️ Modifica Report di una Giornata (aggiungi aree, modifica lavorazioni o elimina errori)")
            st.caption(
                "Seleziona la data da correggere: puoi modificare lavorazioni e note, eliminare righe errate "
                "oppure aggiungere nuove aree lavorate nella stessa giornata."
            )

            giorno_edit = st.selectbox(
                "Seleziona la giornata da modificare",
                options=date_disponibili,
                key="select_giorno_modifica",
            )

            # Indici nel dataframe completo sheets["report_giornalieri"] relativi alla giornata (e all'utente se non admin)
            if is_admin_user:
                mask_edit = df_rep["Data"].astype(str) == giorno_edit
            else:
                mask_edit = (df_rep["Data"].astype(str) == giorno_edit) & (df_rep["Utente"] == utente_nome)

            df_giorno_edit = df_rep[mask_edit].copy()

            if not df_giorno_edit.empty:
                st.markdown("**1. Modifica lavorazioni/note o seleziona righe da eliminare:**")
                righe_da_eliminare = []
                modifiche_righe = {}

                for orig_idx, row_r in df_giorno_edit.iterrows():
                    with st.container(border=True):
                        c_info, c_lav, c_note, c_del = st.columns([1.3, 1.5, 1.2, 0.6])
                        with c_info:
                            st.markdown(f"**[{row_r['ID_Area']}] {row_r['Comune']}**")
                            st.caption(f"{row_r['Nome_Area']} (Op: {row_r['Utente']})")
                        with c_lav:
                            lav_attuali = [
                                x.strip() for x in str(row_r["Lavorazioni"]).split(",")
                                if x.strip() in LAVORAZIONI_DISPONIBILI
                            ]
                            nuove_lav = st.multiselect(
                                "Lavorazioni",
                                options=LAVORAZIONI_DISPONIBILI,
                                default=lav_attuali,
                                key=f"edit_lav_{orig_idx}",
                            )
                        with c_note:
                            nota_attuale = "" if pd.isna(row_r["Note"]) else str(row_r["Note"])
                            nuova_nota = st.text_input(
                                "Note",
                                value=nota_attuale,
                                key=f"edit_nota_{orig_idx}",
                            )
                        with c_del:
                            st.write("")
                            st.write("")
                            elimina = st.checkbox("Elimina", key=f"del_row_{orig_idx}")

                        if elimina:
                            righe_da_eliminare.append(orig_idx)
                        else:
                            modifiche_righe[orig_idx] = (nuove_lav, nuova_nota)

                if st.button("💾 Salva Modifiche / Eliminazioni sulla Giornata", type="primary"):
                    # Verifica che nessuna riga non eliminata resti senza lavorazioni
                    righe_vuote = [idx for idx, (lavs, _) in modifiche_righe.items() if not lavs]
                    if righe_vuote:
                        st.warning("Ogni area mantenuta deve avere almeno una lavorazione selezionata (oppure spunta 'Elimina').")
                    else:
                        df_new = df_rep.copy()
                        for idx, (lavs, nota_txt) in modifiche_righe.items():
                            df_new.at[idx, "Lavorazioni"] = ", ".join(lavs)
                            df_new.at[idx, "Note"] = nota_txt

                        if righe_da_eliminare:
                            df_new = df_new.drop(index=righe_da_eliminare).reset_index(drop=True)

                        # Ricalcolo km in background per la giornata modificata se restano righe per quell'utente/data
                        for u_mod in df_giorno_edit["Utente"].unique():
                            m_recalc = (df_new["Data"].astype(str) == giorno_edit) & (df_new["Utente"] == u_mod)
                            df_sub = df_new[m_recalc]
                            if not df_sub.empty:
                                u_row_info = df_utenti[df_utenti["Utente"] == u_mod]
                                sq_u = str(u_row_info.iloc[0]["Squadra"]).strip().upper() if not u_row_info.empty else squadra
                                sede_u = str(df_sub.iloc[0]["Sede_Partenza"])
                                lat_u = u_row_info.iloc[0].get("Latitudine_Sede") if not u_row_info.empty else None
                                lon_u = u_row_info.iloc[0].get("Longitudine_Sede") if not u_row_info.empty else None
                                sheet_z = get_zone_sheet_name(sq_u) or zona_selezionata
                                df_z = sheets.get(sheet_z, df_aree)

                                recs = []
                                for _, sr in df_sub.iterrows():
                                    match_a = df_z[df_z["ID"] == sr["ID_Area"]]
                                    if not match_a.empty:
                                        recs.append(match_a.iloc[0])
                                    else:
                                        recs.append({
                                            "Comune": sr["Comune"],
                                            "Nome": sr["Nome_Area"],
                                            "Latitudine": None,
                                            "Longitudine": None,
                                        })
                                inc_ret = str(df_sub.iloc[0].get("Rientro_In_Sede", "Sì")) == "Sì"
                                km_agg, _, _, _ = compute_trip_km(sede_u, lat_u, lon_u, recs, inc_ret)
                                df_new.loc[m_recalc, "Km_Giornalieri_Totali"] = km_agg

                        sheets["report_giornalieri"] = df_new
                        save_all_sheets(sheets)
                        st.session_state["storico_msg"] = f"✅ Modifiche salvate correttamente per la giornata {giorno_edit}!"
                        st.rerun()

                # Aggiunta di nuove aree a una giornata già esistente
                with st.expander(f"➕ Aggiungi nuove aree alla giornata {giorno_edit}"):
                    # Determina l'anagrafica aree della squadra associata al report selezionato
                    if is_admin_user:
                        sq_target = str(df_giorno_edit.iloc[0]["Squadra"]).strip().upper()
                        sheet_target = get_zone_sheet_name(sq_target) or zona_selezionata
                        utente_target = str(df_giorno_edit.iloc[0]["Utente"])
                    else:
                        sq_target = squadra
                        sheet_target = zona_selezionata
                        utente_target = utente_nome

                    df_aree_target = sheets[sheet_target].copy()
                    df_aree_target["Label_Add"] = df_aree_target.apply(
                        lambda r: f"[{r['ID']}] {r['Comune']} — {r['Nome']}", axis=1
                    )
                    nuova_area_label = st.selectbox(
                        "Seleziona area da aggiungere",
                        options=df_aree_target["Label_Add"].tolist(),
                        key="add_area_storico_sel",
                    )
                    nuove_lav_add = st.multiselect(
                        "Lavorazioni eseguite nella nuova area",
                        options=LAVORAZIONI_DISPONIBILI,
                        key="add_lav_storico_sel",
                    )
                    nuova_nota_add = st.text_input(
                        "Note (opzionale)",
                        key="add_nota_storico_sel",
                    )
                    if st.button("➕ Aggiungi Area alla Giornata"):
                        if not nuove_lav_add:
                            st.warning("Seleziona almeno una lavorazione prima di aggiungere l'area.")
                        else:
                            row_add = df_aree_target[df_aree_target["Label_Add"] == nuova_area_label].iloc[0]
                            id_rep_esistente = str(df_giorno_edit.iloc[0]["ID_Report"])
                            sede_esistente = str(df_giorno_edit.iloc[0]["Sede_Partenza"])
                            rientro_esistente = str(df_giorno_edit.iloc[0].get("Rientro_In_Sede", "Sì"))
                            ordine_next = int(df_giorno_edit["Ordine_Visita"].max()) + 1 if "Ordine_Visita" in df_giorno_edit.columns else len(df_giorno_edit) + 1

                            nuova_riga_dict = {
                                "ID_Report": id_rep_esistente,
                                "Data": giorno_edit,
                                "Utente": utente_target,
                                "Squadra": sq_target,
                                "Sede_Partenza": sede_esistente,
                                "ID_Area": row_add["ID"],
                                "Comune": row_add["Comune"],
                                "Nome_Area": row_add["Nome"],
                                "Lavorazioni": ", ".join(nuove_lav_add),
                                "Note": nuova_nota_add,
                                "Ordine_Visita": ordine_next,
                                "Km_Giornalieri_Totali": 0.0,
                                "Rientro_In_Sede": rientro_esistente,
                                "Timestamp_Invio": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            }
                            df_new = pd.concat([df_rep, pd.DataFrame([nuova_riga_dict])], ignore_index=True)

                            # Ricalcolo km in background per includere la nuova area
                            m_recalc = (df_new["Data"].astype(str) == giorno_edit) & (df_new["Utente"] == utente_target)
                            df_sub = df_new[m_recalc]
                            u_row_info = df_utenti[df_utenti["Utente"] == utente_target]
                            lat_u = u_row_info.iloc[0].get("Latitudine_Sede") if not u_row_info.empty else None
                            lon_u = u_row_info.iloc[0].get("Longitudine_Sede") if not u_row_info.empty else None
                            recs = []
                            for _, sr in df_sub.iterrows():
                                match_a = df_aree_target[df_aree_target["ID"] == sr["ID_Area"]]
                                if not match_a.empty:
                                    recs.append(match_a.iloc[0])
                                else:
                                    recs.append({
                                        "Comune": sr["Comune"],
                                        "Nome": sr["Nome_Area"],
                                        "Latitudine": None,
                                        "Longitudine": None,
                                    })
                            km_agg, _, _, _ = compute_trip_km(
                                sede_esistente, lat_u, lon_u, recs, rientro_esistente == "Sì"
                            )
                            df_new.loc[m_recalc, "Km_Giornalieri_Totali"] = km_agg

                            sheets["report_giornalieri"] = df_new
                            save_all_sheets(sheets)
                            st.session_state["storico_msg"] = (
                                f"✅ Area [{row_add['ID']}] {row_add['Comune']} — {row_add['Nome']} aggiunta alla giornata {giorno_edit}!"
                            )
                            st.rerun()

            st.divider()
            # Esportazione CSV pulita senza colonna Km
            df_export_csv = df_filtrato.drop(columns=["Km_Giornalieri_Totali", "Sede_Partenza", "Rientro_In_Sede"], errors="ignore")
            csv_bytes = df_export_csv.to_csv(index=False).encode("utf-8-sig")
            st.download_button(
                label="📄 Scarica Report Giornaliero (CSV)",
                data=csv_bytes,
                file_name=f"report_giornaliero_{utente_nome}_{date.today().isoformat()}.csv",
                mime="text/csv",
            )

# ---------------------------------------------------------------------------
# TAB 3 (SOLO ADMIN): GESTIONE SEDI UTENTI E COORDINATE AREE
# ---------------------------------------------------------------------------
if tab_admin is not None:
    with tab_admin:
        st.subheader("Configurazione Sedi Operatori (Tab 'utenti')")
        st.caption(
            "Puoi inserire nella colonna 'Sede' sia un indirizzo (es. 'Via Roma 10, Cavalese') "
            "sia direttamente 'lat, lon' (es. '46.2903, 11.4606'), oppure compilare Latitudine_Sede e Longitudine_Sede."
        )
        cols_utenti_edit = [c for c in ["Utente", "Squadra", "Ruolo", "Sede", "Latitudine_Sede", "Longitudine_Sede"] if c in sheets["utenti"].columns]
        edited_utenti = st.data_editor(
            sheets["utenti"][cols_utenti_edit],
            use_container_width=True,
            hide_index=True,
            key="editor_utenti"
        )
        if st.button("Aggiorna Sedi Utenti"):
            for col in ["Sede", "Latitudine_Sede", "Longitudine_Sede"]:
                if col in edited_utenti.columns:
                    sheets["utenti"][col] = edited_utenti[col]
            save_all_sheets(sheets)
            st.success("Sedi utenti aggiornate con successo!")
            st.rerun()

        st.divider()
        st.subheader(f"Anagrafica e Coordinate ({zona_selezionata})")
        st.caption("Puoi inserire o correggere manualmente Latitudine e Longitudine delle aree di sosta.")
        edited_aree = st.data_editor(
            sheets[zona_selezionata],
            use_container_width=True,
            hide_index=True,
            key=f"editor_{zona_selezionata}"
        )
        if st.button(f"Salva Modifiche {zona_selezionata}"):
            sheets[zona_selezionata] = edited_aree
            save_all_sheets(sheets)
            st.success(f"Foglio {zona_selezionata} aggiornato!")
            st.rerun()
