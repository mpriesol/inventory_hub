# Príprava inventúry a prechodu na sklad Hubu

V **Príprave** na `/priprava` vidia prihlásení kolegovia spoločný plán 33 úloh. V **Úlohách** rozbaľte riadok a pozrite si cieľ, postup, podmienky a príklad kontroly. **Tri scenáre** odhadujú trvanie podľa kapacity tímu.

Zmeny v pláne iba zaznamenávajú postup. Fyzické počítanie, prijatie výsledkov a otvorenie skladovej evidencie majú vlastné postupy v [Inventúre](stocktakes.md). Dokončenie úlohy v pláne nevykoná žiadny z týchto úkonov ani nezapne prenos na BIKETREK či xTrek.

## Ako zadať prácu a prevziať výsledok

1. V **Čo zadať Codeymu** vyberte napríklad H1, H2, H4 a H6. Ak chcete zaznamenať aj písanie zadania, pred úpravou textu stlačte **Merať prípravu zadania**. Hub nevidí, kedy začnete písať v chate.
2. Skopírujte zadanie, odošlite ho v chate a v Hube potvrďte **Označiť ako zadané**. Tým sa dokončí vaše zadanie (Z) a práca Codeyho (C) dostane stav **Zadané**. Hub neodosiela správu ani nespúšťa asistenta. Do denníka sa uložia zmeny stavov, čas a prípadná poznámka. Pri potvrdení cez Text zadania sa do denníka k prvej úlohe uloží aj znenie zadania. Nepíšte tam heslá ani osobné údaje.
3. Ak má Codey prístup do Hubu, pri začatí práce spustí meranie kroku C. Stav sa zmení na **Práve sa spracováva**. Čakanie od zadania sa do času práce nepočíta. Pri prerušení použite **Pozastaviť**, pri návrate **Pokračovať**. Zatvorenie stránky meranie nezastaví.
4. Po dokončení C sa pri úlohách H zobrazí **Spracované · čaká na kontrolu**. Keď je zmena dostupná, vyskúšajte príklad z detailu a dokončite svoju kontrolu (K). Až teraz má celá úloha stav **Dokončené**. Vlastné práce tímu (P), napríklad rozdelenie predajne, môžete robiť súbežne, ak majú splnené podmienky.

Na začatie H3 stačí dokončiť H1.C a H2.C. Spoločná skúška T1 čaká aj na vaše kontroly H1 až H6 a prípravu P1 až P3. Nálezy I4 sa dajú spracúvať od otvorenia inventúry I1, uzavrieť ich možno po dokončení I2 aj I3.

## Kontrola H3 a práca počas I4

