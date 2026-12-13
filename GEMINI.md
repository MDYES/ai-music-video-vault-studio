---
description: Harde werkafspraken voor AI Music Video Vault Studio (minimale context, geen autonome runs, actuele ARCHITECTURE.md).
---

# Werkafspraken — AI Music Video Vault Studio

Blauwdruk: `_catalog/ARCHITECTURE.md` (centrale referentie voor paden, modules, entrypoints en SQLite-schema).

## Harde regels
1. **Minimale context & scope:** Lees en wijzig uitsluitend de bestanden die expliciet in de prompt zijn getagd (bijv. `@ARCHITECTURE.md` en `@cloud_sync.py`). Doorzoek de rest van de repo niet tenzij een import, functie of schema aantoonbaar ontbreekt.
2. **Geen autonome live runs:** Voer nooit zelfstandig projectscripts (`python ...`), live MCP-calls, browser-automations of externe downloads (`kling.ai`, Google Flow) uit zonder expliciete toestemming in de prompt.
3. **Blauwdruk synchroon houden:** Werk `_catalog/ARCHITECTURE.md` (altijd <150 regels) in dezelfde iteratie bij zodra een SQLite-tabel/kolom, Python-module, pad of entrypoint wijzigt.
4. **Compacte output:** Geef bij bestaande bestanden >150 regels alleen gewijzigde functies of een duidelijke diff.
