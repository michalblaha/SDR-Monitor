# Plán a nasazení monitoringu rádiového spektra

**Scanner iniciuje všechny AI analýzy.** Tři aplikační služby jsou implementovány v [Docker Compose](docker-compose.yml). V provozu je HackRF One R9 s PortaPackem Mayhem na macOS. Ovládání popisuje [README](README.md), provedené zkoušky a hranice ověření shrnuje [TESTING](TESTING.md).

## Rozdělení práce

| Služba | Odpovědnost | Přístup |
|---|---|---|
| `scanner` | Řízení příjmu, FFT, plánování a fronta AI, archiv, upozornění a dashboard | USB přes adaptér na Macu nebo výhradně zvolené USB zařízení v Linuxu, svazek `iq`, importy jen pro čtení, svazky `data`, `detection` a `analysis`, HTTP na 0.0.0.0:8680 |
| `detector` | Minutové statistiky, historický profil a označení podezřelých změn | Pouze svazek `detection`, bez sítě a USB |
| `ai` | Na žádost scanneru zpracuje jednu úlohu pomocí `codex exec` a vrátí strukturovaný výsledek | Internet, svazky `analysis` a `codex`, bez přístupu k USB či celé databázi |

Provozní konfigurace má `restart: unless-stopped`. Scanner nečeká na spuštění detektoru ani AI. Každý kontejner má kontrolu stavu, souborový systém obrazu pouze pro čtení, dočasný `/tmp` a odebrané linuxové capabilities. Proces AI běží jako uživatel `node`. Přihlášení probíhá samostatně přes `./sdr login`. Přístup skupiny 1000 umožňuje scanneru a AI bezpečně předávat dokončené soubory v `/analysis`.

## USB a režim příjmu

