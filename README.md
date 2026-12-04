# ha5la.github.io

## Health dashboard (`health_dashboard.py`)

A telefon napi Health Connect exportjából (`HealthConnectExport.zip`, Google Drive) generál egy statikus
`health.html`-t, amit a `generate.yaml` workflow tesz ki a `gh-pages` ágra. Új export megjelenésekor az
`apps_script/dispatch_on_export.gs` indítja a workflow-t, emellett naponta ütemezve is fut.

Környezeti változók: `HC_EXPORT_FOLDER_ID`, `GDRIVE_SA_KEY`. A fejlécben a generáló commit hash-e linkként
szerepel (`git rev-parse HEAD`).

### Adatforrások és szemantika

- **Fekvőtámasz, guggolás:** a 100 Push-Ups és a 100 Squats (FoxyFitness) appok ismétlései, **forrásapp
  szerint** szétválasztva. A guggolós app a sorozatait fekvőtámasz-szegmensként rögzíti, ezért a
  szegmenstípusra nem lehet támaszkodni.
- **Pihenőnap = 0:** fekvőtámasznál és guggolásnál az első edzéstől az export előtti napig minden hiányzó nap
  0 ismétlés, így az átlagok és trendek pihenőnapon csökkennek.
- **Lépés, távolság, kalória:** naponta egyetlen forrás, a Health Connect prioritási listájának
  (`health_data_category_priority_table`, 1-es kategória) legelső olyan appja, amelyiknek aznap van adata.
  A telefon és a Google Fit is rögzít, így nincs duplázás. Itt a hiányzó nap **nem** 0, mert adathiányt jelent.
  A napszak-bontás ugyanazt a napi forrást használja.
- **Aktív percek (WHO-célmérő):** `activity_intensity_record_table`, percenkénti rekordok. A 0-s típus
  mérsékelt (×1), az 1-es intenzív (×2), ahogy a WHO heti 150 perces ajánlása számol. Csak a Google Fit
  írja, 2026. aug. 24. óta.
- **Export napja:** az export napja (budapesti idő szerint) még nem teljes, ezért kimarad.
- **Napszakok:** helyi óra = `start_time + start_zone_offset`. Egy edzés teljes egészében a kezdési órájához
  számít.

### Ismert adat-sajátosságok

- **2026. január–február:** fekvőtámasz-kényszerszünet. A naptárban látható nullák valósak, nem
  szinkronizálási hibák.

### Előnézet és ellenőrzés

A tesztek (`uv run python -m unittest`) a számításokat és a HTML-szerkezetet fedik le, a CSS-t és a
megjelenést nem. Megjelenést érintő változtatás után valós exporttal renderelni és screenshotot nézni:

```sh
uv run python -c "
from datetime import date
import health_dashboard as hd
db = hd.open_export(open('/tmp/HealthConnectExport.zip', 'rb').read())
open('/tmp/preview.html', 'w').write(hd.render(db, date(2026, 11, 30), 'preview'))"
chromium --headless --no-sandbox --virtual-time-budget=8000 --window-size=1200,2000 \
  --blink-settings=preferredColorScheme=1 --screenshot=/tmp/preview.png file:///tmp/preview.html
```

A sötét módhoz `preferredColorScheme=0` kell. A headless Chromium 485 px-nél keskenyebb ablakot nem tördel,
ezért valódi telefonszélesség így nem ellenőrizhető. Görgetés helyett egy injektált
`<style>main > :not(:has(.hours)) {display:none}</style>` jellegű szabállyal érdemes a vizsgált szekciót
kiemelni.

### Kihasználatlan adatok az exportban

A 2026. nov. 30-i export alapján:

| Adat | Forrás | Megjelenítési lehetőség |
|---|---|---|
| Google Fit edzések (161 db, ~107 óra; a sebesség alapján séták) | Google Fit | séták száma, összes idő, átlagtempó |
| Sebesség-idősor (átlag 3,8 km/h) | Google Fit | tempó trendje, gyors vs. lassú séták |
| Fekvőtámasz-edzések időtartama | 100 Push-Ups | ismétlés/perc, edzésidő trendje |
| Súly (72 kg), magasság, alapanyagcsere | 1-1 kézi bejegyzés | BMI, súlytrend, ha rendszeres lesz a mérés |

Már használt: ismétlések, lépés, távolság, kalória, aktív percek (WHO-célmérő, napszakok), napszakos bontás.

### Gyűjthető új adatok

Az exportban üres táblák várják ezeket, csak forrás kell hozzájuk:

| Adat | Mi kell hozzá |
|---|---|
| Pulzus, nyugalmi pulzus, HRV, SpO2, VO2max | Health Connectbe író okosóra vagy -karkötő (pl. Pixel Watch/Fitbit, Galaxy Watch, Xiaomi/Amazfit a Mi Fitness vagy Zepp appal). A telefon önmagában nem méri. |
| Alvás (időtartam, fázisok) | ugyanez az óra/karkötő; telefonos alváskövető app is írhat, de pontatlanabb |
| Testsúly, testzsír rendszeresen | okosmérleg Health Connect-támogatású appal, vagy napi kézi beírás a Fitbe |
| Vérnyomás | Bluetooth-os vérnyomásmérő Health Connect-támogatással (pl. Omron Connect) |
| Séta útvonala (GPS), szintemelkedés | sétánál kézzel indított edzéskövetés a Fitben; az automatikusan felismert séták útvonal nélkül jönnek |
| Folyadék, táplálkozás | kézi naplózó app; sok macera, általában hamar abbamarad |

A legtöbb új információt a pulzus és az alvás hozná, ehhez óra vagy karkötő kell.
