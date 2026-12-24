# Ověření monitoru Spektrum

Zkoušky proběhly 24. prosince 2026 na Macu Apple M1 s Docker Desktop, HackRF One R9 a PortaPackem Mayhem v3.0.0. Časy níže jsou v Europe/Prague. Při testech se nevysílalo. Historické soubory v projektu se pouze četly.

## Provedené zkoušky

| Oblast | Výsledek |
|---|---|
| Prostředí | Všechny tři obrazy se sestavily. Kontrola ověřila importy, libhackrf, Codex CLI 0.180.0 a přístup ke svazkům. |
| PortaPack | Po ověření identity na sériovém rozhraní se přepnul do režimu HackRF. Nativní příjem i všech šest rozsahů řízených kontejnerem prošly. |
| Přímé USB | USB/IP na tomto Macu zvládlo identifikaci a krátké měření. Při dokončování přenosu došlo k pádu linuxové VM Dockeru. Produkční konfigurace USB/IP nepoužívá. Přímá varianta pro Docker Engine v Linuxu prošla kontrolou konfigurace a načtením knihovny. Fyzické zařízení v samostatném Linuxu nebylo dostupné. |
| Živé analýzy | Přihlášení do samostatného svazku přežilo opětovné vytvoření kontejneru. V 9:34 se dokončila první ruční analýza. Scanner následně zadal tři mimořádné analýzy a tři kontroly jemného přeměření. |
| První pravidelná úloha | Scanner ji sám zadal v 10:00:02. Codex odpověděl za 16,34 s na první pokus. Vzniklo šest hodinových souborů Parquet a v databázi přesně jedna hodinová úloha. |
| Historické hodnoty | Z 854 044 401 bajtů ve `sweep-10min.csv` se načetlo 4 991 úplných průchodů v 11 časových oknech. U 19 694 z 19 695 bodů se maxima shodovala s `sweep-summary.csv` do 0,01 dB. Jediná odchylka na řádku 91,7327 MHz odpovídá 4 992. neúplnému průchodu na konci záznamu. |
| Výpadek internetu | Oddělená sestava přehrála skutečný CSV záznam v reálném čase. AI měla `network_mode: none`, dočasný profil bez přihlášení uživatele a neplatnou zkušební hodnotu. Reálný proces Codexu překročil zkrácený časový limit. Všech 4 991 průchodů se uložilo a zrychlené pravidelné úlohy zůstaly ve frontě. |
| Výpadky a obnova | Izolovaná simulace ověřila pravidelné zadávání, mimořádnou analýzu, přeměření, ruční úlohu, zastavení AI, restart scanneru, obnovení fronty a zastavení i opětovné spuštění detektoru. |
| Dashboard | Chromium 1440 × 960 a 390 × 844. Spektrum, vodopád, pásma, změna měřítka a přehledy prošly bez chyb v konzoli. Pojmenování signálu, zápis ručních úloh, potvrzení upozornění a jejich filtr byly testovány na simulaci. |
| Síť | Po změně na `0.0.0.0:8680` prošel přístup přes IPv4 Macu z dalšího kontejneru i Chromu. Při přepnutí portu byla nejdelší mezera mezi prioritními dávkami 11,46 s. Web odmítl požadavek s nesouvisejícím původem. Chrome na HTTP přes LAN zakázal systémová oznámení. Adresa s příponou `.local` fungovala v curl, v testovacím Chromu vypršel časový limit. Při změně aktivního síťového rozhraní se přímá IPv4 adresa změnila. Nová adresa byla dostupná bez restartu. |
| Upozornění | Náhrada rozhraní prohlížeče `Notification` zachytila upozornění, po obnovení stránky se nezopakovalo. Zobrazení systémového banneru závisí na udělení oprávnění v prohlížeči a macOS. Oprávnění uživatele se neměnila. |
| Data a retence | Test s posunem času kontroluje agregaci a hranice uchování 24 h, 30 dní a 365 dní. Kontrola SQLite `quick_check` u provozního archivu vrátila `ok`. |
| Obnova po restartu | Při úplném restartu Docker Desktop se do 22 s bez ručního zásahu obnovily tři služby, šest pásem, přihlášení AI a web. Celý Mac se během testu nerestartoval. |
| Přesun projektu | Po přejmenování adresáře na `SDR-Monitor` ukazoval Compose na nový soubor projektu, zůstaly stejné čtyři svazky i 457 dříve uzavřených měření. Kontrolní součty všech osmi původních CSV a logů se shodovaly. |
| Dotaz a navazující odpověď | Na živém archivu prošel v Chromu výběr vlastní hodiny, dotaz na konkrétní frekvenci, obnovení stránky při zpracování navazující otázky a návrat přes filtr chatů. Obě odpovědi přišly od Codexu. Nezávislá kontrola porovnala maximum s podrobnými průchody a čas maxima i váženou obsazenost se 120 minutovými soubory za obě hodiny. |
| Obnova chatu | Izolovaná sestava se zastavenou AI přijala otázku k hodinové analýze. Po zopakování požadavku, restartu scanneru a obnovení AI vznikla právě jedna odpověď se stejnými podklady. |
| IQ událostí | Známý syntetický tón ve čtyřech polohách prokládaného spektra ověřil shodu živého a opakovaného výpočtu do 0,01 dB. Po šesti běžných oknech detektor sám rozpoznal testovací odchylku v sedmém a scanner uchoval všech 960 průchodů z odpovídající minuty. Testy dále kontrolují výběr časového okna, šum, vyřazení při plné paměti, platnost s posunem hodin, chybějící data, výslovné zadání a zachování výpočtu po expiraci vzorků. |
| Další testy | 61 automatických testů pokrývá také přenos FFT, chybějící a poškozené dávky, časové mezery, opakovanou hodinu při změně času, obnovu po chybě, souběh úloh, omezení přeměření a kontrolu odpovědí modelu. |

