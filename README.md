# Descodificador ASTERIX i visualitzador de vols

Aplicació d'escriptori en Python que **llegeix fitxers binaris ASTERIX (CAT021 – ADS-B i CAT048 – radar Mode S)**, en descodifica els Data Items demanats, calcula la posició WGS84 de cada detecció i l'altitud corregida amb el QNH, i ho presenta de tres maneres:

1. **Mapa** amb imatge satèl·lit on es reprodueixen les trajectòries dels avions en el temps.
2. **Taula de missatges** amb una fila per missatge ASTERIX i filtres (categoria, blancs purs, transponder fix, identificació).
3. **Exportació a CSV** de la taula filtrada, triant quines columnes s'hi inclouen.

---

## Índex

1. [Requisits i instal·lació](#1-requisits-i-instal·lació)
2. [Com s'executa](#2-com-sexecuta)
3. [Estructura del projecte](#3-estructura-del-projecte)
4. [Flux general del programa](#4-flux-general-del-programa)
5. [Manual d'usuari](#5-manual-dusuari)
6. [Explicació tècnica de cada funcionalitat](#6-explicació-tècnica-de-cada-funcionalitat)
7. [Format del CSV](#7-format-del-csv)
8. [Limitacions conegudes](#8-limitacions-conegudes)

---

## 1. Requisits i instal·lació

Amb l'executable `AsterixDecoder.exe` no cal instal·lar res (vegeu el [punt 2](#2-com-sexecuta)). Per executar el programa des del codi font cal:

| Requisit | Detall |
|---|---|
| Python | 3.10 o superior (provat amb 3.14) |
| Llibreries | `PySide6` (interfície gràfica Qt). La resta són de la llibreria estàndard. |
| Connexió a Internet | Només per descarregar les tessel·les del mapa satèl·lit (Esri World Imagery). Sense connexió el programa funciona igual, però el fons del mapa queda buit. |

```bash
pip install PySide6
```

## 2. Com s'executa

### Opció A: executable de Windows (recomanada)

**`AsterixDecoder.exe`** es lliura amb el projecte i funciona a Windows 10/11 de 64 bits **sense instal·lar res**: porta Python, Qt i tot el codi a dins.

- Fes-hi doble clic i, quan s'obri la finestra, tria o arrossega un fitxer `.ast` (vegeu el [manual d'usuari](#5-manual-dusuari)).
- Tarda uns segons a obrir-se.
- Si Windows mostra l'avís "Windows ha protegit l'equip", prem **"Més informació" → "Executa igualment"**.
- Només cal Internet per veure el fons satèl·lit del mapa.

### Opció B: des del codi font

**Aplicació gràfica:**

```bash
python ui/flight_frontend.py
```

**Només descodificació, sense interfície** (per a proves): [main.py](main.py) descodifica `inputs/asterix_combinado.ast` i retorna la llista de missatges. Cal crear la carpeta `inputs/` (està al `.gitignore`) i posar-hi els fitxers `.ast`.

```bash
python main.py
```

## 3. Estructura del projecte

```
asterix_decoder.py        Nucli: model de dades, lectura binària, descodificació dels Data Items,
                          filtres (terra, regió, blanc pur, transponder fix), conversió radar→WGS84,
                          correcció QNH.
csv_export.py             Columnes, format dels valors i escriptura del CSV (també l'usa la taula).
main.py                   Execució sense interfície.not interesting data items  Llista dels Data Items que només se salten (i la seva mida).
ui/
  flight_frontend.py      Punt d'entrada de l'aplicació gràfica.
  flight_window.py        Finestra principal: botons, filtres, reproducció, exportació.
  workers.py              Fils de treball (descodificació i exportació sense bloquejar la finestra).
  messages_table.py       Model de la taula de missatges i lògica dels filtres de la taula.
  column_selection_dialog.py  Diàleg per triar les columnes del CSV.
  flight_builder.py       Agrupa els registres en vols (traces) per avió i per sensor.
  flight_extractors.py    Lectura dels valors (identitat, hora, altitud, velocitat...) d'un registre.
  flight_models.py        Classes Flight i TrackPoint.
  flight_helpers.py       Vols actius, visibilitat a l'aeroport, etiquetes, colors.
  track_utils.py          Interpolació, discontinuïtats, rumb i velocitat estimats.
  flight_map.py           Widget del mapa (projecció Mercator, tessel·les, icones, traces).
  constants.py            Constants del mapa i de les traces.
```

## 4. Flux general del programa

```
 fitxer .ast
     │  read_asterix_messages_bytes()
     ▼
 bytes ──► iter_asterix_chunks()  (talla en trossos sense partir missatges)
     │
     ▼  decode_message_chunk()  ── en paral·lel (ProcessPoolExecutor) si el fitxer > 2 MB
 AsterixMessage ─► DataRecord ─► DataField ─► DataItem ─► DataItemSubfield
     │
     ├─ (opció "Tots els missatges")        filter_messages_on_ground()
     └─ (opció "Només avions dins la regió") classify_region_record()
     │
     ▼  add_corrected_altitudes()   (afegeix l'altitud corregida pel QNH)
 llista de missatges
     ├──► get_asterix_csv_columns() ─► taula "Missatges ASTERIX" / exportació CSV
     └──► build_flights()           ─► mapa i reproducció
```

Tot això es fa a [run_pipeline()](asterix_decoder.py) dins d'un `QThread` ([workers.py](ui/workers.py)), així la finestra no es congela mentre es descodifica.

---

## 5. Manual d'usuari

### 5.1 Carregar fitxers

1. Prem **"Tria fitxers per descodificar…"** (`Ctrl+O`) o **arrossega** un o més fitxers `.ast` a la finestra. Es poden carregar diversos fitxers alhora; els missatges s'ajunten en una sola llista.
2. Apareix el diàleg **"Opcions de descodificació"**:
   - **Tots els missatges**: es descodifica tot (excepte els avions a terra, vegeu [6.3](#63-eliminació-dels-avions-a-terra)).
   - **Només avions dins la regió**: només es conserven els registres dins del rectangle 40,9°–41,7° N, 1,5°–2,6° E (vegeu [6.4](#64-filtre-de-regió)).
   - **Cancel·la**: no es fa res.
3. Mentre descodifica es veu una barra de progrés. En acabar, un missatge indica el **temps de descodificació** i el **nombre de missatges**.

La carpeta de l'últim fitxer obert es recorda per a la propera vegada.

### 5.2 Pestanya "Mapa"

**Barra lateral (esquerra)**

| Element | Què fa |
|---|---|
| Comptadors | Missatges descodificats i vols amb posició. |
| Cerca (`Ctrl+F`) | Filtra la llista de vols pel text (indicatiu o adreça ICAO). No distingeix majúscules. |
| Llista de vols | Mostra **només els vols actius en l'instant actual** de la reproducció. La casella marca/desmarca el vol al mapa. Clic = seleccionar; **doble clic = centrar el mapa** sobre l'avió. |
| Marca / Desmarca els visibles | Marca o desmarca tots els vols de la llista que passen el filtre de cerca. |
| Quadre de detall | Del vol seleccionat: indicatiu, identificador, posició, altitud (ft i FL), hora UTC, velocitat sobre el terra, rumb, velocitat vertical i nombre de punts. |
| Mostra missatges ASTERIX | Salta a la pestanya de la taula. |
| Mètriques | Vols descodificats, vols al mapa, punts de trajectòria i missatges. |

**Controls del mapa (a dalt)**

| Control | Drecera | Funció |
|---|---|---|
| Apropa / Allunya | `+` / `-` (o roda del ratolí) | Zoom. |
| Ajusta als vols | `F` | Encaixa la vista a les traces dels vols marcats. |
| Centra a l'Aeroport | — | Centra la vista sobre LEBL (41,2974 N, 2,0833 E), ±7 km. |
| Mostra etiquetes | — | Mostra/amaga l'etiqueta (indicatiu · identificador) de cada avió. |
| Mostra trajectòries | — | Mostra/amaga les línies de trajectòria. |
| Radar | — | Mostra/amaga els vols que vénen de CAT048 (color **blau** `#007BFF`). |
| ADS-B | — | Mostra/amaga els vols que vénen de CAT021 (color **taronja** `#FF6D00`). |

Arrossegar amb el ratolí desplaça el mapa; la barra d'estat mostra la latitud/longitud sota el cursor. Passant el ratolí per sobre d'un avió es veu un *tooltip* amb altitud, velocitat, rumb i posició.

**Reproducció (a baix)**

| Control | Drecera | Funció |
|---|---|---|
| ▶ Reprodueix / ⏸ Pausa | `Espai` | Inicia o atura la reproducció. |
| Reinicia | — | Atura i torna al primer instant. |
| `<<` / `>>` | `←` / `→` | Retrocedeix/avança 10 s. Amb `Maj`: 1 min. Amb `Ctrl`: 5 min. |
| Velocitat | — | 1×, 10×, 20×, 90×, 180×, 360×. |
| Barra de temps | — | Permet saltar a qualsevol instant. L'etiqueta mostra l'hora UTC i el número de fotograma. |

### 5.3 Pestanya "Missatges ASTERIX"

Mostra **una fila per missatge ASTERIX** amb les mateixes columnes que el CSV, més dues columnes fixes a l'esquerra: **Nº MISSATGE** (posició original del missatge al fitxer descodificat, que es conserva encara que s'apliquin filtres) i **CAT**. Les tres primeres files són la capçalera (categoria / Data Item / subcamp).

**Filtres** (es combinen entre ells; s'apliquen a l'instant):

| Filtre | Comportament |
|---|---|
| **CAT021**, **CAT048** | Mostra només els missatges de les categories marcades. Cap marcada = totes. |
| **Mostra blancs purs** | Mostra només missatges CAT048 que són blanc pur (vegeu [6.5](#65-blanc-pur)). |
| **Elimina blancs purs** | Treu els missatges CAT048 blanc pur; CAT021 no es veu afectat. |
| **Mostra transponder fix** | Mostra només els registres CAT048 del transponder fix (vegeu [6.6](#66-transponder-fix)). |
| **Elimina transponder fix** | Treu aquests registres; CAT021 no es veu afectat. |
| **Target Identification** | Text lliure: es queden els registres amb un indicatiu que **conté** el text (sense distingir majúscules). |

"Mostra X" i "Elimina X" són excloents: marcar-ne un desmarca l'altre. Si es marquen els dos "Mostra", es combinen amb una O lògica. Passant el ratolí per sobre de cada casella es veu la condició exacta que aplica.

El comptador indica **missatges mostrats / totals** i **registres mostrats / totals** (un missatge pot portar diversos registres i alguns filtres treballen per registre).

### 5.4 Exportar a CSV

1. A la pestanya de missatges, prem **"Exporta missatges CSV…"** (`Ctrl+E`). S'exporten **només els missatges que passen els filtres actuals**.
2. S'obre el diàleg **"Columnes a exportar"**: un arbre amb cada Data Item i els seus subcamps. Es pot marcar/desmarcar un Data Item sencer o columnes concretes ("Marca-ho tot", "Desmarca-ho tot", "Desplega", "Plega"). Si hi ha un filtre de categoria actiu, només apareixen les columnes d'aquesta categoria (més les comunes i les WGS84). La selecció es recorda per a la propera exportació.
3. Es tria el nom del fitxer. El nom proposat porta els filtres aplicats, per exemple:
   `asterix_combinado_missatges_decodificats_regio_CAT048_sense-blancs-purs_TI-VLG.csv`

---

## 6. Explicació tècnica de cada funcionalitat

Aquesta secció explica, per a cada funcionalitat, **de quina variable concreta (Data Item i subcamp) surt la informació i quin criteri s'aplica**.

### 6.1 Descodificació dels missatges

**Model de dades** ([asterix_decoder.py](asterix_decoder.py)):
`AsterixMessage` (categoria, longitud, registres) → `DataRecord` (FSPEC, camps) → `DataField` → `DataItem` (tipus, subcamps) → `DataItemSubfield` (posició, nom, valor).

**Procés de lectura d'un missatge:**

1. **Capçalera** (3 bytes): `CAT` (1 byte) i `LEN` (2 bytes). Si la categoria no és 21 ni 48, el missatge se salta. Si la longitud és < 3 o surt del fitxer, s'atura la lectura (missatge truncat).
2. **FSPEC**: es llegeixen octets mentre el bit FX (bit 1) sigui 1. Cada bit a 1 indica un Data Item present; el número de bit és el **FRN**.
3. **UAP**: el diccionari `FRN_MAPS` tradueix cada FRN al seu Data Item segons la taula UAP de l'estàndard de cada categoria.
4. **Mida de cada item**: `ITEM_SPECS` indica el format de cada item (fix, estès, repetitiu, compost o amb longitud indicada) per saber on acaba:
   - *Fix*: mida coneguda.
   - *Estès*: es llegeix fins a un octet amb FX = 0 (`extended_item_end`).
   - *Repetitiu*: primer octet = nombre de repeticions × mida (`repetitive_item_end`).
   - *Compost*: octet(s) de presència de subcamps + subcamps (`compound_item_end`, `compound_variable_item_end`).
   - *Longitud indicada* (REF, SPF, SP, RE): el primer octet és la longitud (`length_indicated_item_end`).
5. **Descodificar o saltar**: només es descodifiquen els items de `ASKED_DATA_ITEMS`; la resta només se salten (es calcula la mida i es continua). Si apareix un FRN desconegut, no es pot saber quant ocupa i **es descarta el missatge sencer**.

**Optimitzacions de velocitat:**
- Taula precalculada (`build_fspec_dispatch`) que, per a cada octet possible del FSPEC (0–255), ja diu quins items hi ha i com llegir-los.
- Fitxers de més de 2 MB es tallen en trossos (`iter_asterix_chunks`) i es descodifiquen en **paral·lel en diversos processos** (`ProcessPoolExecutor`); els resultats es tornen en l'ordre original. Els registres es transfereixen entre processos amb `marshal`.
- El *garbage collector* es desactiva mentre es descodifica; les classes fan servir `__slots__`.

### 6.2 Data Items descodificats

| Data Item | Subcamps | Conversió |
|---|---|---|
| **I021/010** | SAC, SIC | 1 byte cadascun. |
| **I021/040** | GBS | Bit 7 de la 1a extensió (si FX del 1r octet = 1; si no, GBS = 0). |
| **I021/070** | MODE 3A | 12 bits → text octal de 4 xifres. |
| **I021/073** | TIME OF MESSAGE RECEPTION | 3 bytes / 128 → segons des de mitjanit UTC. |
| **I021/080** | TARGET ADDRESS | 24 bits → hexadecimal (6 xifres). |
| **I021/131** | LATITUDE, LONGITUDE | 4 + 4 bytes amb signe × 180/2³⁰ → graus. |
| **I021/145** | FLIGHT LEVEL (+ CORRECTED ALTITUDE (ft)) | 2 bytes amb signe / 4 → FL. |
| **I021/170** | TARGET IDENTIFICATION | 8 caràcters IA-5 de 6 bits. |
| **I021/REF** | BPS | Només el subcamp BPS: 800 + 12 bits × 0,1 → hPa (QNH). |
| **I048/010** | SAC, SIC | 1 byte cadascun. |
| **I048/140** | ABSOLUTE TIMESTAMPING | 3 bytes / 128 → segons des de mitjanit UTC. |
| **I048/020** | TYP, SIM, RDP, SPI, RAB, (TST, ERR, XPP, ME, MI, FOE/FRI), (ADSB, SCN, PAI) | Bits de l'octet principal i de les extensions. |
| **I048/040** | RHO, THETA | RHO / 256 → NM; THETA × 360/2¹⁶ → graus. |
| **I048/070** | V, G, L, MODE 3A | Bits 16, 15, 14 i codi de 12 bits en octal. |
| **I048/090** | V, G, FLIGHT LEVEL (+ MODE C CORRECTED (ft)) | 14 bits amb signe / 4 → FL. |
| **I048/130** | SRL, SRR, SAM, PRL, PAM, RPD, APD | Només els subcamps presents. |
| **I048/220** | AIRCRAFT ADDRESS | 24 bits → hexadecimal. |
| **I048/240** | AIRCRAFT IDENTIFICATION | 8 caràcters IA-5 de 6 bits. |
| **I048/250** | REP + BDS 4,0 / 5,0 / 6,0 | Vegeu a sota. |
| **I048/161** | TRACK NUMBER | 12 bits. |
| **I048/200** | CALCULATED GROUNDSPEED (kt), CALCULATED HEADING (deg) | GS × 3600/2¹⁴; heading × 360/2¹⁶. |
| **I048/170** | CNF, RAD, DOU, MAH, CDM, (TRE, GHO, SUP, TCC) | Bits de l'octet principal i de la 1a extensió. |
| **I048/230** | COM, STAT, SI, MSSC, ARC, AIC, B1A, B1B | Bits de 2 bytes. |

**I048/250 (Mode S MB data):** per a cada repetició (8 bytes) es llegeix el codi BDS (últim byte). Només es descodifiquen **BDS 4,0** (altituds seleccionades MCP/FCU i FMS, **pressió baromètrica = QNH**, modes del pilot automàtic), **BDS 5,0** (alabeig, rumb verdader, GS, ritme de gir, TAS) i **BDS 6,0** (rumb magnètic, IAS, Mach, velocitat vertical baromètrica i inercial). Cada valor porta el seu bit d'estat: **si l'estat és 0, el valor es guarda com a `None`** i al CSV surt `NO VÀLID`. A la posició de cada subcamp s'hi suma 400/500/600 perquè cada dada vagi sempre a la mateixa columna.

Els valors codificats (TYP, RAB, CNF, COM, STAT...) es guarden **com a números**, i només es converteixen a text en mostrar-los (taula `CSV_VALUE_LABELS` de [csv_export.py](csv_export.py)). Així els filtres comparen números.

### 6.3 Eliminació dels avions a terra

Sempre actiu (en els dos modes de descodificació).

- **Variable**: `I021/040` → subcamp **`GBS`** (Ground Bit Setting).
- **Criteri**: si `GBS == 1`, el registre CAT021 es descarta. Si un missatge es queda sense registres, també es descarta.
- **Codi**: `is_cat021_ground_record()` i `filter_messages_on_ground()` a [asterix_decoder.py](asterix_decoder.py).
- Només afecta CAT021 (CAT048 no porta aquest bit).

### 6.4 Filtre de regió

Opció "Només avions dins la regió" del diàleg de càrrega.

- **Variables**:
  - CAT021: `I021/131` → `LATITUDE`, `LONGITUDE`.
  - CAT048: posició calculada a partir de `I048/040` (`RHO`, `THETA`) i `I048/090` (`FLIGHT LEVEL`), vegeu [6.10](#610-conversió-de-la-posició-radar-a-wgs84).
- **Criteri** (`is_inside_region()`): es conserva el registre si `40.9 < latitud < 41.7` **i** `1.5 < longitud < 2.6`. La decisió es pren **registre a registre**: quan l'avió surt de la regió els seus registres se salten, i quan hi torna a entrar es reprenen.
- **Casos especials** (`classify_region_record()`):
  - CAT021 amb `GBS = 1` → descartat.
  - CAT021 sense `I021/131` → descartat (no es pot situar).
  - CAT048 sense posició → **es conserva**.
- El mapa també amaga els punts de fora de la regió quan aquest mode és actiu (`valid_history()`).

### 6.5 Blanc pur

Casella "Mostra blancs purs" / "Elimina blancs purs" de la taula.

- **Variable**: `I048/020` → subcamp **`TYP`** (3 bits).
- **Criteri** (`is_cat048_pure_blanc_report()`): és blanc pur si `TYP ∈ {0, 1, 2, 3}`:
  `0` No detection, `1` Single PSR, `2` Single SSR, `3` SSR + PSR — és a dir, **tot el que no és Mode S** (`TYP 4–7`).
- **Nivell**: es decideix per **missatge sencer**: un missatge CAT048 és blanc pur si **algun** dels seus registres té `TYP` 0–3.
  - *Mostra*: es queden només aquests missatges CAT048 (els CAT021 desapareixen).
  - *Elimina*: es treuen aquests missatges; CAT021 no es toca.
  - Com que es fa per missatge, "Mostra" + "Elimina" sumen exactament el total de missatges CAT048.
- **Codi**: `filter_numbered_asterix_messages()` i `cat048_target_type()` a [ui/messages_table.py](ui/messages_table.py).

### 6.6 Transponder fix

Casella "Mostra transponder fix" / "Elimina transponder fix" de la taula, i traça especial al mapa.

- **Variables**: `I048/020` → **`RAB`** i `I048/070` → **`MODE 3A`**.
- **Criteri** (`is_cat048_fixed_transponder_report()`): és transponder fix si **`RAB == 1`** (*Report from field monitor*) **o** **`MODE 3A == "7777"`**. S'accepten les dues condicions perquè a les dades del radar de Barcelona el transponder de terra arriba amb `RAB = 0` però amb codi 7777.
- **Nivell**: es decideix **registre a registre** (un missatge pot quedar amb només part dels registres).
- **Al mapa**: tots els registres de transponder fix s'agrupen en una sola traça anomenada **"TRANSPONDER FIX"**, independentment de l'adreça o el track number que portin.

### 6.7 Filtre per identificació (Target Identification)

- **Variables**: CAT021 → `I021/170` `TARGET IDENTIFICATION`; CAT048 → `I048/240` `AIRCRAFT IDENTIFICATION`.
- **Criteri**: es treuen els espais dels extrems del text escrit i es compara sense distingir majúscules (`casefold`). Es conserva el registre si l'indicatiu **conté** el text. Els registres sense indicatiu es descarten mentre el filtre és actiu.
- **Nivell**: registre a registre.

### 6.8 Filtre per categoria i filtres Radar / ADS-B del mapa

- **Taula**: es mira `AsterixMessage.category` (primer byte del missatge, 21 o 48). Cap casella marcada = totes.
- **Mapa**: cada vol (`Flight`) guarda la categoria d'on ve (`source_category`). La casella **Radar** controla els vols CAT048 i **ADS-B** els CAT021 (`flight_source_visible()`).

### 6.9 Quins registres es converteixen en vols al mapa

Funció `build_flights()` a [ui/flight_builder.py](ui/flight_builder.py).

- **CAT048**: només es dibuixen els registres **Mode S** (`I048/020 TYP ∈ {4, 5, 6, 7}`, `is_cat048_mode_s_report()`) i els del **transponder fix**. Els blancs purs (PSR/SSR sense Mode S) **no surten al mapa** (sí a la taula).
- **CAT021**: tots els registres que no s'han eliminat per estar a terra.
- **Identificació de l'avió** (`get_track_id()`), per ordre de preferència:
  1. Adreça ICAO: `I021/080 TARGET ADDRESS` o `I048/220 AIRCRAFT ADDRESS` → `icao:XXXXXX`.
  2. Indicatiu: `I021/170` o `I048/240` → `callsign:XXXX`.
  3. Només CAT048: `I048/010 SAC/SIC` + `I048/161 TRACK NUMBER` → `cat048:SAC:SIC:TN`.
  4. Si no n'hi ha cap, el registre no es dibuixa.
- **Una traça per avió i per sensor**: el mateix avió vist per ADS-B i per radar dona **dues traces** (taronja i blava) per poder comparar-les. L'etiqueta només es mostra una vegada per avió, prioritzant l'ADS-B.
- **Hora de cada punt**: `I021/073` (CAT021) o `I048/140` (CAT048).
- **Altitud de cada punt**: l'altitud corregida pel QNH (vegeu [6.11](#611-correcció-de-laltitud-amb-el-qnh)); si no n'hi ha, `FL × 100`. A CAT048 només si `V = 0` i `G = 0` a l'I048/090.
- **Velocitat, rumb i velocitat vertical**: a CAT048 surten de `I048/200` (GS i heading calculats) i de l'I048/250 BDS 6,0 (velocitat vertical inercial o, si no és vàlida, la baromètrica). Si no hi són (CAT021 sempre), **s'estimen** a partir de dos punts consecutius: distància per haversine / temps, rumb inicial geodèsic i diferència d'altitud / temps (`estimate_track_motion()` a [ui/track_utils.py](ui/track_utils.py)).

### 6.10 Conversió de la posició radar a WGS84

Funció `cat048_polar_to_wgs84_with_height()` a [asterix_decoder.py](asterix_decoder.py). El radar dona coordenades polars (`I048/040`: `RHO` en NM i `THETA` en graus) que es passen a latitud/longitud:

- **Radar de Barcelona**: 41° 18' 02,5284" N, 2° 06' 07,4095" E, alçada 2,007 + 25,25 m.
- **Altitud de l'avió**: `I048/090 FLIGHT LEVEL × 100` ft, només si `V = 0` i `G = 0`. Si no és vàlida, s'agafa l'alçada del radar.
- **Passos**:
  1. Angle d'elevació a partir de ρ, l'alçada del radar, l'alçada de l'avió i el radi terrestre (6 371 km).
  2. Coordenades cartesianes locals del radar: `(ρ·cos(el)·sin(az), ρ·cos(el)·cos(az), ρ·sin(el))`.
  3. Rotació i translació a coordenades geocèntriques (ECEF) amb l'el·lipsoide WGS-84.
  4. Geocèntriques → geodèsiques de manera iterativa (precisió 10⁻⁸, màxim 50 iteracions), igual que `GeoUtils` d'EUROCONTROL.
- Els resultats surten a les columnes `WGS84 LATITUDE / LONGITUDE` del CSV i són els punts del mapa. El seno i el cosinus del radar es calculen una sola vegada en carregar el mòdul.

### 6.11 Correcció de l'altitud amb el QNH

Funció `add_corrected_altitudes()` a [asterix_decoder.py](asterix_decoder.py). Afegeix un subcamp nou:
`I021/145 → CORRECTED ALTITUDE (ft)` i `I048/090 → MODE C CORRECTED (ft)`.

- **Variables**:
  - Altitud: `FLIGHT LEVEL` (`I021/145` o `I048/090`; a CAT048 només si `V = 0` i `G = 0`).
  - QNH: `I021/REF → BPS` (CAT021) o `I048/250 → BDS 4,0 BAROMETRIC PRESSURE (mb)` (CAT048).
- **Criteri**:
  1. `altitud = FL × 100`.
  2. Si `altitud ≥ 6000 ft` (altitud de transició): **no es corregeix**, la cel·la queda en blanc.
  3. Si hi ha un QNH **no estàndard** (fora de 1013,0–1013,5 hPa): `altitud_corregida = altitud + (QNH − 1013,25) × 30`.
  4. Si el QNH és estàndard: es fa servir l'últim QNH local (no estàndard) conegut d'aquell avió; si no n'hi ha cap, `altitud_corregida = altitud`.
  5. Si no hi ha cap QNH conegut: `N/D`.
- **Memòria per avió**: no tots els registres porten QNH. Es guarda l'últim QNH conegut de cada avió (clau = categoria + identificador ICAO / indicatiu / SAC-SIC-TN) per poder corregir també els registres que no en porten. Quan l'avió passa per sobre de 6000 ft s'oblida el QNH local.

### 6.12 Reproducció en el temps

Funcions `set_flights()`, `render_playback_frame()` i `update_playback_markers()` a [ui/flight_window.py](ui/flight_window.py).

- **Fotogrames**: cada hora diferent (`I021/073` / `I048/140`) de tots els vols és un fotograma, ordenats de més antic a més recent. Els punts sense hora van al final.
- **Velocitat**: a 1× la barra de temps sencera es recorre en 4 h (`simulation_duration_seconds = 14 400`); les altres velocitats la divideixen. Els salts de 10 s / 1 min / 5 min es converteixen a fotogrames en la mateixa proporció.
- **Moviment suau**: entre dos punts consecutius d'un vol, la posició, l'altitud, la velocitat i el rumb s'**interpolen linealment** (`interpolate_track_point()`). El timer s'actualitza cada 16 ms.
- **Forats de detecció** (`track_points_discontinuous()`): dos punts consecutius **no s'uneixen** (la línia es talla i la icona desapareix) si:
  - han passat més de **120 s** entre ells, o
  - la velocitat implícita supera **400 m/s**, o
  - no tenen hora i estan a més d'**1 km**.
- **Trànsit a l'aeroport** (`airport_playback_position_visible()` a [ui/flight_helpers.py](ui/flight_helpers.py)): dins del rectangle de LEBL (41,275–41,317 N, 2,058–2,118 E) i per sota de 3000 ft, s'amaguen els avions en rodatge. Es mostren només si:
  - la velocitat sobre el terra és > 50 kt, o
  - estan sobre una pista (≤ 80 m de l'eix i rumb alineat ±30°), o
  - estan en punt d'espera al costat d'un llindar (≤ 300 m, ≤ 300 ft, ≤ 30 kt, alineats ±20°), o
  - estan en aproximació final (≤ 450 m de la prolongació de l'eix, ≤ 3 km del llindar, rumb ±20°).

### 6.13 Mapa

- Projecció **Web Mercator** (`FlightMap.project()`).
- Imatge satèl·lit d'**Esri World Imagery** descarregada per tessel·les de 256 px (zoom màxim 19, memòria cau de 256 tessel·les).
- Icona d'avió SVG ([ui/aircraft_svg/blueprint.svg](ui/aircraft_svg/blueprint.svg)) acolorida segons el sensor i girada segons el rumb.

---

## 7. Format del CSV

Funció `export_asterix_messages_csv()` a [csv_export.py](csv_export.py). La taula de la interfície fa servir exactament les mateixes funcions, així el que es veu a la taula és el que surt al CSV.

| Aspecte | Format |
|---|---|
| Separador | `;` |
| Decimals | Coma (`41,2971`), per obrir-lo directament a Excel en català/castellà. |
| Codificació | UTF-8 amb BOM (`utf-8-sig`), perquè Excel llegeixi bé els accents. |
| Capçalera | 3 files: **categoria** (CAT021 / CAT048 / WGS84), **Data Item** (`I048/020`...) i **subcamp** (`TYP`...). |
| Files | Una fila per missatge ASTERIX. |
| Missatges amb diversos registres | Cada cel·la conté una llista JSON amb el valor de cada registre. |
| Ordre de les columnes | Columnes comunes → CAT048 → CAT021 → WGS84. |
| Columnes comunes | `I048/010` i `I021/010` (SAC/SIC) comparteixen columna. |
| Columnes WGS84 | `LATITUDE`, `LONGITUDE` (calculades per CAT048, directes per CAT021) i `HEIGHT` (`FL × 100` ft; buida si > 6000 ft). |
| Codis | Es mostren com a text de l'estàndard (p. ex. `TYP = 5` → `Single ModeS Roll-Call`). |
| Hores | `hh:mm:ss.mmm`. |
| Valor absent | `N/D`. |
| Valor BDS amb bit d'estat 0 | `NO VÀLID`. |
| Altitud corregida per sobre de 6000 ft | Cel·la buida. |

Les columnes es generen automàticament segons els subcamps que apareixen realment als missatges (`get_asterix_csv_columns()`).

---

## 8. Limitacions conegudes

- Només es llegeixen les categories **CAT021 i CAT048**; la resta de missatges se salten.
- Si un registre té un FRN no definit a la UAP, **el missatge sencer es descarta**, ja que no es pot saber on acaba l'item.
- De l'I021/REF només es descodifica el subcamp **BPS**; de l'I021/040 només el **GBS**.
- Els Data Items de [not interesting data items](not%20interesting%20data%20items) es llegeixen només per saltar-los (no surten a la taula ni al CSV).
- La conversió radar → WGS84 està fixada per al **radar de Barcelona**.
- Sense connexió a Internet el mapa no té fons satèl·lit.