1. Výchozí volbou bylo přímé USB do scanneru. Při testu [USB/IP v Docker Desktop](https://docs.docker.com/desktop/features/usbip/) na tomto Macu proběhla identifikace i krátký příjem. Při ukončování přenosu došlo k pádu linuxového jádra Docker VM. Tato cesta je z nasazení vyřazená.
2. Mac používá lokální adaptér `scripts/usb_bridge.py` a knihovnu libhackrf. Přepnutí z režimu Mayhem proběhne po ověření odpovědi identifikující PortaPack, Mayhem a HackRF One. Adaptér zpracuje pouze omezený soubor parametrů pro příjem a pošle vzorky soukromým kanálem `docker compose exec -T` do scanneru. Po ztrátě spojení se znovu připojí. Nevystavuje hostitelský síťový port.
3. V Linuxu je připravena konfigurace [docker-compose.usb.yml](docker-compose.usb.yml). Kontejner používá stejný přijímací modul přímo přes libhackrf. Je třeba nastavit `HACKRF_DEVICE` pro konkrétní zařízení. Na jiném hardwaru je nutné funkčnost samostatně ověřit.
4. Výpočet spektra probíhá ve scanneru podle [algoritmu hackrf_sweep](https://github.com/greatscottgadgets/hackrf/blob/v2026.01.3/host/hackrf-tools/src/hackrf_sweep.c) s Hannovým oknem a prokládanými bloky. Používá se 20 MS/s, filtr 15 MHz, LNA 16 dB, VGA 20 dB, vypnutý RF zesilovač a vypnuté napájení antény. Aplikace nepoužívá vysílání ani dekódování zpráv. Pro události uchovává scanner dočasné IQ záznamy podle pravidel níže.

## Plán měření

| Klíč | Rozsah v MHz | Přibližné rozlišení | Průchody v dávce | Cílový interval |
|---|---:|---:|---:|---:|
| `ism433` | 430–440,500 | 9,98 kHz | 32 | 2 s |
| `ism868` | 863–870 | 9,98 kHz | 32 | 2 s |
| `vhf` | 30–1000 | 49,50 kHz | 5 | 60 s |
| `wifi24` | 2400–2500 | 98,04 kHz | 10 | 60 s |
| `wifi5` | 5000–6000 | 98,04 kHz | 5 | 60 s |
| `wide` | 1–6000 | 454,55 kHz | 2 | 300 s |

Dvě nejčastěji sledovaná pásma se střídají ve společné dávce. Čas jejich příjmu se proto nesčítá. Ostatní pásma využívají tentýž přijímač. Delší průzkum nebo přeměření může posunout další dávku. Záznam obsahuje skutečné časy a počty průchodů. Úrovně jsou relativní dB. Různé rozlišení FFT a různé zesílení ovlivňují naměřenou úroveň.

## Detekce a kvalita měření

- Každá dávka v `/detection/in` obsahuje osu frekvence, výkon, nastavení, zdroj, časy a očekávaný počet průchodů. Detektor zpracuje uzavřenou minutu. Výstup v `/detection/out` tvoří dva soubory Parquet a závěrečný JSON. Publikace souborů probíhá atomickým přejmenováním. Vadný vstup se odloží a vyvolá provozní upozornění.
- Profil rozlišuje pásmo, zdroj, nastavení a frekvenční osu. Základ tvoří medián až 15 platných oken a medián absolutních odchylek. Od dvou dostupných předchozích dnů se pro úroveň používá stejná místní hodina v historii až sedmi dnů. První týden se označuje učení profilu.
- K detekci je třeba alespoň pět platných předchozích oken. Pod 80 % očekávaných průchodů se aktuální okno nepoužije k učení ani novému nálezu. Mezera se nevyplňuje nulami. Při souvislé anomálii se změněné hodnoty nepřebírají jako běžný stav.
- Sleduje se opakovaný nárůst alespoň o 15 dB nad běžnou úroveň se zohledněním rozptylu, pětinásobný růst obsazenosti, vymizení obvyklé nosné ve třech měřeních a nárůst šumového pozadí o 8 dB v pěti souvislých minutových oknech. U krátkých dávek pod 12 průchodů se nárůst potvrzuje v další dávce. U průzkumu celého rozsahu musejí souhlasit oba průchody i následující průzkum.
- Sousední body se slučují. Scanner sleduje polohu a rozsah nálezu a omezuje opakování. Zvýšení závažnosti může vyvolat nové upozornění.

## Kdy scanner zadá AI analýzu

| Spouštěč | Akce |
|---|---|
| Každá celá hodina | Po uzavření dat vloží jednu úlohu za předchozí hodinu. Intervaly eviduje v UTC, dashboard zobrazuje Europe/Prague. První hodina smí být částečná. |
| Potvrzená anomálie | Zadá mimořádnou analýzu. Pravidelný termín zůstane zachován. |
| Žádost z dashboardu | Zadá přehled nebo rozbor konkrétní otázky pro zvolené pásmo a období do 24 hodin. |
| Další zpráva v chatu | Připojí otázku k existující analýze se stejným časem a měřením. |
| Obnovení provozu | Doplní nezpracované intervaly, pro které existují data. Celý interval bez dat označí jako provozní mezeru. |

Scanner vkládá do `/analysis` souhrn, srovnání s předchozím obdobím a dostupnými dny před 1, 2 a 7 dny, kvalitu měření, výběr nálezů a část minulých závěrů. AI nemá plánovač. Spouští `codex exec` v dočasné pracovní složce s vypnutým shellem, vyhledáváním a subagenty, s režimem pouze pro čtení a se schématem JSON. Odpověď obě strany kontrolují. Scanner přijme pouze odpověď odpovídající čekajícímu pokusu. Při chybě nebo vypršení limitu 300 s opakuje úlohu s rostoucí prodlevou od 15 s do jedné hodiny.

Po mimořádné analýze lze provést jediné přeměření na skutečně naměřené frekvenci z daného pásma do hodiny od události. Scanner omezí rozsah na 2 MHz, použije 64 průchodů a krok přibližně 5 kHz. AI může dostat výsledek ke kontrole. Platí společný strop šesti mimořádných analýz a kontrol za klouzavou hodinu. Pravidelné a ruční analýzy mají vlastní pravidla.

## Analýza na dotaz a konverzace

- `POST /api/analyze` přijímá volitelné pole `question` spolu s pásmem `band` a intervalem `start`, `end` v sekundách UTC. Prázdná otázka zachovává druh úlohy `manual`. Otázka vytvoří samostatnou analýzu `question`.
- `GET /api/chat?id=…` načte původní analýzu a nejnovějších 20 navazujících odpovědí. Parametr `before` přijímá `seq` první zobrazené odpovědi. `GET /api/older?kind=threads` řadí konverzace podle posledního dotazu.
- `POST /api/chat` přijímá `id` původní analýzy, `previous_id` poslední zobrazené odpovědi a `question`. První navazující zpráva má `previous_id` stejné jako `id`. Scanner vyžaduje dokončenou předchozí odpověď. Dvojí doručení téhož dotazu vrátí stejnou úlohu, pokud v konverzaci mezitím nepřibyla další zpráva. Požadavky POST používají JSON a hlavičku `X-SDR: dashboard`.
- Každá odpověď `chat` má vlastní záznam ve stejné frontě. Scanner při odeslání přiloží uložený vstup a výsledek původní analýzy, nejvýše šest posledních výměn ze stejné konverzace a poslední výběr frekvencí. U dlouhých zpráv omezí počet přiložených výměn podle velikosti. Uložená historie zůstane celá.
- Při uvedení konkrétní frekvence nebo rozsahu vybere scanner odpovídající profil s nejjemnějším rozlišením z původního měření. Čtení minutových souborů probíhá mimo zámek databáze. Pro jeden bod používá nejbližší střed FFT, pro rozsah body uvnitř výběru. Pokud je interval užší než rozestup bodů a žádný střed v něm neleží, použije nejbližší bod ke středu intervalu.
- Za zvolené i předchozí stejně dlouhé období s totožným profilem spočítá maximum, čas okna s maximem, medián dílčích mediánů, obvyklou úroveň, počty průchodů a obsazenost váženou počtem průchodů. Přidá vývoj v nejvýše šesti časových úsecích. Chybějící údaje označí. Informace o frekvenci už uložené v původním dotazu nebo posledních výměnách lze znovu použít po vypršení retence minutových souborů.
- Přednost mají mimořádné analýzy, kontroly přeměření a pravidelné hodiny. Ruční požadavky včetně chatu sdílejí limit tří za klouzavou minutu a šesti nevyřízených požadavků. Dotazy `question` a `chat` jsou oddělené od automatických hlášení. Jejich odpovědi scanner vynechává při sestavování budoucích souhrnů a neumožňuje jim spustit upozornění ani přeměření.

## Uchování vzorků při anomálii

Při příjmu přes adaptér macOS nebo přímo přes libhackrf uchovává scanner v paměti původní osmibitové dvojice I/Q z úseků, které skutečně použil při FFT. Přenáší se část USB bloku zvolená pro dané rozlišení. Z každého dokončeného průchodu si scanner pamatuje vazbu na konkrétní USB blok a použitou část spektra. Simulace, přehrávání CSV a režim externího programu `hackrf_sweep` skutečné IQ neposkytují.

Při běžném minutovém okně pokrývá vyrovnávací paměť nejvýše tři minuty nebo 96 MiB vzorků. Po vzniku nové události typu `signal` si scanner ponechá bloky pro odpovídající výřez po 5 MHz ze stejného okna. Záznam se zveřejní ve svazku `iq` v adresáři podle ID události po atomickém zápisu metadat. Limit vzorků je 8 GiB. Při nedostatku prostoru odcházejí nejdříve nejstarší záznamy. Dostupnost končí 47 hodin 59 minut od začátku okna nebo první dávky, podle toho, co bylo dříve. Kontrola při čtení je nezávislá na úklidu každých pět sekund. Po odstávce se soubory kontrolují a mažou před spuštěním webu.

U nálezu s konkrétní frekvencí přijímací vlákno po aktuální dávce zkusí souvislý příjem 2 s při 8 MS/s. Ve frontě jsou nejvýše čtyři požadavky. Po 20 s čekání se požadavek přeskočí. Mezi dvěma takovými záznamy proběhne alespoň jedna běžná dávka. Bloky z původní minuty se zachovají i při selhání následného příjmu. Jediný přijímač nemůže ve stejnou chvíli pokračovat ve skenování.

Obě cesty pro dotazy přijímají `raw_paths` jako pole cest nebo text s jednou cestou na řádek. Scanner doplní cesty uvedené přímo v otázce. Povolené formáty popisuje [README](README.md). AI ve zvláštním kroku vybírá pouze číselné parametry rozboru. Scanner ověří parametry, provede omezený výpočet nad přílohami a znovu zařadí stejnou úlohu s výsledky. Model nemůže přidávat soubory ani spouštět příkazy. Přes GET jsou přístupné výhradně tři povolené soubory platné události v `/iq/<id>/`. Importy nejsou ke stažení.

Uživatel může předat celé kladné `iq_event_id` spolu s otázkou v `POST /api/analyze` nebo `POST /api/chat`. Scanner kontroluje pásmo, interval a dostupnost. Znovu spočítá FFT samostatně pro každý blok a předá pouze statistiky. Počet překročení mediánu daného výřezu o 12 dB používá jinou referenci než dlouhodobá obsazenost detektoru. Převzatý výpočet ve vlákně označuje `iq_summary_from_history`. Žádný dotaz neprodlužuje životnost vzorků.

## Upozornění a archiv

Výrazný nárůst alespoň o 35 dB, potvrzené zvýšení šumu a závažné provozní poruchy se hlásí lokálně i bez AI. Při ztrátě příjmu se kontroluje doba od posledního měření. Detektor i AI zapisují pravidelný stav. AI může vyžádat upozornění při závažnosti `high` či `critical`. Doručení na plochu vyžaduje otevřený dashboard v bezpečném kontextu a povolení prohlížeče. Na Macu používejte pro oznámení 127.0.0.1. Síťový přístup na všech IPv4 rozhraních je přes HTTP bez hesla. Testovací sestavy zůstávají na 127.0.0.1.

Scanner je jediný zapisovatel do `/data/monitor.db` v režimu SQLite WAL. Uchovává časové intervaly, úlohy, nálezy, odpovědi a uživatelské značky. Podrobné spektrum po průchodech s krokem 1 dB je v `/data/detail` na 24 hodin, minutové souhrny v `/data/minutes` na 30 dní a hodinové souhrny v `/data/hours` na 365 dní. Retence se kontroluje přibližně jednou za hodinu. Hodinový medián je medián minutových mediánů. Maximum zachovává nejsilnější vzorek.

Při poklesu volného místa ve svazku pod 2 GiB se vydá upozornění, pod výchozí 1 GiB nebo při 2400 čekajících dávkách se příjem pozastaví. Volné místo uváděné uvnitř Dockeru se může lišit od místa na fyzickém disku Macu. Adaptér na Macu navíc pozastaví příjem při poklesu volného místa na disku s projektem pod 2 GiB. Provozní data zůstávají oddělena od syntetických testů a původních historických záznamů.