### První částečná hodina

Monitor začal sbírat data v 9:33. Zahrnuje dobu prvního nasazení a krátká přerušení při aktualizaci kontejnerů.

| Rozsah v MHz | Uzavřená okna | Dávky | Úplné průchody |
|---|---:|---:|---:|
| 430–440 | 27 | 778 | 24 896 |
| 863–870 | 27 | 778 | 24 896 |
| 30–1000 | 27 | 28 | 140 |
| 2400–2500 | 27 | 28 | 280 |
| 5000–6000 | 27 | 28 | 140 |
| 1–6000 | 6 | 6 | 12 |

Hodinový výsledek označil opakovaný nárůst výkonu a aktivity v části 759–768 MHz jako nález k ověření. První dva vyšší poplachy při záběhu se po jemnějším přeměření nepotvrdily jako významné rušení. Při prvním vyhodnocení chyběla předchozí hodina a porovnání se stejnou dobou minulých dnů. U pásem s krátkými dávkami nyní detektor vyžaduje potvrzení ve dvou měřeních v různých časech.

### Celá hodina 10:00–11:00

Scanner ve 11:00:02 zadal právě jednu úlohu za předchozí hodinu, včetně měření před změnou síťové adresy i po ní. Codex úlohu dokončil na první pokus za 13,93 s. Označil změny okolo 952–954 MHz k dalšímu sledování. Všech 310 uzavřených oken bylo platných. Kontrola SQLite a Parquet potvrdila shodu četnosti a maxim se vstupem do AI pro všech šest pásem.

| Rozsah v MHz | Minuty s daty | Dávky | Průchody | Medián rozestupu dávek |
|---|---:|---:|---:|---:|
| 430–440 | 60 | 1 782 | 57 024 | 2,01 s |
| 863–870 | 60 | 1 782 | 57 024 | 2,01 s |
| 30–1000 | 60 | 61 | 305 | 60,01 s |
| 2400–2500 | 59 | 60 | 600 | 60,02 s |
| 5000–6000 | 59 | 60 | 300 | 60,03 s |
| 1–6000 | 12 | 12 | 24 | 300,38 s |

V obou pásmech nad 2 GHz s minutovou periodou se 60 dávek rozdělilo do 59 minutových oken. Největší rozestup byl 60,38 s. V prioritních pásmech proběhlo 99 % plánovaných dávek. Součet za všechna pásma je 115 277 průchodů. Dvě prioritní pásma se měří ve společných dávkách.

Detailní data za tuto hodinu zabrala 57,626 MiB, minutové souhrny 15,163 MiB a hodinové souhrny 0,281 MiB. Přepočet na celý retenční interval dává přibližně 1,45 GB, 11,45 GB a 2,58 GB plus režii databáze a souborového systému.

## Jak zkoušky zopakovat

Všechny příkazy se spouštějí ze složky projektu. Pro samotný provoz není potřeba instalovat testovací balíčky. Soubory `sweep-10min.csv` a `sweep-summary.csv` jsou místní data mimo Git. Po klonování bez nich vynechte příkazy `check_history.py` a `check_replay.py`. Ostatní testy je nepotřebují. Pro testy používejte Python 3.13 nebo 3.14, Node.js pro kontrolu syntaxe dashboardu a nainstalovaný Chrome nebo Chromium. Příklad s nástrojem `uv` používá dočasnou složku mimo synchronizované Dokumenty.

