# AGENTS.md — Vaste spelregels voor dit project

Deze spelregels gelden voor **alle** toekomstige sessies in `ai-music-video-vault-studio`.

## 1. Modulair werken
- Houd **voorkant/interface (frontend)**, **videobewerking**, **audiobewerking** en **opslag/sync** strikt gescheiden in eigen, overzichtelijke Python-bestanden.
- Voeg nieuwe logica altijd toe in de juiste module in plaats van één groot bestand verder te laten groeien.

## 2. Alleen aanpassen wat nodig is
- Pas bij een opdracht **alleen het specifieke bestand** aan dat nodig is voor die wijziging.
- Herschrijf nooit ongevraagd de rest van de app, en raak geen ongerelateerde functies, styling of documentatie aan.

## 3. Nooit automatisch committen of pushen
- Voer **NOOIT** automatisch een `git commit` of `git push` uit.
- Wacht altijd tot de gebruiker expliciet aangeeft dat de wijziging lokaal getest is en opgeslagen mag worden op GitHub.

## 4. Geen ongevraagde library-installaties of updates
- Installeer, upgrade of downgrade **NOOIT** Python-libraries of andere packages zonder eerst expliciete toestemming van de gebruiker te vragen.
- Houd `requirements.txt` vastgepind op geteste versies.

## 5. Behoud van werking & akkoord vooraf
- Behoud alle bestaande functionaliteit en gebruikersdata (zoals `catalog.db`, scènes, prompts en instellingen).
- Voer geen grote aanpassingen of herstructureringen uit zonder eerst een kort, begrijpelijk plan te tonen en expliciet akkoord van de gebruiker te krijgen.

## 6. Strikt token-zuinig werken
- Lees en wijzig bij elke taak uitsluitend de specifieke module(s) die direct bij het probleem of de gevraagde functie horen. Open geen ongerelateerde `ui/*.py`-bestanden of de rest van de repository tenzij een import of test dat strikt vereist.