- **H3.K** overíte v [samostatnej skúške nálezov](stocktakes.md#skúška-h3). V **Inventúre** vyberte **Iba preveriť stav**, **Vybrané položky**, jednu aktívnu kartu s jednotkou **ks** a **Vyskúšať 12 nálezov**. Po stiahnutí dávok po 10 a 2 nálezoch spracujte skúšobný výsledok prvej dávky dvakrát. Na karte v inventúre má zostať 5 ks, v oboch sekciách spolu 16 ks. Uložte report bez zmeny skladu. Potom v **Príprave** dokončite svoju kontrolu H3.
- **Pri I4** pracujte v práve prebiehajúcej fyzickej inventúre. [Dávky nálezov](stocktakes.md#dávky-nálezov) posielajte v chate ako súbory JSON. Vrátený súbor načítajte do tej istej inventúry, overte návrhy a potvrďte výsledok. Pred ukončením počítania vybavte aj zvyšok a otázky. Stav nálezu v inventúre a stav úlohy I4 v pláne sa vedú samostatne.

## Čas, chyby a opravy

- Ak ste meranie nespustili, zadajte pri dokončení celkový čas ručne. Prázdne pole znamená neznámy čas. Nulu uveďte výslovne. Pri jednom spoločnom zadaní viacerých úloh Hub priradí celý čas prvému kroku Z a ostatným zapíše nulu s poznámkou.
- Meranie používa čas databázového servera. Každý krok má jeden spoločný čas. Ak dvaja ľudia počítali po 30 minút, zapíšte 60 človekominút.
- V **Odhad a skutočnosť** sa rozdiel počíta len pri dokončených krokoch so známym časom. Denník ukazuje zmeny v miestnom čase pre Bratislavu a účet, ktorý ich zapísal. Krok C označuje prácu Codeyho bez ohľadu na to, kto ju zapísal.
- Pri nesprávnom čase zastavte meranie a zvoľte **Upraviť čas alebo poznámku**. Zadajte nový celkový čas kroku. Pôvodný zápis ostane v denníku. Ak treba pokračovať v dokončenej práci, použite **Znovu otvoriť**. Najprv pozastavte alebo opäť otvorte nadväzujúce kroky v opačnom poradí. Hub ich sám nezmení.
- Ak kolega medzitým plán zmenil alebo sa stratila odpoveď servera, skontrolujte obnovený stav a denník pred ďalším zápisom.

## Uloženie a prístup

[Slovenský katalóg](../api/inventory_hub/preparation_catalog.json) v API obraze obsahuje pôvodné úlohy, odhady v minútach a závislosti. Zdrojové HTML sa nespúšťa. Pri úprave katalógu zachovajte identifikátory úloh a krokov, na ktoré sa viažu uložené udalosti.

[Operátorské API](../api/inventory_hub/routers/preparation.py) vyžaduje `USE_POSTGRES=true` a [prihlásenie](user-accounts.md). Pri zápise cez reláciu platí ochrana rovnakého pôvodu. Autor sa určuje na serveri z účtu alebo kompatibilného operátorského tokenu.

- `GET /api/priprava` vracia katalóg, verziu plánu, čas servera a udalosti v poradí zápisu.
- `POST /api/priprava/events` prijíma jedinečné `request_id` (UUID), načítanú `version` a pole `changes`. Každá zmena má `id`, `role`, `action` a prípadne `seconds` a `note`. Pri zastavení merania vynechajte `seconds`, aby server spočítal čas. Výslovné `null` označuje neznámy čas.
- [Služba](../api/inventory_hub/services/preparation.py) overí zmeny v zadanom poradí a uloží celú dávku ako jednu verziu. Neplatný prechod alebo nesplnená závislosť odmietne celú dávku (422). Zastaraná verzia vráti 409. Opakovanie rovnakej požiadavky tým istým autorom vráti aktuálny plán bez druhého zápisu. Iný obsah alebo autor pod rovnakým UUID vráti 409.

## Nasadenie a návrat

[Štandardný postup](../api/POSTGRES_SETUP.md) pred obnovením API spustí po module 078 modul `preparation_migrate`. [Migrácia 080](../infra/db-init/080_preparation.sql) vytvorí prázdny denník `preparation_revisions` bez zmien skladu. Ďalšie nastavenia netreba. Po nasadení overte prihlásené načítanie `/priprava` a 33 úloh, bez skúšobných zápisov do ostrého plánu.

Pre H3 je potrebná aj [migrácia 083](../infra/db-init/083_stocktake_batches.sql). Po prvom priradení nálezu ku karte vrátane skúšky nasadzujte iba [kompatibilné opravy H3](stocktakes.md#nasadenie-h3). Starší kód bez podpory `resolved_key` by započítal tie isté kusy dvakrát.

Pri každej zmene verzie API a frontendu zachovajte tabuľku a celý denník. Nedostupnosť Prípravy nezastaví rozbehnuté merania. Po obnovení funkcie ich skontrolujte a prípadne opravte čas.

Dňa 17. 12. 2026 prešlo lokálne všetkých 7 [testov prípravy](../api/tests/test_preparation.py) vrátane troch s izolovaným PostgreSQL 16 a 8 [testov poradia a správania migrácií](../api/tests/test_migration_runner.py). Pokrývajú aj opakovanie migrácie 080, súbeh zápisov, identitu, kontrolu závislostí a časovač. Výsledok nasadenia sa overuje osobitne pre konkrétny commit.
