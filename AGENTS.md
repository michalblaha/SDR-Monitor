# Údržba projektu

Každou změnu projektu včetně úprav dokumentace, konfigurace a testů verzuj v Gitu.

1. Pro každý nový commit zvyš číslo verze ve formátu `vMAJOR.MINOR.PATCH`. Při nekompatibilní změně zvyš MAJOR, při přidání zpětně kompatibilní funkce MINOR a při opravě nebo údržbě PATCH. Nižší složky vynuluj.
2. Ve stejném commitu přidej na začátek seznamu v [CHANGELOG.md](CHANGELOG.md) záznam s nadpisem `## vX.Y.Z · YYYY-MM-DD · Název změny`. Použij datum v časovém pásmu `Europe/Prague`.
3. Piš česky a zmiň dopad na používání, nastavení nebo provoz. Neuváděj soukromá měření, obsah chatů ani přístupové údaje.
4. Commit označ Git tagem shodným s číslem verze v changelogu. Při publikaci odešli i tento tag. Již vydané tagy nepřesouvej.
