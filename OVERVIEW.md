# Inventory Hub — prehľad projektu

Inventory Hub spája produkty, dodávateľské doklady a fyzický sklad pre **BIKETREK** a **xTrek**. Technické kódy e-shopov zostávajú `biketrek` a `xtrek`.

Tento prehľad opisuje aktuálnu implementáciu v repozitári. Výsledok konkrétneho nasadenia patrí k jeho Actions behu; výsledok migrácie alebo externého zápisu k uloženému auditu danej operácie. Historické implementačné poznámky sú dostupné v Git histórii.

## Kde začať

- [AGENTS.md](AGENTS.md): pravidlá práce, platné oprávnenia, doménové hranice a overovanie.
- [Inštalácia, aktualizácia a obnova](api/POSTGRES_SETUP.md): prostredie, poradie migrácií a obnova oboch úložísk.
- [CI a nasadzovanie](docs/ci-deployment.md): úplnosť testov, zostavenie obrazov, deployment a diagnostika.
- [Priority a zostávajúca práca](docs/mvp-progress.md): otvorený produktový rozsah a prevádzkové overenie.

## Aktuálny stav funkcií a obrazoviek

„Implementované“ znamená existujúcu cestu v kóde. Dostupnosť konkrétnej integrácie závisí aj od jej konfigurácie a dát.

