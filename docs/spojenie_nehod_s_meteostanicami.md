# Spojenie nehôd s meteostanicami ČHMÚ

*Podklad do kapitoly Metodika / ETL. Reaguje na pripomienku vyučujúceho:
„pozor na dáta z meteostaníc, či sú u miest nehôd a ako ich spojíte dokopy“.*

## Problém

Polícia pri nehode zapisuje počasie len slovne (atribút p18: neztížené, déšť, mlha…). Namerané hodnoty (teplota T, zrážky SRA1H) máme z meteostaníc ČHMÚ, ktoré stoja inde ako nehoda. Spojenie preto musí vyriešiť dve veci:

1. **Priestor** – ktorá stanica je pre nehodu reprezentatívna.
2. **Čas** – ktoré meranie zodpovedá času nehody.

## Ako to robí ETL (modul `bids_project/etl/transform.py`)

### 1. Poloha nehody
- Súradnice z policajného súboru GPS (S-JTSK, EPSG:5514) sa prevedú na WGS84 (zemepisná šírka/dĺžka) knižnicou `pyproj`.
- Nehoda bez súradníc dostane **ťažisko svojho okresu** (priemer polôh nehôd s GPS v tom istom okrese). Ťažisko kraja je príliš hrubé (kraj má desiatky km), preto sa takéto nehody so stanicou **nespájajú**.
- Spôsob určenia polohy je uložený v `FactAccident.PositionSource` (`GPS` / `okres` / `kraj`).

### 2. Výber stanice
- Kandidáti: všetky české stanice ČHMÚ, ktoré v danom roku publikujú 10-minútovú teplotu (automatizovaná sieť, niekoľko sto staníc), nie len ~40 synoptických staníc.
- Vynechané sú horské stanice nad **1 000 m n. m.** (Sněžka, Lysá hora…), pretože ich teplota nereprezentuje cesty v údolí.
- Vzdialenosť nehoda → stanica sa počíta ako vzdialenosť po zemskom povrchu (haversine).
- Vyberie sa **najbližšia stanica, ktorá má meranie práve v hodine nehody** (skúša sa 10 najbližších).
- **Limit 20 km**: ak je najbližšia vhodná stanica ďalej, nehoda dostane počasie „neznáme“ (kľúč −1), nie zavádzajúcu hodnotu z ďalekej stanice.
- Teplota aj zrážky sa berú z tej istej stanice, takže pôvod dát je jasný.
- Použitá stanica (`WeatherStationKey`) aj vzdialenosť (`StationDistanceKm`) sú uložené pri každej nehode.

### 3. Čas
- Čas nehody p2b je v miestnom čase, ČHMÚ meria v **UTC**. Čas nehody sa prevedie z časovej zóny Europe/Prague do UTC (zohľadňuje letný čas, v lete je rozdiel 2 h, v zime 1 h).
- Teplota: priemer 10-minútových meraní v danej hodine (ČHMÚ hodinovú teplotu nepublikuje).
- Zrážky: SRA1H s časom HH:00 sú zrážky za predchádzajúcu hodinu, preto sa priradia k hodine HH−1.
- Nehody s neznámou hodinou (p2b ≥ 2500) meranie nedostanú.

### 4. Kategória počasia pre KPI
`DimWeather.WeatherCategory` uprednostňuje policajný údaj p18. Ak policajt uviedol „neztížené“, ale stanica v tej hodine namerala zrážky, kategória je „déšť“ (pri teplote pod 0 °C „sněžení“). Pre nehody bez merania zostáva len p18, takže žiadna nehoda z analýzy nevypadne.

## Ako kvalitu spojenia ukázať (geo prehľad)

- `bids-project run` (krok `report`) vytvorí v priečinku `report/`: mapu nehôd a staníc s kruhom 20 km, histogram vzdialeností, tabuľku podľa krajov a `summary.md` s číslami do dokumentácie.
- V databáze sú pohľady pre Power BI:
  - `dw.vWeatherMatch` – každá nehoda s polohou, vzdialenosťou a pásmom vzdialenosti (0–5, 5–10, 10–15, 15+ km, bez merania),
  - `dw.vStationCoverage` – každá stanica s polohou, krajom a počtom priradených nehôd. V Power BI stačí vizuál *Map* (Latitude/Longitude) a stĺpcový graf podľa `DistanceBand`.

## Obmedzenia (do diskusie)

- Aj stanica vzdialená 10 km nemusí zachytiť lokálnu prehánku alebo hmlu, preto sú hodnoty ČHMÚ „počasie v okolí“, nie „počasie na mieste nehody“.
- Nadmorská výška nehody nie je známa, rozdiel výšky stanice a cesty sa rieši len vylúčením horských staníc.
- Podiel nehôd s meraním závisí od podielu nehôd s GPS; pre presné čísla pozri `summary.md` po načítaní reálnych dát.

## Nastavenie (súbor `.env`)

| Premenná | Predvolená hodnota | Význam |
|---|---|---|
| `CHMI_MAX_DISTANCE_KM` | 20 | najväčšia povolená vzdialenosť nehoda → stanica |
| `CHMI_MAX_ELEVATION_M` | 1000 | stanice nad touto výškou sa nepoužijú |
| `CHMI_STATIONS_SCOPE` | all | `all` = všetky stanice s teplotou, `wmo` = len ~40 synoptických |
| `CHMI_ALLOW_KRAJ_CENTRE` | 0 | 1 = spájať aj nehody, ktoré majú len kraj |
