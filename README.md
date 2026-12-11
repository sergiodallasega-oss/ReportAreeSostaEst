# Report Giornaliero Aree di Sosta — Trentino Est

Applicazione **Streamlit** per la rendicontazione giornaliera delle manutenzioni sulle aree di sosta (squadre **C1**, **C2**, **C3** e **Admin**) con calcolo automatico dei chilometri percorsi dalla sede.

## Gestione della colonna `Sede` (Coordinate vs Indirizzo)
L'app supporta in modo trasparente **entrambi** i formati nel foglio `utenti`:
1. **Coordinate dirette (consigliato per massima precisione):**
   - Puoi inserire le coordinate direttamente nella colonna `Sede` nel formato `46.2903, 11.4606` **oppure** compilare le colonne dedicate `Latitudine_Sede` e `Longitudine_Sede`.
   - In questo modo il calcolo del percorso stradale (OSRM) è immediato, esatto al metro e funziona anche senza geocoding esterno.
2. **Indirizzo testuale:**
   - Se `Latitudine_Sede` e `Longitudine_Sede` sono vuote e `Sede` contiene un indirizzo (es. `Via Roma 12, Cavalese (TN)`), l'app converte automaticamente l'indirizzo in coordinate tramite Nominatim (OpenStreetMap) e le salva in cache.

## Struttura del repository GitHub
```text
├── app.py                              # Applicazione principale Streamlit
├── requirements.txt                    # Dipendenze Python per share.streamlit.io
├── README.md                           # Documentazione e guida al deploy
└── data/
    └── aree_sosta_trentino_est.xlsx    # Database Excel (tab: utenti, areesostaC1, areesostaC2, areesostaC3, report_giornalieri)
```

## Deploy su `share.streamlit.io`
1. Estrai lo ZIP e carica tutti i file in un repository **GitHub** (mantenendo la cartella `data/aree_sosta_trentino_est.xlsx`).
2. Vai su [share.streamlit.io](https://share.streamlit.io), accedi con GitHub e clicca su **New app**.
3. Seleziona il repository, il branch (`main`) e imposta **Main file path** su `app.py`.
4. Clicca su **Deploy!**.
