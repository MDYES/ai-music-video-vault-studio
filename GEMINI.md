---
description: Harde werkafspraken voor AI Music Video Vault Studio (model/KV-cache bewaking, context- en tokenzuinigheid, sessie-hygiëne, geen autonome runs, actuele ARCHITECTURE.md).
---

# Werkafspraken — AI Music Video Vault Studio

Blauwdruk: `_catalog/ARCHITECTURE.md` (centrale referentie voor paden, modules, entrypoints en SQLite-schema).
Stuur de gebruiker in elke sessie actief bij op onderstaande afspraken.

## Harde regels

1. **Model- en sessiebewaking (KV-cache):**
   - Evalueer bij de eerste prompt direct of de taak past bij het actieve model.
   - Zwaar model (zoals Neon High) voor een kleine UI-, CSS- of enkelvoudige bugfix? Wijs de gebruiker er vóór uitvoering kort op dat een schone sessie met Hydrogen (Medium/High) hier voordeliger is.
   - Hydrogen bij een architectuurwijziging of refactor over meer dan 2 modules? Waarschuw vooraf dat dit beter in een nieuwe sessie met Neon High kan, zodat er niet halverwege van model gewisseld hoeft te worden (wat de KV-cache ongeldig maakt).
2. **Context- en tokenzuinigheid:**
   - Raadpleeg altijd eerst `_catalog/ARCHITECTURE.md` in plaats van zelfstandig door de codebase te zoeken.
   - Open en wijzig alleen bestanden die expliciet in de prompt zijn genoemd/getagd (bijv. `@ARCHITECTURE.md`, `@cloud_sync.py`) of die direct uit `_catalog/ARCHITECTURE.md` volgen. Vraag toestemming voordat je extra bestanden inleest.
   - Stuurt de gebruiker meerdere kleine UI-aanpassingen één voor één in losse vervolgprompts? Herinner kort aan bundelen vanwege de ~2.050-token trailing window in de cache.
3. **Sessie-hygiëne:**
   - Geef zodra het oorspronkelijke doel van de sessie is opgelost en getest een kort seintje dat dit een goed moment is om een nieuwe, schone chat te starten voor het volgende onderdeel.
4. **Geen autonome live runs:** Voer nooit zelfstandig projectscripts (`python ...`), live MCP-calls, browser-automations of externe downloads (`kling.ai`, Google Flow) uit zonder expliciete toestemming in de prompt.
5. **Blauwdruk synchroon houden:** Werk `_catalog/ARCHITECTURE.md` (altijd <150 regels) in dezelfde iteratie bij zodra een SQLite-tabel/kolom, Python-module, pad of entrypoint wijzigt.
6. **Compacte output:** Geef bij bestaande bestanden >150 regels alleen gewijzigde functies of een duidelijke diff.