| Oblasť / cesta UI | Implementované | Kontrakt a hranice |
| --- | --- | --- |
| Dashboard `/` | Súhrny skladu, posledné pohyby a blok Vyžaduje pozornosť | [História skladu](docs/stock-history.md); neznámy alebo chybný údaj nie je nula. |
| Príprava `/priprava` | Spoločný plán 33 úloh, zadania pre Codeyho, závislosti, meranie času a história zmien | [Príprava inventúry](docs/preparation.md). Zápis do plánu nespúšťa asistenta, inventúru ani skladový pohyb. |
| Sklad `/stock`, karta `/products/card/:id` a pôvodné `/products/:sku` | Jedna responzívna karta zo skladu, faktúr, príjmu a histórie; dodávateľ, stock/FIFO, lokálne úpravy a publikovanie ceny do jedného či oboch e-shopov | [Karta](docs/stock-card.md), [editor](docs/product-editor.md); `/products` presmeruje na `/stock`. Uloženie v Hube je samostatné od odoslania do e-shopu. |
| Väzby a zlučovanie kariet | Náhľad, potvrdenie, konflikty a obnova podľa UUID. Sklad → Dva kódy pridá druhý variant BIKETREKu na tú istú kartu. | [E-shopy](docs/product-links.md), [dvojice variantov](docs/shared-stock-sale-batches.md), [dodávatelia](docs/supplier-card-links.md), [konsolidácia](docs/product-consolidation.md). Ďalšie podporované zlúčenie nevyžaduje nový PR. |
| Inventúra `/stocktakes` | Celý sklad alebo kontrola vybraných kariet či kategórie. Sekcie, presuny spočítaných kusov, varianty a rodičia, nálezy bez kódu aj s nejednoznačným EAN, denník a filter evidencie. Dávky do 10 nálezov, kontrola výsledkov a priradenie ku kartám bez druhého započítania. Skúška 12 nálezov iba do reportu. Pokračovanie v počítaní, uloženie reportu alebo prijatie dvoma účtami so zálohou a obnovou FIFO | [Inventúra](docs/stocktakes.md). [Kontrola výdaja](docs/stocktake-h4.md) · [Začiatok evidencie nových kariet](docs/stocktake-h6-new.md) je predvolene vypnutý. |
| Príjem `/receiving` | Mobilné EAN skenovanie do jednej dávky cez viaceré faktúry a dodávateľov, zmena priradenia a spoločný súhrn; jedno potvrdenie zaúčtuje iba nové množstvá a uzavrie úplné faktúry | [Zmiešaný príjem](docs/mixed-receiving.md), [identita príjmu](docs/receiving-identity.md), [potvrdený začiatok skladu](docs/stock-tracking.md). Príprava karty ani samotný sken nevytvára zásobu. |
| Detail príjemky `/receiving/:invoiceId` | Vo Faktúrach sú odkazy na súvisiace príjemky vrátane histórie. Detail poskytuje ručné množstvá, obnovenie pozastavenej príjemky a auditované opravy. | [Identita](docs/receiving-identity.md), [opravy príjemiek](docs/receiving-recovery.md). Starý zoznam `/receiving/invoices` presmeruje do Faktúr. |
| História a množstvá `/stock/movements`, `/stock/opening` | Nemenné pohyby, potvrdený počiatočný stav a opravy fyzického počtu | [História](docs/stock-history.md), [opravné pohyby](docs/stock-adjustments.md), [jednotky](docs/stock-units.md). Širšia inventúrna agenda zostáva plánovaná. |
| Nákupné ceny v detaile produktu | FIFO vrstvy, výdaje, fyzické vratky, karanténa a zdokumentované opravy ceny | [FIFO](docs/fifo.md); staré zásoby potrebujú výslovný prechod, chýbajúca cena zostáva neznáma. |
| Faktúry `/invoices` a EAN prehľad `/product-trace` | Štyri stavy podľa PDF a položiek, kontrolované doplnenie údajov z B2B, sťahovanie originálov zo ZOOKEE B2B, faktúry za služby, porovnanie duplicít, prílohy bez skladových pohybov, kontrola úhrad podľa B2B, ročná kontrola dodávateľov (`/invoices?progress=2026`), úhrady, účtovnícky ZIP a dohľadanie vzťahov produktu | [Archív](docs/invoice-archive.md), [Lasting PDF a ISDOC](docs/lasting.md), [finančné údaje](docs/invoice-finance.md), [e-shopové faktúry](docs/shop-invoices.md). Import faktúry nevystavuje nový doklad ani nemení sklad. |
| Fakturácia xTrek `/invoices` v časti Predajné | Ručné vystavenie tuzemskej spotrebiteľskej alebo firemnej faktúry z objednávky Atomeru. Archív uchováva PDF, úplné i čiastočné dobropisy a náhradné faktúry. | [Návod a rozsah pred prechodom](docs/atomer-sales-billing.md). Vystavovanie je predvolene vypnuté. |
| Dodávatelia `/suppliers` a katalóg | Konfigurácia, feedy, vyhľadávanie, identita a importné náhľady | [Katalóg](docs/supplier-catalog.md), [dodávateľská identita](docs/supplier-identity.md), [Activent 365](docs/supplier-catalog.md#activent-365) s produktmi, dostupnosťou a náhľadom zhôd, [Gramino (DexShell)](docs/supplier-catalog.md#gramino-dexshell), [Zookee](docs/zookee.md), [Lasting](docs/lasting.md) s katalógom a samostatnou dostupnosťou, [Husky](docs/husky.md) s kombinovaným XML/B2B čítaním a nastaviteľným intervalom (predvolene 24 h, výhradne B2B sklad), [ARIGA](docs/ariga.md) s PDF faktúrami a B2B katalógovým zdrojom. ARIGA vytvorí po prihlásení na serveri vlastné XML. Neoznačené sumy uchová iba v zdrojových údajoch. Adaptér a podporované polia treba overiť pre konkrétny zdroj. |
| [Pripravenosť dodávateľov](docs/supplier-catalog.md#pripravenosť-dodávateľov) `/suppliers/readiness` | Produktový feed, dostupnosť, B2B, sťahovanie faktúr z portálov, ročný počet podľa zoznamu, karty a priame väzby po značkách. Samostatné zdroje xTrek Atomer, xTrek Upgates a BIKETREK. Porovnanie väzieb a EAN, počty materských modelov po zdrojoch a varianty kariet podľa katalógov aj e-shopov. Založenie dodávateľa kontroluje duplicity a preberá jednoznačný pracovný názov. Zoznamy položiek bez väzby a kontrola existujúcich kariet podľa EAN a variantov pre aktívne feedy a B2B katalógy. Pri porovnaní sa zohľadnia aj parametre konkrétneho variantu e-shopu a voľby z B2B Total Outdoor. Rozpis položiek bez dodávateľa podľa značiek s exportom CSV, pravidlá hlavného dodávateľa a dátum zhody s kontrolným zoznamom dokladov | Správca môže zapnúť [spoločné párovanie](docs/supplier-catalog.md#spoločné-párovanie-kariet) alebo spracovať náhľad raz. Pracuje iba s lokálnymi podkladmi a nezakladá zásoby. Pre ponuky iba z dostupnosti overí identitu aj čerstvé potvrdenie aspoň jedného kusu u dodávateľa. Existujúce karty, e-shopy a faktúry majú vlastné pravidlá. Pri zhode GTIN, modelu a variantu doplní aj chýbajúcu väzbu ku kódu uloženému na tej istej karte. Pri Vavryse (Primus) a Tilaku možno skontrolovať varianty z oboch e-shopov, založiť karty a zistiť dôvod vynechania SKU. Pri presnej zhode sa oba kódy použijú na jednej karte. Pri neúplných parametroch Tilaku sa variant bez čiarového kódu overí samostatne cez presné ID a kódy výpisu BIKETREKu. |
| [Neprepojené karty](docs/user-accounts.md#neprepojené-karty) `/neprepojene` | Samostatný odkaz po prihlásení, bez položky v menu | Posledná uložená snímka. Výmena súboru nezasahuje do kariet ani do párovania. |
| Dodávateľské predobjednávky `/supplier-preorders` | Schválené položky a termíny, neaktívne skladové karty a čiastkové dodávky z potvrdených príjmov. | [Predobjednávky](docs/supplier-preorders.md). Zobrazenie očakávaných dodávok na karte produktu a v Prehľade produktu. |
| Mapovanie feedu a `/product-import` | Verzie mapovania, zdrojová analýza, editovateľná príprava a ciele oboch e-shopov. Aj otvorený koncept vie použiť overené výrobné číslo z pôvodného feedu alebo z dokladu ku konkrétnej ponuke a baleniu. | [Mapovanie](docs/product-feed-mapping.md), [importy](docs/product-imports.md), [dodávateľské metadáta](docs/upgates-supplier-metadata.md). |
| Výrobcovia a prefixy SKU `/settings/sku-brands` | Položka Značky v hlavnej navigácii. Správa značiek, prefixov a aliasov s priamymi B2B a chránenými odkazmi na feedy podľa dodávateľa. Používaných výrobcov možno archivovať a obnoviť. Aktívneho výrobcu možno vybrať pri nastavení SKU v príprave. | [Pravidlá SKU](docs/sku-policy.md). |
| E-shopy `/shops` | Zoznam, konfigurácia, Upgates import/export a mapovanie | Aktívna stránka je implementovaná; [existujúce väzby](docs/product-links.md) zachovávajú overené natívne identity. |
| Objednávky `/orders`, `/orders/stock`, `/orders/inbox` | Čítací audit, zber s filtrami v miestnom čase pre BIKETREK, potvrdené lokálne rezervácie/výdaje a auditované uzavretie alebo opätovné otvorenie zmazaného oznámenia bez objednávky | [Postup obsluhy](docs/order-workflows.md), [automatika a úzke doriešenie oznámení](docs/order-automation.md), [príprava spustenia a webhookov](docs/order-launch-setup.md), [pravidlá centrálneho skladu](docs/central-stock.md). Automatické spracovanie vyžaduje vlastnú aktiváciu a časovú hranicu; doriešenie oznámenia nemení sklad. |
| Dostupnosti `/settings/availability` | Intervaly, politika chýbajúcich položiek po dodávateľoch, stav feedov a pravidelný prenos. Príprava produktu overuje dostupnosť podľa dodávateľa a kódu variantu už pred vytvorením skladovej karty. Skladová karta ukazuje zmeny dostupnosti a poslednú potvrdenú synchronizáciu podľa e-shopu. | [Ovládanie](docs/availability-sync.md), [dodávateľské údaje a stránkovaná diagnostika publikovania](docs/supplier-availability.md), [rozdielový prenos](docs/stock-sync.md). |
| Prevádzkový log `/settings/logs` | Filtrované API požiadavky, behy dodávateľov a Husky diagnostika; rotácia 20 MB | [Rozsah, ochrana údajov a limity](docs/operation-logs.md). Ostatné odchádzajúce konektory sa pripájajú postupne; nejde o obchodný audit. |
| Údržbová publikácia `/stock/publication` | Výslovná blokácia skladu, porovnanie, jedno odoslanie a riešenie neistého výsledku | [Údržbový postup](docs/stock-publication.md); odlišný od pravidelného rozdielového prenosu. |
| Ceny `/settings/purchase-costs` | Voliteľný prenos ďalšej FIFO ceny produktu a nákladov vydaných objednávok | [Nákupné ceny](docs/fifo-purchase-costs.md); účtovné tržby a úplná hrubá marža ešte nie sú hotové. |
| AI `/ai-content`, `/settings/ai-content` | Pravidlá, profily, príprava, kontrola a vybrané obsahové aktualizácie | [AI obsah](docs/ai-content.md); uložený koncept, schválenie a skutočné odoslanie sú odlišné stavy. |
| Účty `/login`, `/settings/users` | Meno/heslo, trvalá relácia, správca účtov a kompatibilný operátorský token | [Účty](docs/user-accounts.md), [tajné konfigurácie](docs/configuration-secrets.md). Všeobecné prevádzkové RBAC zostáva plánované. |
| Atomer `/migration/atomer`, `/migration/atomer-progress` | Príprava obsahu/katalógu, pôvodné a aktuálne identity, review, pozastavenie a riadené odovzdanie; chránený download pôvodných vstupov podľa uloženého behu | [Obsah](docs/atomer-content-import.md), [prehľad migrácie](docs/atomer-migration-progress.md), [riadenie kampane](docs/atomer-catalog-control.md), [riadenie úlohy](docs/atomer-catalog-job-control.md), [handoff](docs/atomer-catalog-handoff.md). Dokončená konsolidácia kariet sama nedokazuje dokončené publikovanie obsahu. |
| Atomer dostupnosti `/xtrek/availability` | Rozdielové CSV z buyers/admin zdroja, upraviteľný náhľad produktov a variantov, rozsah dokončeného príjmu a voliteľný denný export | [Atomer dostupnosti](docs/atomer-availability.md). Náhľad príjmu hneď zobrazí prijatý tovar a použije posledný uložený katalóg xTreku. Ďalšie stiahnutie možno vyžiadať ručne. Pri ručnom CSV otvorí postup s priamym odkazom na Tovar a kategórie. Pre Northfinder môže Hub preniesť vybrané zmeny do Atomeru a spätne ich overiť. Množstvá majú osobitný ručný súbor z príjmu. Správca môže stiahnuť XML objednávok xTrek podľa dátumu poslednej zmeny, denne aj okolo importu CSV. Pri neprevzatej hodnote náhľad ukazuje pole, dátum CSV, skladovú kartu a postup kontroly importu. |
| Fakturačný sklad Atomer `/xtrek/stock` | Revízny profil podľa dodávateľa, náhľad natívneho skladu a potvrdené prevzatie s FIFO | [Prevzatie počtov](docs/atomer-availability.md#prevzatie-počtov-z-fakturačného-skladu-xtrek) používa množstvá zo skladových kariet xTrek a vie spárovať starý kód variantu cez overený EAN. Jednorazový náhľad pre všetky spárované značky vychádza z toho istého exportu a zachováva rozsah automatizácie. Chráni rezervácie, karanténu a pohyby novšie než export. |
| Automatický prenos s fakturačným skladom `/xtrek/stock` | Voliteľné príjemky do All4Net Extranetu a prevzatie výdajok do Hubu | [Priebežný prenos](docs/atomer-availability.md#priebežný-prenos-s-fakturačným-skladom) používa overené východiskové stavy a denník pokusov. Režim Iba Hub vypne ďalší prenos pre zvoleného dodávateľa. |

Zdroj navigácie: [App.tsx](frontend/src/App.tsx) a [exporty stránok](frontend/src/pages/index.ts). Názov súboru `PlaceholderPages.tsx` sám neurčuje stav exportovanej stránky.

Samostatný worker obnovuje [produktový feed Paul Lange](docs/supplier-catalog.md) každých 24 hodín. Stav vidno v katalógu a v prevádzkovom logu. Plán sa dá vypnúť v nastaveniach zdroja **Feedy → Produkty**.

Spoločné [upozornenia](docs/attention.md) sú na `/settings/attention` a v Prehľade: trvalý stav, ignorovanie incidentu, pravidlá podľa typu/zdroja a chránené API pre ďalšie služby. Prvým producentom sú výsledky dodávateľských načítaní; ostatné služby zatiaľ nie sú automaticky zapojené.

## Architektúra a aktívne moduly

React frontend komunikuje s FastAPI cez rovnaký HTTPS pôvod a prefix `/api`. Caddy obsluhuje frontend a reverse proxy. Backend používa Python 3.12, async SQLAlchemy a PostgreSQL 16. Workery bežia v API procese a svoje trvalé stavy ukladajú do PostgreSQL.

| Miesto | Úloha |
| --- | --- |
| [api/inventory_hub/main.py](api/inventory_hub/main.py) | Registrácia routerov, autentizačná hranica a životný cyklus workerov. |
| [api/inventory_hub/routers/](api/inventory_hub/routers/), [services/](api/inventory_hub/services/) | HTTP rozhranie a zdieľané obchodné pravidlá. |
| [api/inventory_hub/adapters/](api/inventory_hub/adapters/) | Dodávateľské parsery a B2B konektory. |
| [api/inventory_hub/db_models.py](api/inventory_hub/db_models.py) a ďalšie modely | Relačné entity; samotný model nie je hotový používateľský postup. |
| [frontend/src/App.tsx](frontend/src/App.tsx), [pages/](frontend/src/pages/) | Navigácia a aktívne obrazovky. |
| [frontend/src/api/](frontend/src/api/) | Typované klientské rozhrania; prihlasovanie a spoločný transport chránia súkromné požiadavky. |
| [infra/db-init/](infra/db-init/), [migrate.py](api/inventory_hub/migrate.py) | Nemenné očíslované SQL a explicitné poradie aktualizácií. |
| [.github/workflows/ci.yml](.github/workflows/ci.yml), [build.yml](.github/workflows/build.yml) | Kontroly PR a nasadenie `main`. |

`USE_POSTGRES=true` je aktuálny skladový režim. Legacy režim nie je rovnocenný náhradný sklad pri výpadku databázy. Referenčný Compose obsahuje aj Redis; to nie je dôkaz používania Redis fronty v aktívnej aplikácii.

### Dve úložiská

PostgreSQL obsahuje karty, identifikátory, dodávateľské a e-shopové väzby, doklady, pohyby, FIFO, objednávkové stavy, prípravy a audity operácií. Filesystem obsahuje konfigurácie dodávateľov/e-shopov, zdrojové faktúry, feedy, exporty a niektoré importné denníky. Prihlasovacie údaje sú v samostatnom chránenom mount-e mimo verejných dát.

Dodávateľské zmeny môžu potrebovať databázu aj súbory. Záloha a obnova musia zachovať všetky tieto časti z konzistentného bodu; postup je v [sprievodcovi obnovou](api/POSTGRES_SETUP.md#záloha-a-obnova).

## Identita, sklad a obnova operácií

- Každá predajná položka má jednu kanonickú skladovú kartu. Nové fyzické SKU používa dvojpísmenový prefix **výrobcu** a potvrdený článok výrobcu. Pre [Lasting](docs/lasting.md#feed-a-b2b) sa overuje `VARIANT_CODE` priamo v pôvodnom produktovom XML. Existujúce SKU, zdrojové kódy a overené natívne identity sa zachovávajú. Párovanie rozlišuje xTrek na Atomeri, xTrek na Upgates a BIKETREK. Pri zakladaní kontroluje aj možné duplicity s odlišnou predponou. Závislosti možno skontrolovať priamo v detaile karty aj bez návrhu nového kódu. [SKU](docs/sku-policy.md), [dátový model](docs/warehouse-model.md), [kontrola závislostí a náhľad prevodu SKU](docs/sku-migration.md).
- Aktívne dodávateľské vlastníctvo určuje `product_supply_sources`. Názov, prefix, podobnosť kódov ani samotný EAN nesmú vytvoriť nepreukázanú väzbu.
- Výslovne overené predajné násobky môžu zdieľať jednu kusovú kartu. Predajné množstvá a fyzické kusy ostávajú oddelené; prepočet sa neodvodzuje z názvu či starého zostatku. [Zdieľané predaje](docs/shared-stock-sales.md), [dávky](docs/shared-stock-sale-batches.md).
- Fyzické zásoby vyžadujú potvrdený začiatok evidencie. Dodávateľský feed, založenie karty, importný zostatok ani faktúra samy nepotvrdzujú prijatý tovar. Desať nových skenovacích UUID znamená desať operácií; opakovanie jedného UUID vracia jeho výsledok.
- Pohyby, FIFO alokácie, pôvodné ceny a audit sa nemenia upratovaním. Opravy množstva sú nové kompenzačné pohyby; neznáma cena je `NULL`, nie nula. Služby nevytvárajú fyzický sklad. [FIFO](docs/fifo.md), [jednotky](docs/stock-units.md).
- Neistý externý zápis sa automaticky neopakuje. Zachovať pôvodnú požiadavku, UUID, dôkazy a blokácie; konkrétnu obnovu určuje dokument daného workflow. Samotná zhoda aktuálneho vzdialeného množstva nevyrieši neistý skladový PUT.

### Zlučovanie a jednorazová migrácia

Bežné **Zlúčiť karty** v produktovej tabuľke aj operátorské API `product-consolidations/one-off/preview`, `one-off/apply` a `one-off/{request_id}` sú súčasťou implementácie. Jednorazová cesta prijíma presný overený zoznam skupín, opätovne kontroluje náhľad pod zámkami a ukladá celú dávku v jednej databázovej transakcii. Nevolá vzdialené API ani nesčítava fyzické množstvá.

Kanonické aliasy, pôvodná história, potvrdenia a výsledky zostávajú zachované. Konsolidácia neruší pozastavenie Atomer kampaní ani ich pôvodné či čiastočné potvrdenia. Podrobný [operátorský kontrakt](docs/product-consolidation.md#one-off-atomic-identity-migration), [pravidlá rozsahu](docs/product-consolidation-rules-scope.md), [dôkazy](docs/product-consolidation-evidence.md), [diagnostika](docs/product-consolidation-diagnostics.md) a [AI pôvod](docs/product-consolidation-ai-lineage.md) zostávajú zdrojom pravidiel a obnovy.

Automatické Atomer katalógové workery vyžadujú `ATOMER_CATALOG_WORKER_ENABLED=true`; predvolená hodnota je `false`. Samostatný worker [dostupnostných CSV](docs/atomer-availability.md) používa vlastné nastavenie denného exportu a vykonáva iba čítanie zdroja a lokálne uloženie výsledku. Existujúci [export migrácie](docs/migration-export.md) podporuje `local_only=true` bez volania Upgates. Manuálny `scripts/atomer_direct_batch.py` je samostatný obsahový nástroj s vlastným denníkom a [postupom obnovy](docs/atomer-content-import.md), nie všeobecné zlučovanie kariet.

### Spoločné príjmové ovládanie a číselníky

Pri dodávateľskom PDF alebo skene možno doplniť sumu s DPH a menu z originálu. Hub ich porovná s evidovanými údajmi a pri priradení zachová úhradu.

Faktúry, Príjem aj Dodávatelia používajú spoločný modal a backend `invoice_upload`. Modal spracuje viac súborov postupne s vlastným výsledkom pre každý doklad. Pri podporovanom PDF overí dodávateľa existujúci parser. Operátor môže dodávateľa doplniť ručne. História je samostatná navigácia s návratom do Príjmu. Dávka príjmu podporuje výber aktívneho skladu, výslovnú výnimku bez faktúry a vratné odstránenie prázdneho konceptu; neskoršia faktúra neopakuje ručný príjem automaticky.

[Sloger, Husky SK a Cyklo Žitný](docs/invoice-archive.md#sloger-husky-sk-and-cyklo-žitný) podporujú rozpoznanie textových PDF aj doplnenie položiek z uloženého originálu. Gramino podporuje faktúry ABRA Flexi v EUR vrátane kontroly zľavy a bezplatnej dopravy. SK Profi Bike pri doplnení z PDF rozlišuje samostatný bonus za rýchlu platbu a kontroluje recyklačné poplatky už zahrnuté v cenách tovaru. Spracovanie zachová evidenciu platieb a ostáva oddelené od potvrdenia fyzického príjmu.

[Ticket To The Moon](docs/invoice-archive.md#ticket-to-the-moon) podporuje automatické rozpoznanie PDF, opakované čítanie originálov a [ročný katalóg Masterdata](docs/supplier-catalog.md#ticket-to-the-moon) bez odhadu dostupnosti.

[Faktúry Vertone a Warmpeace](docs/invoice-archive.md#vertone-and-warmpeace-originals) sa načítajú pri nahratí aj z uloženého PDF. Vertone overí kódy a EAN z vloženého ISDOC oproti PDF. Starším spracovaným originálom možno doplniť identifikátory bez zmeny súm a úhrad. Bez ISDOC alebo pri rozpore kódu či EAN s kartou alebo katalógom čaká doklad na kontrolu pred príjmom. Warmpeace pripraví na príjem tovar podľa EAN a ceny po zľave. Príjem treba potvrdiť osobitne. Pri chýbajúcich variantoch Warmpeace možno v detaile faktúry [overiť a prevziať existujúce SKU xTreku](docs/invoice-archive.md#existing-warmpeace-variants-in-xtrek) z úplného exportu Atomeru.

[Adventure Menu](docs/invoice-archive.md#loading-supplier-documents) rozpozná pri nahratí aj opätovnom spracovaní PDF ABRA Flexi. Počet kusov a ceny v EUR číta z tlače. Katalógový kód z vloženého ISDOC ukladá samostatne, pretože EAN predajného kusu sa môže líšiť. Dopravu, platbu a bezplatné stojany vynechá z príjmu.

[Summit Trade](docs/invoice-archive.md#loading-supplier-documents) podporuje nahratie aj doplnenie textového PDF v EUR pri dodaní oslobodenom od DPH. Parser oddeľuje dopravu a dobierku od tovaru a zachováva písmená v kódoch farebných variantov.

[Spokey](docs/invoice-archive.md#loading-supplier-documents) podporuje rozpoznanie a doplnenie viacstranových PDF I6 v EUR. Recyklačné poplatky ani zaokrúhlenie dobierky nemenia nákupnú cenu a príjem tovaru.

[Total Outdoor](docs/invoice-archive.md#total-outdoor) podporuje kontrolu zoznamu faktúr z B2B XLSX aj spracovanie viacstranových PDF Helios. Pri priradení originálu k zhodnému záznamu sa zachová stav úhrady. Na príjem sa pripravia iba riadky tovaru. V ročnej kontrole možno doplniť overené EAN z detailu B2B a priradiť vybrané karty priamo k položkám faktúr.

[Vertone](docs/supplier-catalog.md#vertone) má oddelený produktový a skladový XML zdroj. Pripravenosť porovná názov aktívnej konfigurácie s registrom značiek aj pred prvým importom dodávateľa, napríklad Total Outdoor.

Activent 365 spracuje české aj anglické originály v EUR s nulovou DPH. Doprava, zľava za platbu a bonusový dobropis ostávajú oddelené od príjmu tovaru.

Northfinder textové PDF sa spracuje pri bežnom nahratí alebo výslovne z uloženého originálu vo Faktúrach. Príjem použije jednotkovú cenu po zľave z tovarového riadka v EUR bez DPH. Archív uchováva aj účastníkov, platobné údaje, rekapituláciu DPH a pôvodné ceny a zľavy riadkov. Dodávateľský dobropis uchováva ako samostatný doklad s odkazmi na pôvodné faktúry. Jeho import nemení fyzickú zásobu ani nezapisuje úhradu. [Archív a zdroje](docs/invoice-archive.md), [návrh e-mailového zberu](docs/invoice-email-intake.md).

V Pripravenosti dodávateľov môže správca [overiť zoznam SKU](docs/supplier-card-links.md#preverenie-zoznamu-sku) proti uloženým aktuálnym ponukám. Výslovný výber umožňuje doplniť väzby a chýbajúce značky na existujúcich kartách cez `POST /api/supplier-card-links/stock-review`. Samostatný režim dopĺňa prázdne značky z úplného exportu Atomera pri jednoznačnej zhode SKU aj EAN bez vytvorenia dodávateľskej väzby. Bez zmeny e-shopov alebo skladu.

Pre existujúce karty Northfinder možno z katalógu a overených dodávateľských dokladov doplniť chýbajúce [dodávateľské kódy pre príjem](docs/supplier-card-links.md#kódy-northfinderu-pre-príjem).

API `/settings/catalogs` spravuje DB číselník dostupností a existujúce sklady; UI je v `/settings/availability` a `/settings/stock`. Skladová karta uchováva všeobecnú ručnú dostupnosť/viditeľnosť s pôvodom, auditom a filtrom. Dostupnosť sa používa v existujúcom delta prenose; viditeľnosť rešpektuje explicitný publikačný postup. Číselník nemení existujúce automatické dodávateľské pravidlá ani potvrdené množstvá. [Nastavenia](docs/availability-sync.md), [karta](docs/product-editor.md).

Atomer náhľad rozlišuje zahrnutie do CSV od viditeľnosti, podporuje celý filtrovaný výber a jednorazové alebo trvalé ručné hodnoty. Trvalé hodnoty sa ukladajú na karty pri vytvorení CSV iba pre zahrnuté položky. Detail dodávateľskej faktúry dohľadáva súčasnú skladovú kartu každého tovarového riadka a umožňuje hromadnú prípravu chýbajúcich kariet. Dokončený príjem môže vytvoriť aj samostatné CSV s výsledným počtom voľných kusov po zosúladení objednávok a pozastavení predaja vybraných variantov. [Postup pre Atomer](docs/atomer-availability.md).

## Databázové migrácie

Migrácia 076 dopĺňa rozpracované nálezy bez karty, rozhodnutie po počítaní, dve osobné schválenia, zálohy a obnovu inventúry. Záloha a skladový zápis sú jedna transakcia.


Repozitár obsahuje 85 SQL súborov (`001` až `085`). Upgrade runner vykoná 67 modulov. Atomer vykonáva spolu `038` až `045`, inventúra `073` až `076` a faktúry `060`, `077` a `079`. Migrácia `078` pridáva súkromné pracovné mená a verzie zoznamov pre ročnú kontrolu faktúr. Po nej nasleduje `080` s denníkom zmien plánu `preparation_revisions`. Modul `stocktake_evidence_migrate` pridáva sekcie, oddelené nálezy a ich dávky s výsledkami (`081` až `083`). Migrácia 084 dopĺňa súvisiace prílohy faktúr. Migrácia 085 pridáva register [dodávateľských balení](docs/stock-units.md#dodávateľské-balenia) v PostgreSQL. Na karte dodávateľa je pod záložkou Balenia dostupná správa cez `/suppliers/{supplier_code}/purchase-packs`. Skenovanie GTIN krabice používa prepočet na jednom faktúrovom príjme. API obraz obsahuje 81 upgrade SQL súborov.

Migrácia 067 pridáva nastavenia a audit prevzatých stavov z fakturačného skladu xTrek. Pri nasadení nevytvára pohyby ani nezapína profily.

Migrácia 066 uchováva nastavenia a krátkodobé originály XML objednávok xTreku.

Migrácia 064 pridáva samostatný prístup xTreku k dennému CSV Northfinder s dostupnosťou a viditeľnosťou. Migrácia 065 ukladá časové údaje potrebné na vysvetlenie odmietnutých odpovedí pri zbere objednávok.

Opt-in Northfinder/BIKETREK v nastaveniach dostupnosti overí aj prázdne množstvo na konkrétnom variante a jeho rodičovi. Pri zdedenej objednateľnosti obnoví pôvodné dedenie po skončení vlastnej blokácie variantu. Operátor môže skontrolovať odmietnuté SKU a zaradiť vybrané varianty na nové overenie. [Nastavenia dostupnosti](docs/availability-sync.md).

Migrácia 063 umožňuje obmedziť pravidelný prenos zásob na aktívne väzby jedného dodávateľa. Pravidelný prenos vyžaduje zosúladené objednávky a kontrolné body.

Migrácia 062 dopĺňa zdrojové údaje dodávateľského dokladu a cenu pred riadkovou zľavou.

Migrácia 054 pridáva rozpracované dávky zmiešaného príjmu a nemenné dôkazy účtovania, migrácia 055 lokálne nastavenia, náhľady a výsledné CSV dostupností Atomeru. Migrácia 056 pridáva ručné príjmové skeny a vratnú archiváciu dávok, 057 spoločné dostupnosti a výsledky UUID požiadaviek. Nevytvárajú fyzické zásoby ani nezapínajú skladovú autoritu; zmena ručného dostupnostného textu používa existujúci trigger zapnutého delta plánovača.

Inštalácia 034 používa nový obal `supplier_availability_delivery_once_migrate`: existujúca tabuľka dodávateľských potvrdení je transakčným dôkazom jej dokončenia. Pôvodný SQL sa nemení; jeho jednorazové nastavenie denného intervalu sa pri ďalšom deploymente neopakuje, aby sa zachovala neskoršia voľba frekvencie Husky.

Pri databázovom deadlocku (`40P01`) runner obmedzene opakuje celý neúspešný modul až po ukončení jeho transakcie. Poradie, transakcie a kontroly migrácií zostávajú zachované; iné chyby alebo vyčerpané pokusy zastavia nasadenie pred reštartom aplikácie. Podrobnosti sú v [CI a nasadzovaní](docs/ci-deployment.md).

Inicializácia prázdnej DB, aktualizácia existujúcej DB a obnova zálohy majú odlišný postup. Presný stav overenia, zdroje poradia a limity sú v [jednotnom návode](api/POSTGRES_SETUP.md). Už nasadené SQL sa neupravujú a nový súbor sám neznamená zapojenie do deploymentu.

## Produkčné nasadzovanie a diagnostika

`main` je produkčná vetva. Autoritatívny postup je [build.yml](.github/workflows/build.yml): paralelné obrazy, serializovaný deployment, migrácie pred obnovením API a autentizované bezpečnostné overenie verejného HTTPS. Zmeny iba Markdown/docs release nespúšťajú; PR kontroly sa zachovávajú.

Server používa vlastné Compose súbory a generovaný overlay s tajnými konfiguráciami a sieťou SPS. [Produkčný Compose](infra/docker-compose.prod.yml) je referencia, nie dôkaz aktuálneho serverového stavu. Pri diagnostike najprv overiť Actions a chybovú fázu; podrobnosti sú v [CI a nasadzovaní](docs/ci-deployment.md). Oprávnenia pre merge, serverový prístup a živé operácie zostávajú v [AGENTS.md](AGENTS.md).

Návrat kódu nevracia databázové migrácie ani už vykonané externé zápisy. Po použití nových dátových kontraktov treba kompatibilnú opravu vpred. Uchovať blokácie, denníky a výsledky; [postup obnovy](api/POSTGRES_SETUP.md#záloha-a-obnova) nenahrádza overenie konkrétnej operácie.

## Zostávajúca práca

Úplné tržby/marža, širšia inventúrna agenda, nepodporované historické vratky a všeobecné RBAC zostávajú samostatné témy. Existujúce jednotky, účty, FIFO a korekcie tým nie sú označené za nedokončené. [Aktuálne priority](docs/mvp-progress.md) odlišujú produktový rozsah od [prevádzkového pilotu zásob](docs/upgates-sync-readiness.md).

## Rozpracované spustenie a opraviteľnosť

[Priebežné odovzdanie](docs/warehouse-launch-continuation.md) zaznamenáva potvrdené rozhodnutia, stav implementácie, reset testovacích dokladov, prevzatie počiatočných zásob a presný postup pokračovania. Samotná prítomnosť týchto zmien vo vetve neznamená vykonaný reset ani zapnutú skladovú autoritu. Migrácie 051 a 052 pridávajú audit spracovania/archivácie faktúr a opráv príjemiek bez automatickej zmeny skladových množstiev.

A warehouse can adopt a one-time xTrek availability opening through the availability workspace. It stores observed catalogue values in Hub and keeps the fiscal warehouse ledger independent. See [Atomer availability](docs/atomer-availability.md).

The xTrek workspace lives at `/xtrek` (availability, warehouse stock, orders and sales billing). The old `/sync/atomer` URL preserves receipt and run links. Credentials and schedules live at `/settings/connections/atomer`.

Outbound Atomer worker owns the durable `xtrek_deliveries` queue. Administrator-approved Northfinder catalogue updates and internal references to issued documents use native Atomer forms and fresh read-back. The catalogue schedule is opt-in.

V xTrek → Fakturácia sa k objednávke dohľadá aktuálny doklad. Po úplnom dobropisovaní môže správca vystaviť náhradu s vlastným číslom, dôvodom a odkazom na pôvodnú faktúru. Migrácia 072 zachováva všetky vydané originály.

Supplier invoice completeness also registers reviewed headers without original files or stock. Number-and-date records can retain an unknown currency, gross amount and due date. Manual headers and statements use the same archive identity and can be completed through the normal upload. Credit offsets and their reversals use both documents' existing settlement ledgers. Migration 077 links the paired entries. See [invoice archive](docs/invoice-archive.md) and [invoice finance](docs/invoice-finance.md).

Faktúry podporujú úhradu a vybavenie príjmu priamo zo zoznamu. Kompaktný detail zobrazuje sumy a dátumy nad položkami. [Plán úhrad](docs/invoice-finance.md) odlišuje odhad od evidovaného zostatku. Inventúra ponúka samostatný report bez možnosti zápisu aj počítanie s následným schvaľovaním rozdielov. [Faktúry](docs/invoice-archive.md) · [Inventúra](docs/stocktakes.md).
