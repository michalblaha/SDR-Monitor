# Historie změn SDR-Monitor

Změny jsou řazené od nejnovějších. Data odpovídají místnímu času v Praze.

## v1.4.0 · 2026-12-24 · Ověření nových a zesílených signálů pomocí rtl_433

- Scanner automaticky ověřuje souvislé IQ po potvrzeném zesílení nebo nárůstu aktivity. Výsledek je vidět v Událostech a doplňuje podklady AI. Mimořádná analýza může na výsledek čekat až 30 sekund.
- U vlastních RAW souborů se ověřuje špička alespoň 15 dB nad mediánem spektra výřezu. Do souhrnu se ukládají rozpoznané modely a počty zpráv bez obsahu zpráv a identifikátorů zařízení.
- Dekodér je součástí obrazu scanneru. Po aktualizaci přes `./sdr up` zpracuje i dosud neověřené platné záznamy těchto nálezů. Není potřeba další rádio.

## v1.3.0 · 2026-12-24 · Archiv RAW IQ, vlastní soubory a širší pásmo 433 MHz

- Scanner ukládá průchody při anomálii do svazku `sdr_iq`. U nálezu s konkrétní frekvencí navíc zkusí po detekci zachytit dvě sekundy souvislého signálu. Běžné skenování během tohoto příjmu krátce čeká.
- V **Událostech** lze stáhnout soubory cs8 a metadata. Dostupnost končí nejpozději za 48 hodin. Při zaplnění 8 GiB vzorků se odstraní nejstarší záznamy. Po odstávce se archiv uklidí před spuštěním webu. Staré vzorky držené pouze v RAM se při aktualizaci ztratí.
- Nová otázka i pokračování chatu přijímají až čtyři cesty v textu nebo v poli **Připojit soubory RAW**. AI vybere parametry výpočtu, který scanner provede nad přiloženými soubory. [Návod](README.md) popisuje také import vlastních nahrávek.
- Profil 433 MHz nově sahá do 440,500 MHz. Přibyl přímý výběr 439,704–440,500 MHz. Staré průchody končící na 440 MHz se neroztahují přes nové frekvence.

## v1.2.1 · 2026-12-24 · Verzování změn

- [Pokyny k údržbě](AGENTS.md) vyžadují pro každý commit novou verzi, odpovídající Git tag a záznam s číslem verze a datem.
- První tři verze dostaly čísla a Git tagy zpětně.

## v1.2.0 · 2026-12-24 · [IQ záznamy anomálií](https://github.com/michalblaha/SDR-Monitor/commit/58f1964e1a4edeb44de5542cab9f6cd0a1e12d3d)

- Scanner při vzniku události detektoru uchová původní IQ bloky z příslušného pásma a měřicího okna. Funguje to i při nedostupnosti AI nebo vyčerpání limitu mimořádných analýz.
- V **Událostech** lze přes **Analyzovat IQ** zadat vlastní otázku. V chatu nad stejným pásmem a obdobím lze zvolit konkrétní záznam. Scanner provede výpočet místně a předá Codexu pouze číselné charakteristiky.
- Platnost IQ je nejvýše 48 hodin od zachycení. Archiv používá nejvýše 1 GiB paměti na vzorky. Restart scanneru nebo vyčerpání prostoru může dostupnost zkrátit. Vypočtené výsledky zůstávají v historii analýz.
- Přibyly testy detekce nad řízeným signálem, výpočtu z původních průchodů, vypršení platnosti a zadání rozboru z prohlížeče.
- Historie změn pokrývá zpětně i první dvě verze. [Pokyny k údržbě](AGENTS.md) popisují její průběžnou aktualizaci.

## v1.1.0 · 2026-12-24 · [Vlastní dotazy a chat](https://github.com/michalblaha/SDR-Monitor/commit/092972344e44b40d6b0d6c7b980bdc1f3df8be6f)

- Přibyly vlastní otázky k novým i dokončeným analýzám, volba přesného časového intervalu do 24 hodin a filtr **Jen chaty**.
- Scanner vyhledá frekvence a rozsahy uvedené v otázce, porovná je s předchozím obdobím a zobrazí naměřené hodnoty vedle odpovědi.
- Diskuse zůstává u původního měření i po obnovení stránky. Navazující dotazy neovlivňují automatická upozornění ani přeměření.

## v1.0.0 · 2026-12-24 · [První veřejná verze](https://github.com/michalblaha/SDR-Monitor/commit/665eeffd7bb874905dc6007443f0e5d48ad19768)

- Příjem z HackRF One s PortaPackem v šesti pásmech. Na macOS zajišťuje USB spojení místní adaptér. Scanner, detektor a pracovní proces Codexu běží přes Docker Compose.
- Scanner zadává hodinové a mimořádné analýzy, řídí ověřovací přeměření a obnovuje frontu po výpadku.
- Webový monitor na portu 8680 poskytuje graf spektra, vodopád, pojmenované signály, události a upozornění v prohlížeči.
- Archiv výkonu uchovává průchody 24 hodin, minutové souhrny 30 dní a hodinové souhrny 365 dní. Součástí projektu je simulace a sada testů.