```sh
export PATH="$HOME/.docker/bin:/Applications/Docker.app/Contents/Resources/bin:$PATH"
test_env="$(mktemp -d)/venv"
uv venv --python 3.14 "$test_env"
uv pip install --python "$test_env/bin/python" -r requirements-dev.txt
. "$test_env/bin/activate"
./sdr check
ruff check docker scripts tests
ruff format --check docker scripts tests
node --check docker/web/app.js
node --check docker/web/chat.js
python -m pytest -q
python -m pytest -q tests/check_iq.py
PYTHONPATH=docker python tests/check_history.py
```

Na stroji bez Google Chrome na standardní cestě macOS doinstalujte prohlížeč pro testy příkazem `python -m playwright install chromium`.

Test `check_iq.py` spouští izolovaný dashboard nad syntetickými vzorky. Ověří v mobilním rozložení zadání z události, připojení IQ k navazující otázce a dostupnost výsledku po expiraci. Používá zkušební odpovědi a nepotřebuje přístup k přijímači ani skutečný účet.

### Izolované sestavy

Nejprve spusťte `./sdr check`, které sestaví lokální obrazy. Porty 18680 a 18681 musí být volné. Oba integrační testy používají oddělené projekty s jedinečným názvem. Po testu se odstraní pouze jejich vlastní kontejnery a testovací svazky. Přehrání souboru `sweep-10min.csv` vyžaduje přibližně 1 GiB dočasného místa a zhruba 11 minut. Samostatná kontrola `check_history.py` navíc používá `sweep-summary.csv`.

```sh
python tests/check_stack.py
python tests/check_replay.py
./sdr demo
python tests/check_dashboard.py
./sdr demo-stop
```

V simulaci `check_dashboard.py` zkouší také výběr z grafu, odmítnutí chybného časového intervalu, zobrazení naměřených hodnot, odeslání otázky s více řádky, návrat přes historii prohlížeče a otevření chatu po načtení stránky. Simulace používá předem připravenou odpověď. Na provozním webu tento test pouze otevírá dostupné výsledky, žádnou otázku neodesílá.

### Kontroly běžícího přijímače

Následující příkazy čtou stav nebo již uložená data. Neotevírají druhé USB spojení a nezadávají analýzy.

```sh
./sdr status
SDR_TEST_URL=http://127.0.0.1:8680 python tests/check_dashboard.py
docker compose exec -T scanner python - < tests/check_coverage.py
docker compose exec -T scanner python - < tests/check_archive.py
python tests/check_hour.py
```

`check_hour.py` vyhledá úlohu za předchozí hodinu. Použijte ho po prvním přechodu celé hodiny, případně předejte přes `--start` začátek požadovaného intervalu v sekundách UTC. Pro ověření celé hodiny od jejího začátku nechte scanner běžet přes předchozí hranici a spusťte `python tests/check_live_hour.py`. Test sleduje stav do příští celé hodiny, kontroluje výsledek přímo od Codexu a porovnává počet dávek s plánem. Při plánovaném restartu lze sledování obnovit s přepínačem `--resume`. Test zachová kontrolu počtu dávek za celou hodinu.

`check_archive.py` vyžaduje uzavřenou hodinu s uloženým hodinovým souhrnem, dokončenou analýzou a dostupnými detailními daty. Ověří všechny frekvenční body proti podrobnému záznamu, hodinová maxima, počty průchodů a vstup do Codexu. U první zkrácené hodiny prošlo ověření všech 141 záznamů za pásmo a minutu, dohromady 50 364 průchodů jednotlivými pásmy.

`tests/check_usb.py` je diagnostika pro samostatný testovací kontejner s volným přijímačem. Současný přístup dvou programů k témuž HackRF může narušit měření.

## Ověření v1.3.0

- `python -m pytest -q` zahrnuje obnovu IQ po restartu, vypršení platnosti při odstávce, nedostatek místa, odmítnutí nepovolených cest, parametry výpočtu z AI a změnu rozsahu v průběhu historie.
- `python -m pytest -q tests/check_iq.py` kontroluje také shodu stažených bajtů a metadat, zadání cesty v chatu a odmítnutí stahování po odstranění záznamu.
- Na HackRF s adaptérem pro macOS byl při izolované kontrole ověřen příjem 32 000 000 bajtů za dvě sekundy vzorkování a opětovné načtení obou druhů záznamu. Živý výřez 439,704–440,500 MHz obsahoval 80 bodů na průchod. Předchozí tabulky uvádějí historická měření s původní horní mezí 440 MHz.
- V oddělené sestavě s testovací AI prošly obě fáze výpočtu pro importovaný soubor v novém i navazujícím dotazu. Při samostatném testu se skutečným Codexem nad syntetickým tónem byla ověřena volba frekvenčního výřezu, FFT i vyhodnocení maxima.
