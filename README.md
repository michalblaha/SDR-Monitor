# SDR-Monitor · HackRF One a PortaPack na Macu

[Historie změn](CHANGELOG.md)

[Otevřít monitor](http://127.0.0.1:8680/) · [Události](http://127.0.0.1:8680/#events) · [Analýzy AI](http://127.0.0.1:8680/#analyses)

Scanner každou celou hodinu vyhodnotí, která měření jsou uzavřená, a předá jejich souhrn službě AI. Potvrzené změny mohou vyvolat dřívější analýzu. Plánování je součástí scanneru. Po zavření chatu pokračuje v Dockeru.

## Přístup z místní sítě

Docker publikuje web na všech IPv4 rozhraních Macu pod `0.0.0.0:8680`. Z jiného zařízení otevřete odkaz z řádku **V místní síti** ve výpisu `./sdr status`. Při změně sítě nebo IP adresy spusťte tento příkaz znovu. Scanner není třeba restartovat. Na samotném Macu dál funguje [127.0.0.1:8680](http://127.0.0.1:8680/).

**Přístup je bez hesla a přes HTTP.** Kdokoli, kdo má spojení na tento port, může číst výsledky i celé konverzace, zadávat dotazy a analýzy na přihlášeném účtu, měnit názvy signálů a potvrzovat upozornění. Používejte důvěryhodnou síť. Pro omezení na Mac spusťte `SDR_BIND=127.0.0.1 ./sdr up`. Trvalou změnu lze uložit do souboru `.env` jako `SDR_BIND=127.0.0.1`. Změna [publikovaného portu Dockeru](https://docs.docker.com/engine/network/port-publishing/) znovu vytvoří scanner.

V Chromu ověřeném na tomto Macu nejsou systémová oznámení přes HTTP na síťové adrese dostupná. Prohlížeč pro [Notifications API](https://developer.mozilla.org/en-US/docs/Web/API/Notifications_API) vyžaduje bezpečný kontext. Pro zvonek používejte na Macu adresu 127.0.0.1. Seznam událostí a stav nepřečtených upozornění fungují i na síťové adrese.

## Spuštění na tomto Macu

Připojte HackRF s anténou a nechte zařízení volné pro scanner. V Terminálu otevřete složku `SDR-Monitor` a spusťte

```sh
./sdr up
./sdr status
```

Na tomto počítači je Codex už přihlášený. Při prvním použití na jiném Macu jsou potřeba Docker Desktop s Compose, Python 3 a knihovna libhackrf (Homebrew balík `hackrf`). K přihlášení do samostatného svazku kontejneru AI slouží `./sdr login`. Přihlášení lze ověřit spuštěním `docker compose exec -T ai codex login status`.

**Pro oznámení na ploše** otevřete [dashboard](http://127.0.0.1:8680/), klikněte na zvonek **Oznámení** a povolte je v prohlížeči i macOS. Kartu ponechte otevřenou. Uspaná nebo zavřená karta nemůže spolehlivě doručit okamžité oznámení. Nepřečtené události zůstanou v databázi a najdete je přes filtr **Jen nepřečtená upozornění**. Záznam událostí a pravidelné analýzy běží i bez prohlížeče.

**Pro nepřetržité měření** nechte Mac vzhůru a Docker spuštěný. Při restartu Dockeru se běžící služby obnoví a adaptér zkusí spojení znovu. Po restartu Macu nebo odhlášení znovu spusťte `./sdr up`. Skript nemění nastavení spánku ani přihlašovací položky.

| Příkaz | Účel |
|---|---|
| `./sdr up` | Spustí Docker Desktop, sestaví a spustí tři služby, na Macu také USB adaptér. Ověří nové měření. |
| `./sdr status` | Ukáže stav služeb, frontu, počet nepřečtených upozornění a čas příští analýzy. |
| `./sdr logs` | Poslední provozní zprávy, časy v UTC. Zprávy adaptéru jsou v `.run/usb.log`. |
| `./sdr bridge-restart` | Obnoví spojení s USB na Macu bez restartu databáze nebo AI. |
| `./sdr stop` | Zastaví adaptér a služby. Zachová databázi, profily i přihlášení. |
| `./sdr check` | Ověří sestavení, programy a přístup ke zkušebním svazkům bez měření a volání modelu. |
| `./sdr demo`, `./sdr demo-stop` | Spustí nebo zastaví oddělenou [simulaci](http://127.0.0.1:18680/) bez rádia a bez volání AI. |

## Jak číst výsledky

- Přepínejte mezi šesti rozsahy. Kliknutí vybere frekvenci, tažení přiblíží výřez. Tlačítko **Celé pásmo** obnoví výchozí rozsah. Značky známých signálů zůstanou v databázi scanneru a uvidí je uživatelé webu.
- Graf ukazuje maximum a medián poslední dávky. Vodopád má nejnovější data nahoře. Přepínač volí jednotlivé dávky, minuty nebo uzavřené hodiny. Mezery odděluje tmavý pruh. Časové rozestupy mezi řádky se mohou lišit.
- Hodnoty výkonu jsou relativní dB bez kalibrace na dBm. Obsazenost je podíl bodů nad odhadovaným pozadím o 12 dB. Jeden přijímač střídá pásma a může krátké signály minout. Špička sama o sobě neurčuje zdroj ani účel signálu.
- **Události** obsahují nálezy detektoru i vyhodnocení AI. Označení vysoké změny v detektoru popisuje změnu výkonu. Ověření a nejistotu hledejte v **Analýzy AI → Podklady a doporučení**. První týden se tvoří profil.

## Vlastní otázka a chat o analýze

1. V [Analýzách AI](http://127.0.0.1:8680/#analyses) nebo na monitoru zvolte **Spustit analýzu**. Vyberte pásmo a posledních 15 minut, hodinu, 6 či 24 hodin. Přes **Vlastní interval** můžete zadat začátek a konec podle časového pásma prohlížeče, nejvýše 24 hodin od sebe. Scanner vychází z uzavřených oken v minutovém archivu za posledních 30 dní.
2. Do **Otázky pro AI** napište třeba „Jak se změnila obsazenost na 868,3 MHz proti předchozí hodině?“ Po kliknutí na frekvenci v grafu ji lze do otázky vložit tlačítkem. Když otázku vynecháte, dostanete obvyklý přehled změn.
3. V chatu můžete navázat například dotazem „Ve které minutě bylo maximum a jak jistý je závěr?“ Enter zprávu odešle, Shift+Enter vloží nový řádek. Přes **Naměřené hodnoty** porovnáte údaje z archivu s odpovědí AI.
4. U starší analýzy použijte **Zeptat se AI** nebo **Otevřít chat**. Filtr **Jen chaty** řadí konverzace podle poslední otázky. Odkaz na otevřený chat lze uložit. Po zavření stránky zpracování pokračuje.

**Pásmo a čas určuje formulář.** Pro jiné období nebo pásmo spusťte novou analýzu. V jednom dotazu můžete uvést až tři frekvence nebo souvislé rozsahy včetně jednotek, například `433,92 MHz`, `2.412 GHz` nebo `868,1–868,5 MHz`. Scanner vybere nejjemnější dostupné rozlišení v daném výběru. U jednotlivé frekvence ukáže skutečný střed nejbližšího měřeného bodu. Čas maxima označuje začátek měřicího okna. Pomlčka v porovnání znamená chybějící podklady.

**Chat je sdílený.** Otázky a odpovědi se uchovávají v databázi scanneru spolu s analýzou a vidí je každý s přístupem k webu. Nevkládejte hesla ani citlivé údaje. Každé volání Codexu se započítává do využití přihlášeného účtu. Platí limit 1 200 znaků na otázku, tři ruční požadavky za minutu a šest současně nevyřízených požadavků pro celý monitor. Po odeslání vyčkejte v dané konverzaci na odpověď.

## Podrobný rozbor IQ při anomálii

Od verze v1.3.0 ukládá scanner surové vzorky do svazku `sdr_iq` připojeného jako `/iq`. Uložení nečeká na AI. V [Událostech](http://127.0.0.1:8680/#events) najdete přímo u nálezu cesty k dostupným souborům, odkazy ke stažení a tlačítko **Analyzovat IQ**. Vzorky z dřívější verze uložené pouze v RAM se při aktualizaci nepřenesou.

| Příklad cesty ve scanneru | Obsah |
|---|---|
| `/iq/123/sweep.cs8` | Krátké původní IQ bloky z průchodů v minutě anomálie při 20 MS/s. Mezi jednotlivými bloky jsou přeladění. |
| `/iq/123/capture.cs8` | Následný souvislý příjem na pevné frekvenci po detekci, 2 s při 8 MS/s, 32 MB. Signál již mohl skončit. |
| `/iq/123/meta.json` | Časové údaje, pořadí a délky bloků, středy ladění, zesílení, vzorkování a expirace. |

Číslo 123 nahraďte ID nálezu. Oba binární soubory mají prokládané dvojice I, Q jako dvě osmibitová celá čísla se znaménkem bez hlavičky. Průchody jsou seřazené podle dávky, průchodu a frekvenčního výřezu. Jeden USB blok se může opakovat pro dvě různé části FFT. Pro následný příjem se střed posune o 1 MHz od cíle. Přesné ladění uvádí `capture.center_hz`. Zatímco je jediný HackRF přeladěný, běžné skenování krátce čeká. Souvislý soubor může chybět při výpadku, větším počtu nálezů najednou nebo u změn šumu bez konkrétní frekvence.

### Ověření signálu pomocí rtl_433

Při potvrzeném zesílení (`rise`) nebo nové či zvýšené aktivitě (`activity`) scanner automaticky ověří následný souvislý záznam. Využívá stejné prahy a potlačení opakovaných hlášení jako detektor. Při běžném skenování, změně šumu a vymizení signálu se dekodér nespouští. Přerušované průchody `sweep.cs8` zůstávají pro FFT.

Scanner v samostatném vlákně posune vybranou frekvenci do středu, odfiltruje okolí a převede 8 MS/s na 250 kS/s. Program `rtl_433` je součástí obrazu scanneru a čte pouze vzorky z paměti. Další přeladění ani samostatný přijímač nepotřebuje. Ověření běží i bez AI. Po restartu scanner zpracuje i dosud neověřené platné záznamy těchto událostí. Mimořádná úloha AI počká na výsledek nejvýše 30 sekund od svého vzniku.

V **Událostech** a `meta.json` najdete u dostupného záznamu výsledek. Shoda ukazuje možný model v okolí cíle, kde mohl vysílat i jiný zdroj. Bez rozpoznané zprávy mohl signál mezitím skončit nebo používat nepodporovaný protokol. Scanner předává AI souhrn včetně až pěti nejčastějších modelů a počtů zpráv. Identifikátory zařízení a obsah dekódovaných zpráv neukládá.

U vlastního souvislého importu chybí historie. Scanner spustí ověření kolem nejsilnějšího bodu vybraného výřezu, pokud převyšuje medián průměrného spektra výřezu alespoň o 15 dB. Pro dekódování používá vstup od 50 kS/s a nejvýše první dva miliony vzorků po převodu. Výsledek se zobrazí ve **Výpočtu z RAW**. Při chybě dekodéru zůstane rozbor FFT k dispozici.

**Dotaz s přílohami.** V novém dotazu i v chatu otevřete **Připojit soubory RAW** a zadejte každou cestu na vlastní řádek. Cesty můžete vložit také přímo do textu, například „Porovnej /iq/123/sweep.cs8 a /iq/123/capture.cs8. Zůstal po přeladění signál na stejné frekvenci?“ Maximálně čtyři soubory na dotaz. Výběr události v chatu připojí její dostupné záznamy ve stejném pásmu a období. Ručně zadané cesty mohou sloužit i ke srovnání s jinou událostí. Bez nového výběru se používají dřívější výsledky.

AI vybere parametry FFT, frekvenční výřez a počet časových úseků. Scanner ověří parametry, načte vybrané soubory a předá AI výsledky. U průchodů zachová původní velikost FFT. Do Codexu se posílají cesty, metadata, otázka a číselné charakteristiky. Vzorky zůstávají místně. Jeden takový dotaz může vyvolat dvě volání Codexu. Historie chatu a číselné rozbory zůstávají dostupné po expiraci.

**Vlastní soubory.** Do `.run/iq-import/` v adresáři projektu vložte souvislý záznam, například `test.cs8`, a vedle něj `test.cs8.json` s obsahem `{"format":"cs8","sample_rate_hz":8000000,"center_hz":441000000}` upraveným podle příjmu. V dotazu použijte `/imports/test.cs8`. Podporované přípony jsou `.cs8`, `.iq` a `.raw` vždy se stejným formátem cs8. Velikost je 512 B až 64 MiB. Název začíná písmenem nebo číslicí a smí obsahovat ASCII písmena, číslice, tečky, pomlčky a podtržítka. Podadresáře ani odkazy nejsou povoleny. Scanner má k importům pouze přístup pro čtení. Soubory a stažené kopie spravuje jejich vlastník.

**Retence archivu.** Přístup končí s minutovou rezervou před 48 hodinami od začátku okna nebo první dávky. Úklid běží každých pět sekund a před spuštěním webu. Při vypnutém scanneru se fyzické smazání odloží do jeho startu. Po zaplnění 8 GiB vzorků se vyřazují nejstarší události. Metadata a režie souborového systému se počítají zvlášť. Vyrovnávací paměť před detekcí zabere nanejvýš 96 MiB vzorků.

**Síťový přístup.** Každý s přístupem k webu může bez hesla stáhnout IQ událostí a zadávat dotazy včetně importů. Používejte důvěryhodnou síť, případně omezte poslech na tento Mac příkazem `SDR_BIND=127.0.0.1 ./sdr up`.

## Výřez 439,704–440,500 MHz

Profil 433 MHz měří 430–440,500 MHz. V tomto pásmu použijte tlačítko **439,704–440,500 MHz** nebo [otevřete výřez](http://127.0.0.1:8680/#edge433). **Celé pásmo** obnoví plný rozsah. Starší měření končící na 440 MHz zůstávají v archivu. Nový profil se učí samostatně.

## USB na macOS

Scanner v kontejneru určuje pásma, zesílení, délku příjmu i časování. Na Macu běží malý adaptér `scripts/usb_bridge.py`. Přes libhackrf přijímá vzorky a posílá je standardním vstupem `docker compose exec -T` do scanneru. Nemá vlastní časovač analýz ani síťový port. Výpočet spektra, detekce i AI běží ve třech kontejnerech. Aplikace pouze přijímá. RF zesilovač a napájení antény jsou vypnuté.

Adaptér umí po ověření odpovědi PortaPacku Mayhem na `/dev/cu.usbmodemTransceiver1` přepnout zařízení do režimu HackRF. U jiné sériové cesty zvolte režim **HackRF** ručně na PortaPacku. Při potížích ověřte kabel a napájení, ukončete ostatní programy používající přijímač a zkontrolujte `./sdr status`. Při odpojení se adaptér dál pokouší o připojení. Pro vlastní diagnostiku pomocí `hackrf_info` nejprve přijímač uvolněte přes `./sdr stop`.

Při pokusu o přímé předání přes [USB/IP v Docker Desktop](https://docs.docker.com/desktop/features/usbip/) se podařila identifikace HackRF i krátké měření. Při dokončování přenosu spadlo jádro linuxové VM. Nasazená varianta na Macu proto používá popsaný adaptér. Aplikační kontejnery nepotřebují privilegovaný režim, Docker socket ani přístup do domovské složky Macu.

### Přímé USB na Linuxu

Na stroji s Docker Engine a skutečně dostupným zařízením v Linuxu zjistěte cestu pomocí `lsusb`. Pro příklad Bus 001, Device 007 použijte

```sh
export HACKRF_DEVICE=/dev/bus/usb/001/007
docker compose -f docker-compose.yml -f docker-compose.usb.yml run --rm scanner hackrf_info
./sdr up
```

Linuxová větev `./sdr` předá jen vybrané zařízení scanneru. Po přepojení ověřte číslo zařízení a případně opakujte `export` i spuštění. Tato varianta vyžaduje ověření na konkrétním Linuxu. Na Macu používejte běžné `./sdr up`.

## Data a provoz

| Spektrální data | Doba uchování | Odhad po zaplnění |
|---|---:|---:|
| Výkon pro každý průchod, krok 1 dB | 24 hodin | 1,4–1,5 GB |
| Minutové souhrny | 30 dní | 11,7 GB |
| Hodinové souhrny | 365 dní | 2,6 GB |
| RAW IQ událostí | nejvýše 48 hodin dostupnosti | limit 8 GiB vzorků |

Odhad vychází z prvních 55 zaznamenaných minut a prvního hodinového souhrnu. GB zde znamená miliardu bajtů. Za běžného provozu probíhá mazání přibližně jednou za hodinu, takže detail může být dostupný až téměř 25 hodin. Výkon všech průchodů by při plánované četnosti bez komprese zabral přibližně 2,59 GB za 24 hodin před započtením metadat. Pro IQ záznamy událostí se používá samostatný svazek `sdr_iq`.

**Přibližně 16 GB je odhad pro soubory spektra.** Pevný limit v GB není nastaven. Velikost závisí na kompresi a počtu skutečných měření. Navíc je třeba počítat s databází, frontami, profily a úložištěm Dockeru. Historie úloh AI, konverzací a událostí nemá časové omezení. Aktuální velikost souborů v MiB ukáže `docker compose exec -T scanner python - < tests/check_coverage.py`.

Pojmenované svazky `sdr_data`, `sdr_detection`, `sdr_analysis` a `sdr_codex` uchovávají výsledky, profil, fronty a [přihlášení Codexu](https://developers.openai.com/codex/auth/). **Nepoužívejte `docker compose down -v` u provozní sestavy**, pokud chcete tato data zachovat. Při prvním sestavení a pro analýzy AI je potřeba internet. Scanner může dál přijímat a lokálně detekovat změny při nedostupnosti AI.

Compose má pevný název projektu `sdr`, aby přejmenování adresáře nezměnilo používané svazky. Git obsahuje zdrojové soubory, testy a dokumentaci. Místní měření, záznamy, hesla a svazky Dockeru se při klonování nepřenášejí. Pro novou instalaci použijte vlastní přihlášení. Na stejném Dockeru používejte pro provoz vždy jen jednu pracovní kopii projektu.

Do Codexu odcházejí souhrny vybraného časového úseku, kandidáti na změny, srovnání s historií, části předchozích závěrů a případné doplňující měření. Při vlastním dotazu dostane Codex také otázku a dostupné údaje k uvedeným frekvencím. Při pokračování v chatu se přidá původní analýza a až šest posledních výměn z téže konverzace. Surové vzorky IQ, uživatelské značky a původní soubory projektu zůstávají mimo vstup do Codexu.

Podrobnosti měření, omezení, postupy testů a údaje o úložišti jsou v [plánu a popisu nasazení](PLAN.md) a v [ověření funkčnosti](TESTING.md).
