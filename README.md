# Foundry explain: AI-103 gids

Studiehulp voor het Microsoft-examen **AI-103 (Azure AI App and Agent Developer)**.
Per oefenvraag doet een gids in een echt Edge-venster stap voor stap voor waar je de functie
vindt in de Microsoft Foundry-portal, de Azure-portal of in Microsoft Learn. Elke knop krijgt
een rode rand, en de stap met het antwoord wordt apart gemarkeerd.

## Starten

Vereist: Windows, Python 3.11+ en Microsoft Edge.

```powershell
pip install playwright
cd gids
python gids.py
```

Of dubbelklik op `gids\Start gids.bat`. Er gaat een Edge-venster open met alle 65 vragen.
Klik op een vraag en druk bij elke stap op **Volgende**.

`index.html` is dezelfde lijst als losse webpagina, met per vraag één knop die de draaiende
gids start (`http://127.0.0.1:8765/start?n=<vraag>`).

## Veiligheid en kosten

- De gids **typt nooit een wachtwoord of code**. Op een pc die aan Microsoft Entra hangt, kiest hij
  alleen het werkaccount dat al met Windows verbonden is. Om de rest vraagt hij jou.
- De gids **klikt nooit** op knoppen die iets aanmaken, wijzigen of verwijderen (Create, Deploy, Save,
  Submit, Delete, Assign, Add connection, Run analysis …). Die wijst hij alleen aan. Een rondleiding
  maakt dus niets aan in Azure en kost niets.
- De gids gebruikt een eigen Edge-profiel in `%LOCALAPPDATA%\ai103-gids-profiel`.
- Het project dat hij kiest stel je in met de omgevingsvariabele `GIDS_PROJECT` (standaard `nick`).

## Tests

De tests kosten niets: ze maken geen enkele aanroep naar Azure.

```powershell
cd gids
python -m unittest test_gids -v                # snel, zonder browser
$env:GIDS_E2E = "1"; python -m unittest test_gids -v   # ook headless browsertests op Microsoft Learn
```

## Bestanden

| Bestand | Wat |
| --- | --- |
| `gids/gids.py` | De gids: lokale server, bedieningsvenster en de rondleiding met Playwright |
| `gids/vragen.json` | Per vraag het onderwerp, het antwoord, de stappen en de Learn-bronnen |
| `gids/test_gids.py` | Tests |
| `index.html` | Losse vragenlijst met één knop per vraag |

De samenvattingen en stappen zijn eigen tekst. De oefenvragen zelf staan niet in deze repository.
