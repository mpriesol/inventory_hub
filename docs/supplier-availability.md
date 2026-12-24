# Dodávateľské dostupnosti

### Ovládanie Northfinder pre BIKETREK

V **Nastavenia → Dostupnosť → Northfinder** zvoľte **Skontrolovať rozsah synchronizácie**. Náhľad ukazuje stav profilu BIKETREK/NORTHFINDER, počet miestnych kariet, samostatných produktov a variantov aj prípadné prekážky. Operátor ho môže načítať. Administrátor môže potvrdiť zapnutie alebo vypnutie. Pri stratenej odpovedi obnovte náhľad a skontrolujte uložený stav. [Otvoriť nastavenie](https://hub.biketrek.sk/settings/availability?supplier=northfinder)


### Vertone

Najprv načítajte [produkty](supplier-catalog.md#vertone), potom zvoľte samostatný zdroj skladu. Na overenie dostupnosti musí sedieť presný objednávací kód aj platný GTIN s aktívnou katalógovou položkou. Pre dodanie **do 5 dní** sú potrebné aspoň dva kusy v poli onStock. Jeden kus, nula alebo neznámy počet znamenajú **overíme**. Vzdialená zásoba onStockSuppliers sa nepripočíta. Riadok s neplatným množstvom alebo rozdielnou identitou neobnoví staršie pozorovanie. Načítanie nezapína publikovanie a neovplyvní vlastnú zásobu.

### Activent 365

[Spoločný zdroj produktov](supplier-catalog.md#activent-365) používa pre aktuálny počet u dodávateľa iba celé nezáporné `availability`. Nula znamená nulový počet u dodávateľa. Prázdna alebo chybná hodnota nezakladá nulu. `availability7d` sa k tomuto stavu nepripočítava. Odmietnuté a chýbajúce identifikátory ostávajú v diagnostike. Indexovanie katalógu nezapína pravidelné sťahovanie dostupností ani publikovanie na e-shop.

## Párovanie pred inventúrou

[Automatické párovanie kariet](supplier-catalog.md#spoločné-párovanie-kariet) zohľadňuje aj ponuky iba v samostatnom dostupnostnom feede. Samotné množstvo nestačí. Na vytvorenie karty z dostupnosti treba platnú identitu a čerstvé potvrdenie aspoň 1 ks u dodávateľa. Pripojenie existujúcej karty, overená položka obchodu alebo doklad so zhodným kódom a GTIN majú vlastné podmienky aj bez kladného množstva. Intervaly párovania sú nezávislé od sťahovania a od publikovania dostupnosti.

## Pre obsluhu

V obrazovke **Dostupnosti a synchronizácia** má každý dodávateľ samostatný zdroj, interval sťahovania, platnosť údajov a vypínač automatického načítavania. Nové nastavenia sú vypnuté. Najprv vyberte nakonfigurovaný feed a uložte nastavenia; potom môžete spustiť načítanie ručne aj bez zapnutia automatiky. Spustenie zaradí úlohu do frontu. Obrazovka zobrazuje prebiehajúci beh, posledný úspech, chybu a ďalší termín.

Interval je od 5 minút po 7 dní. Platnosť údajov musí pokryť aspoň jeden interval; najviac môže byť 30 dní. Predvolený interval je 24 hodín a údaje platia 48 hodín. Čas posledného úspechu je začiatok prijatého načítania, nie okamih neskoršieho uloženia. Pri staršom feede tak údaje nedostanú umelo dlhšiu platnosť.

**Minimálne pokrytie** kontroluje pokles počtu riadkov. Nevie dokázať úplnosť prvého feedu ani zachytiť všetky výmeny položiek pri nezmenenom počte. Predvolene musí nový feed obsahovať aspoň 100 % počtu položiek z posledného úplného behu. Ak dodávateľ zúži ponuku, po overení môžete znížiť prah a spustiť nový pokus. Pri podlimitnom feede sa prijmú použiteľné riadky a absencia ostatných zostane nepotvrdená.

V nastavení **Ak položka chýba v načítanom feede** má každý dodávateľ vlastný text dostupnosti (predvolene **overíme**) a voľbu viditeľnosti (predvolene **ponechať v ponuke**). Pravidlo sa použije pri najbližšom povolenom prenose po úspešnom feede s dostatočným pokrytím. Chýbajúci presný kód okamžite nahradí staré skladové potvrdenie samostatným stavom bez množstva. Riadok s rozpoznateľným kódom a chybným množstvom sa považuje za prítomný. Ručný B2B refresh Sloger kontroluje iba vybrané položky a tento režim nepoužíva.

Voľba **Vyradiť z ponuky a ponechať detail** archivuje samostatný produkt na jeho pôvodnej URL. Pri variante blokuje jeho objednanie a ponechá rodiča aj ostatné varianty. Po návrate položky môže synchronizácia vrátiť stav, ktorý sama zmenila na rovnakom cieľovom prepojení. Vlastná voľná zásoba a iný platný dostupný zdroj majú prednosť. Upgates na archivovanom detaile zobrazuje vlastné oznámenie o vyradení. [Archív produktov Upgates](https://www.upgates.sk/a/archivni-produkt)

Po neúspešnom načítaní automatika odloží zmeny odvodené z dodávateľského feedu. Obsluha vidí chybu v **Vyžaduje pozornosť** a môže rozhodnúť o dostupnosti. Údaje o poslednom úspechu a ich pôvodná platnosť sa zachovajú.

Dostupnosť dodávateľa je oddelená od fyzického skladu. Hodnota `6+` znamená najmenej šesť kusov, údaj áno/nie vyjadruje dostupnosť bez presného počtu. Ani jeden nevytvára príjem alebo vlastnú zásobu. Na e-shop sa publikuje iba vlastné overené voľné množstvo; dodávateľ môže ovplyvniť dodaciu dostupnosť.

Text dodacej dostupnosti sa upravuje v konfigurácii konkrétneho dodávateľa v `adapter_settings.availability.orderable`. Ak chýba, použije sa **do 5 dní**. Vlastná voľná zásoba má prednosť a výsledok je **SKLADOM**. Keď je vlastné overené voľné množstvo nulové a čerstvý dodávateľ potvrdí dostupnosť, použije sa jeho nastavený text. Bez takého potvrdenia sa použije **overíme**; zákazník stále môže objednať. Zlyhanie sťahovania nie je dôkaz nulovej zásoby.

Pri [príprave nového produktu](product-imports.md) Hub vyhľadá posledný platný údaj pre konkrétny dodávateľský kód, aj keď skladová karta ešte nevznikla. Ak má dodávateľ zvolený skladový feed, jeho potvrdené množstvo má prednosť pred údajom v produktovom katalógu. Pri variantoch sa kontroluje každý kód osobitne.

Pri viacerých dodávateľoch sa použije prvý čerstvý dostupný zdroj podľa primárneho zdroja a priority. Vypnuté alebo neobjednateľné väzby sa nepoužijú. Samotné vypnutie automatického sťahovania neruší už získané údaje; tie dožijú svoju platnosť.

Čerstvý feed musí byť prepojený s konkrétnym skladovým produktom. Výslovné väzby vznikajú pri uložení katalógovej karty alebo potvrdení prepojenia; pre už overené dodávateľské identifikátory slúži lokálne tlačidlo **Prepojiť dostupnosti** pri dodávateľovi. Nesťahuje feed ani nevolá Upgates. Tabuľka rozlišuje chýbajúcu väzbu, konflikt identity, chýbajúce pozorovanie a starý údaj. Podrobnosti o jedinej autoritatívnej dodávateľskej väzbe sú v [dodávateľskej identite](supplier-identity.md).

V produktovej tabuľke sa **množstvo u dodávateľa** a **dodávateľská dostupnosť** opierajú o rovnaké pozorovanie. Potvrdená čerstvá nula sa zobrazuje ako nedostupnosť; chýbajúci alebo starý údaj ostáva nepotvrdený. Text „overíme“ je konzervatívny náhradný text pre publikáciu, nie informácia o prebiehajúcom načítaní. Skutočný beh a zaradenie do frontu majú samostatný stav. Vlastná zásoba sa do týchto dodávateľských stĺpcov nepripočítava.

Odkaz pri produkte otvorí nastavenia dodávateľa cez `/settings/availability?supplier=<code>`. Nastavenia vždy patria celému dodávateľskému zdroju, neukazujú jeden produkt ani zoznam prepojených kódov. Staré odkazy s `sku` naďalej fungujú, ale tento parameter sa ignoruje. Presná produktová diagnostika zostáva na karte produktu. Stránka iba prečíta miestne nastavenia; nič sama neaktivuje. **Načítať dostupnosti** zaradí celý vybraný feed do fronty. Pri čakaní a načítaní sa stav každých päť sekúnd obnovuje čítaním z Hubu; formulárové úpravy ani neistý zápis sa tým nezahodia. **Všetci dodávatelia** vráti úplnú obrazovku nastavení.

Diagnostika rozlišuje tieto príčiny:

| Stav | Význam a ďalší krok |
| --- | --- |
| `unconfigured` | Dostupnosti dodávateľa ešte nemajú uložené nastavenia; vybrať zdroj a uložiť. |
| `not_loaded` | Zdroj je nastavený, ale nebol úspešne načítaný; spustiť ručné načítanie a skontrolovať prípadnú chybu. |
| `missing_observation` | Zdroj už bol načítaný, no pre presný prepojený dodávateľský kód nie je uložené pozorovanie. Samotný stav nedokazuje neprítomnosť v najnovšom externom súbore. |
| `missing_feed_item` | Presný kód chýbal v načítanom feede, ktorý prešiel kontrolou pokrytia. Uplatní sa dodávateľom nastavená dostupnosť a viditeľnosť. |
| `feed_mismatch` | Uložený údaj pochádza z iného feedu než aktuálne zvoleného; skontrolovať zdroj a načítať ho. |
| `configuration_error` | Konfigurácia alebo zvolený zdroj nie je použiteľný; opraviť konfiguráciu dodávateľa. |
| `stale` | Pozorovanie existuje, ale vypršala jeho platnosť; načítať nové údaje. |
| `unavailable_source` | Produkt, dodávateľ alebo väzba je vypnutá/neobjednateľná; skontrolovať existujúce prepojenie. |

Kód v prepojení je raw dodávateľský kód. Napríklad Northfinder `103404-281-103` sa vyhľadáva spolu s identitou dodávateľa; prefix `NF-` ani odlišné Hub SKU nenahrádzajú tento kľúč. Katalógový snapshot množstva, jeho čas stiahnutia ani uloženie dodávateľskej väzby nevytvárajú čerstvé pozorovanie dostupnosti. Nová diagnostika nemení pravidlá publikácie, množstvo vo vlastnom sklade ani konfiguráciu automatiky.

Ručné spustenie počas prebiehajúceho načítania pripraví jeden ďalší beh. Opakované kliknutia nevytvárajú paralelné sťahovania. Zmena konfigurácie počas sťahovania zneplatní rozpracovaný výsledok a vyžiada nový beh.

## Sloger: iba ručné B2B čítanie

Sloger nemá skladový feed. Prihlásenie sa uloží raz v nastavení dodávateľa a na obrazovke dostupností sa používa pevný zdroj **Sloger B2B**. Obsluha nastaví platnosť údajov a spustí ručný refresh. Automatické spúšťanie nie je dostupné: API odmietne jeho zapnutie a worker ignoruje aj prípadnú starú zapnutú hodnotu. Samotné nasadenie alebo uplynutie intervalu nikdy nezačne nový Sloger crawl.

Rozsah tvorí zoznam aktívnych produktov už evidovaných v Hube s aktívnou objednateľnou väzbou na Sloger; zahŕňa aj aktuálne vypredané produkty. Zoznam sa zmrazí na začiatku ručného behu. Celý dodávateľský katalóg sa neprechádza. Pôvod založenia karty ani osamotený dodávateľský alias neurčujú rozsah čítania; rozhodujú výhradne aktuálne dodávateľské väzby.

Existujúci trvalý beh uchováva kurzor a počty spracovaných, úspešných a neúspešných SKU. Worker spracúva najviac desať SKU na dávku, v jednej prihlásenej relácii, s odstupom medzi požiadavkami. Spoločný zámok zabráni súbežnému B2B čítaniu s prípravou importu. Pokračovanie už vyžiadaného behu po dávkach nie je pravidelné spúšťanie nového crawlu.

Úspešné pozorovania dostanú vlastný čas a platnosť. Chybná položka zachová starší údaj len do pôvodnej expirácie a zobrazí sa vo výsledku. Chyba prihlásenia, ochranná výzva alebo nedostupný zdroj zastaví ďalšie čítanie; neúspešné položky sa automaticky neopakujú. Neznáme hodnoty ostávajú neznáme a nevytvárajú nulovú dostupnosť. Prerušený rozpracovaný chunk možno obnoviť ako čítanie; potvrdené dávky sa neopakujú.

Rovnaká služba uloží dodávateľské pozorovania aj pri príprave importu, aby sa po uložení produktu dali použiť v existujúcom prepočte dostupnosti. Tento čiastkový importný záznam nepredstiera úspech celého ručného refreshu. Sloger B2B nevolá AI, nemení vlastné zásoby, FIFO ani sám neposiela údaje do e-shopov. Dostupnosť dodávateľa **do 2-4 dní** platí iba pri potvrdenej čerstvej dostupnosti; bez nej ostáva **overíme**.

## ARIGA B2B

Po uložení prihlásenia v **Ariga → Feedy → Produkty → ARIGA B2B** je zdroj
`products` dostupný aj pre existujúci worker dostupností. Úplné čítanie prejde
kategórie, všetky strany a varianty; limit je 15 minút. Automatika zostáva
vypnutá, kým ju obsluha nenastaví. Pravidelné behy obnovujú iba dostupnosti,
nie katalógové ceny a popisy. `Skladem` je dostupné bez počtu, `Není skladem`
nedostupné bez počtu; neznámy text nevytvára nulu. Chybný alebo neúplný crawl
sa neprijme. Podrobnosti a limity sú v [ARIGA](ariga.md).

## Pre vývojárov

### Súbory načítania a miesto na disku

Načítanie dostupnosti používa samostatný dočasný adresár `feeds/xml/availability-*`.
Po úplnom spracovaní, chybe sťahovania alebo chybe parsera sa jeho súbory odstránia.
Lokálny zdroj sa iba kopíruje; pôvodný súbor sa nemení. Bežné katalógové importy
naďalej ukladajú trvalé snapshoty. Dostupnosti odovzdávajú workeru spracované fakty
a veľkosť zdroja, nie cestu na súbor. Prijaté pozorovania, pôvodné skladové hodnoty
a diagnostika riadkov sa naďalej uchovávajú v PostgreSQL. Úplné XML dostupnosti sa
po novom nearchivuje. Násilné ukončenie procesu môže ponechať dočasný adresár;
táto oprava spätne nemaže existujúce súbory ani databázovú históriu.

Staršie verzie ponechávali pri každom načítaní nové `catalog_stock_*.xml`. Hostiteľský
skript `scripts/prune_availability_xml.py` najprv iba vypíše presne vybrané súbory
a ich celkovú veľkosť. Vyžaduje čitateľné konfigurácie dodávateľov; chybné konfigurácie
čistenie zastavia. Zachová posledných aspoň 72 hodín, dve najnovšie kópie bez ohľadu
na vek a súbory označené ako lokálne zdroje v konfiguráciách všetkých dodávateľov.
Rozpozná aj kontajnerové cesty s rovnakou časťou `suppliers/...`. Nenasleduje symbolické
odkazy na súbory a odmietne symbolicky presmerovaný cieľový adresár.

```bash
python3 scripts/prune_availability_xml.py --supplier schindler
python3 scripts/prune_availability_xml.py --supplier schindler --apply
df -h /
```

`--apply` nezvratne odstráni iba vypísané staré XML kópie v priamom adresári daného
dodávateľa. Zanikne možnosť stiahnuť tieto úplné historické XML; prijaté databázové
fakty, faktúry, mapovania, katalógové snapshoty a skladové pohyby zostanú. Ak treba
uchovať úplné historické XML, pred čistením ich zálohujte mimo zaplneného disku.
Skript vyžaduje konkrétneho dodávateľa a rozpozná iba presný názov
`catalog_stock_YYYYMMDDTHHMMSS_<8 hex>.xml`; nerieši ostatné feedy ani núdzové
zvyšovanie veľkosti disku. Po čiastočnej chybe vypíše Python chybu a treba znovu
spustiť náhľad. Samotné nasadenie skript nespúšťa.

Implementované v kóde: migrácia `014_supplier_availability.sql`, ORM `supplier_availability_models.py`, služby `supplier_availability.py`, `supplier_availability_source.py`, `supplier_availability_worker.py` a chránený router. Stav nasadenia je vedený v `mvp-progress.md`; samotná prítomnosť tejto dokumentácie nedokazuje zapnutie automatizácie na produkcii.

API používa existujúci operator token a `Cache-Control: no-store`:

| Metóda a cesta | Účel |
| --- | --- |
| `GET /supplier-availability` | Zoznam konfigurácií, prevádzkového stavu a `latest_run` so súhrnom posledného behu; bez prihlasovacích údajov zdrojov |
| `GET /supplier-availability/{supplier}/runs/{run_id}/failures` | Stránkovaný zoznam preskočených riadkov konkrétneho dodávateľa; `offset`, `limit` 1–100 (predvolene 50), kód, pôvodná hodnota a dôvod |
| `GET /supplier-availability/{supplier}/observation?sku=<raw>` | Miestna diagnostika presnej katalógovej položky: stav, raw kód, zdroj, časy a odporúčaný ďalší krok; bez downloadu alebo zápisov obchodných údajov |
| `PUT /supplier-availability/{supplier}` | Uloženie s `expected_revision`; striktne validované `enabled`, `feed_key`, `interval_seconds`, `freshness_seconds`, `min_coverage_percent` |
| `POST /supplier-availability/{supplier}/run` | Trvalé zaradenie ručného behu s `expected_revision`; odpoveď 202 |
| `POST /supplier-availability/{supplier}/links/reconcile` | Lokálna dávka prepojenia existujúcich údajov; `after_product_id`, limit 1–500, konflikty a pokračovací kurzor |
| `GET /supplier-availability/northfinder/links/identifier-preview` | Správcovský náhľad dodávateľských kódov pre príjem z katalógu a dokladov Northfinder. |
| `POST /supplier-availability/{supplier}/links/confirmed-codes` | Najviac 50 potvrdených kódov. Vyžaduje presné Hub ID, SKU, uložený platný GTIN a dodávateľský kód. Voľba `identifiers_only=true` uloží identifikátory pre príjem. Každý konflikt má vlastný výsledok. |
| `GET /product-editor/products/{product_id}/availability-status` | Desať posledných zmien stavu dodávateľa alebo potvrdeného textu v e-shope a posledná potvrdená synchronizácia po jednotlivých e-shopoch. |

Revizia 0 znamená ešte neuložené nastavenia. Interval a plánovanie sú v PostgreSQL `supplier_availability_settings`; prihlasovacie údaje, parser a texty dostupnosti ostávajú v existujúcom súborovom dodávateľskom configu. Každý beh zachová hash celého configu a jeho revíziu. Pred prijatím sa znovu overia. Do auditu sa neukladá URL ani autentizácia.

Worker používa jeden PostgreSQL session advisory lock naprieč replikami. Krátka transakcia pripraví `SupplierFeedRun`, potom sa transakcia ukončí. Stiahnutie a parsovanie bežia mimo transakcie; druhá krátka transakcia atómovo prijme platné pozorovania a audit všetkých preskočených položiek. Ukončený či prerušený beh sa neopakuje pod rovnakým identifikátorom. Zostatkové `running` behy ďalší vlastník locku označí ako prerušené. Chyby obsahujú stabilné kódy, nikdy plnú výnimku s možnými tajnými URL.

Downloader je spoločný s katalógom, s limitom 100 MB a pri automatike aj kontrolou celkového času. Používajú sa existujúce listing parsery Paul Lange, Northfinder a SK Profi Bike; minimálny Paul Lange stock XML potrebuje iba `ITEM_ID` a `STOCK`/`STOCK_EXTERNAL`. Northfinder používa samostatné čítanie dostupnosti zo všetkých fyzických variantov (alebo samostatných produktov) v podporovanom XML. Nevyžaduje ceny ani názov a rešpektuje nakonfigurované tagy; dostupnosť sa neodvodzuje zo súčtu rodiča. Iný formát potrebuje explicitný parser. Nenačítava sa generický neoverený XML mapping.

SK Profi Bike používa `catalog_parser: "sk-profi-bike"`: plný produktový aj zjednodušený skladový XML číta `products/product/options/option/kod` a `sklad`. Anonymné položky bez kódu sa preskočia a uvedú v prehľade chýb; duplicitné identity odmietne spoločná validácia po riadkoch. Záporné alebo neplatné množstvo je v prehľade preskočených riadkov; neprepíše posledné platné pozorovanie. Neprítomnosť SKU nie je dôkazom nulovej zásoby. Pri overení 13. 10. 2026 skladový feed neobsahoval 141 položiek aktuálneho katalógu, preto možno pre úplné pokrytie zvoliť ako zdroj dostupnosti `products`. Ide iba o dodávateľské pozorovania; tento refresh neobnovuje katalógové ceny, nevytvára príjem a neposiela zásobu do e-shopu. Automatika sa zapína samostatne v existujúcom nastavení.

`supplier_availability_observations` uchováva identitu `(supplier_id, supplier_sku)`, presnosť množstva, pozorovanie, expirácie a odkaz na `SupplierFeedRun`. `SupplierFeedItemRaw` archivuje potrebné skladové fakty a identitu. Pri samostatnom skladovom XML SK Profi Bike zahŕňa `raw.identity` EAN konkrétnej možnosti, pri ZOOKEE aj názov a značku, ak sú uvedené jednoznačne. Opakované GTIN sa označia ako nejednoznačné. Tieto polia pribudnú pri ďalšom čítaní. Staré údaje sa spätne nedopĺňajú. Katalógové názvy, ceny, obrázky a jeho snapshot/run ID sa pri tomto procese neprepíšu. Na priradenie pozorovania ku karte sa používajú výhradne aktuálne `ProductSupplySource`; `Product.source_supplier_product_id` je iba pôvod založenia. Feed neobnovuje odstránenú väzbu z aliasu, prefixu ani pôvodu. Žiadna podobnosť názvu ani globálne EAN párovanie.

`await project(db, product_ids, at=None)` vracia dostupnosť pre každé požadované product ID. Polia `status`/`reason` rozlišujú príčinu, `availability_state` rozlišuje potvrdenú dostupnosť, nedostupnosť a neznámy stav. Kontext zahŕňa `supplier`, `supplier_name`, `supplier_sku`, `feed_key`, `observation_feed_key`, `last_success_at`, sanitizovaný `last_error`, `refresh_state` a `action`, keď sú známe. Medzi viacerými zdrojmi má prednosť čerstvá potvrdená dostupnosť, potom iné čerstvé pozorovanie, starý údaj a nakoniec diagnostika; v rovnakej skupine sa zachová primárny zdroj a priorita. Platnosť vyhodnocuje pri každom čítaní. Pravidelný prenos zásob musí preto opakovane prejsť mapované položky aj bez nového feedu: samotné uplynutie platnosti môže zmeniť dodaciu dostupnosť. Skrátenie TTL platí okamžite, predĺženie neoživuje pôvodne expirované pozorovania. Množstvo dodávateľa sa nikdy nepripočíta k vlastnému.

Overenie: lokálne testy kontrolujú presnosť množstiev, odmietnutie neplatných hodnôt, expiráciu, minimálny stock XML a ochranu API. Databázové testy majú guard na izolovaný localhost `*_catalog_test` a overujú opakovateľnosť migrácie, atómové prijatie, zachovanie posledného úspechu, zmenu konfigurácie počas behu, front a zakázané väzby. Plný výsledok CI a nasadenie sa zaznamenávajú samostatne.

Migrácia je aditívna, nevkladá aktivačné nastavenia a nemení skladový denník. Pri problémoch vypnite automatiku; údaje ostávajú k dispozícii na kontrolu. Nepoužívajte spätný zásah do fyzických zásob ako opravu dodávateľského feedu.

## Čiastočné prijatie a automatika

Platný dokument sa spracuje po položkách. Súhrn obsahuje `total`, `accepted`, `rejected`, `unknown`, počty dôvodov a upozornenia. Chybný kód či množstvo sa preskočí. Pri duplicitnom kóde sa preskočia všetky jeho výskyty. Rozpoznaný kód s chybným množstvom ponechá starý údaj do jeho pôvodnej expirácie. Pri spoľahlivom úplnom feede sa neprítomnosť známeho kódu uloží ako `supplier_feed_absence` bez množstva. Pri podlimitnom feede sa neprítomnosť nevyhodnotí. Platná nula sa prijíma ako samostatný stav.

Migrácia `058_supplier_availability_policy.sql` pridáva nastavenia a kompaktnú históriu prechodov stavov od nasadenia. Rovnaká dostupnosť v novom feede ani zmena samotného množstva nevytvára nový záznam. Skladová karta pridáva historické potvrdené zmeny textu v cieľovom e-shope. Posledná synchronizácia vyžaduje potvrdenie presného mapovania zápisom alebo overujúcim čítaním.

Pokles počtu položiek pod `min_coverage_percent` teraz vytvorí upozornenie, nezablokuje prijatie platných údajov. Základ porovnania sa pri takom poklese nezníži. Rozbitý XML, nedokončený download, zakázaná štruktúra, prázdny/prekročený zdroj alebo zmena konfigurácie počas načítania zostávajú dôvodom odmietnutia celého behu. Ak nie je použiteľná ani jedna položka, beh sa označí ako neúspešný, uloží podrobnosti a nezmení posledný úspech. Ďalší plánovaný termín sa posunie aj po zlyhaní, bez okamžitej slučky opakovaní.

Súhrn je v existujúcom `SupplierFeedRun.error_details.availability_report`. Preskočené riadky sú terminálne auditné záznamy `SupplierFeedItemRaw`, nikdy front pre katalógový import. UI vracia iba ohraničené polia kódu/množstva/dôvodu, nie URL zdroja či prihlasovanie. Staršie behy bez súhrnu nevymýšľajú historické počty. Nová migrácia nie je potrebná.

Worker sa spúšťa v životnom cykle API pri `USE_POSTGRES`. Zapnutý zdroj s uplynutým `next_run_at` prejde rovnakým parserom a prijatím ako ručný beh. Nové behy ukladajú `trigger: scheduled|manual`. Databázový test vykonáva dva automatické cykly Northfinder s chybným aj platným riadkom, overí posun termínu, nulové opakovanie pred termínom a aktualizáciu bežnej existujúcej produktovej karty. Nevytvára fyzický sklad ani nevolá Upgates.

Produkčné dôkazy po nasadení možno prečítať bez zápisov a bez sťahovania feedu:

```sh
docker compose exec -T api python -m inventory_hub.supplier_availability_diagnostics northfinder
```

Príkaz používa SQL transakciu iba na čítanie. Zobrazí nastavenie, posledné tri behy a samostatné podmienky prenosu do BIKETREK/xTrek. Úspešné opakované `scheduled` behy dokazujú dodávateľ → Hub. Podmienky e-shopu sú len kontrolou konfigurácie, nie dôkazom odoslania každého produktu: každý produkt potrebuje správnu väzbu, potvrdený vlastný sklad a platný východiskový stav delta prenosu. Nasadenie tejto opravy nemení `STOCK_SYNC_WRITE_ENABLED`, skladovú autoritu ani automatické objednávky. Bez aktuálnych produkčných dôkazov nemožno tvrdiť overený prenos Hub → e-shopy.


## Cyklo Žitný

Natívny parser `cyklo-zitny` načítava dostupnosti z kompletného zákazníckeho exportu verzie 3. Identita je `code`, množstvo `store_count`. Skrátený export má iba interné `id` a `delivery_date`; nemožno ho pripojiť ako zoznam dodávateľských SKU ani z neho vyrábať počty. Pre `stock` nastavte rovnaký kompletný URL ako pre katalóg. Skladový parser nezávisí od cien a názvov. Platné nuly sa prijímajú, chybné riadky majú bežnú diagnostiku a expiráciu; neprítomnosť položky nevytvára nulu. Konfigurácia ani automatika sa nezapínajú samotným nasadením parsera. Postup a cenové základy sú v [dodávateľskom katalógu](supplier-catalog.md#cyklo-zitny-customer-discount-export).

## Silvini: skladový zdroj zatiaľ neoverený

Katalóg používa samostatný natívny parser `silvini`. Nuly v zalistovacom feede sa nepreberajú ako dodávateľská dostupnosť. Poskytnutý update endpoint 16. 10. 2026 vracal iba `INFO` s požiadavkou obrátiť sa na obchodného zástupcu. Automatika zostáva nedostupná, kým nie sú sprístupnené skutočné aktualizačné dáta a overená ich štruktúra. Odpoveď `INFO` ani prázdny feed nie sú úspešným načítaním a nesmú meniť posledné prijaté pozorovania. [Katalóg a nastavenie cien](supplier-catalog.md#silvini-listing-update-feed-and-price-basis-pending-verification).

## Bike Brothers

Parser `bike-brothers` používa samostatne nakonfigurovaný úplný API export. Pre `stock` možno použiť rovnaký export ako pre katalóg. Identita predajnej položky je presný text `kod`, množstvo je `stav_zasob`. Riadky, na ktoré odkazuje `mastergroup`, sú rodičia: ich agregované zásoby sa vylúčia a nesčítajú so zásobou variantov. Ceny, názvy a jazyk neovplyvňujú prijatie platného skladového riadka. `dostupnost_dny` nenahrádza množstvo a chýbajúce SKU ani množstvo nevytvára nulu. Neplatné riadky majú spoločnú diagnostiku čiastočného prijatia. Nejednoznačná štruktúra rodičov, duplicitné interné ID a cykly odmietnu celý zdroj. Konfigurácia a plánovanie sa zapínajú samostatne v Hube; táto zmena neaktivuje prenos zásob do e-shopov. [Katalóg, identita a jazyk](supplier-catalog.md#bike-brothers).

## Scoped supplier-to-shop labels

[Zookee](zookee.md) describes the optional supplier/brand/shop `availability_publication` configuration. It uses the supplier worker and the existing durable editor publisher for labels and the explicit missing-item visibility policy. Known own stock takes priority. Unknown or stale evidence uses the configured `unknown` label (normally **overíme**) during a healthy feed schedule. The configured scope and result totals appear on the availability settings screen.

Optional `existing_card_matching` broadens only the explicitly requested manual supplier-link repair to same-brand listed products in one configured shop, using exact cached supplier codes/native leaf identity or unique verified barcodes. Automatic feed refresh keeps its prior narrow identity discovery. See the detailed matching, configuration and rollback rules in the supplier document.

## Daily refresh and delivery of changed labels (28 October 2026)

Automatic feed downloads now run at most once per 24-hour scheduled interval. New
settings default to `interval_seconds=86400`, `freshness_seconds=172800` and remain
disabled. Migration **034** slows existing enabled non-Sloger intervals shorter
than a day to a day, increases their future observation TTL to at least two days,
and updates the matching `supplier_feeds.fetch_interval_min` registry. Disabled
sources retain their settings; weekly sources remain weekly. The manual-only
Sloger rule is unchanged. An explicit manual refresh may still run sooner.

Existing observation expiry is never extended by the migration or by saving a
longer TTL. Expired data becomes fresh only after another successful read. A
failed daily download retains the old observation until its original expiry.
Saving enabled legacy short intervals normalizes them to a day and the same
minimum two-day TTL. Credentials, source URLs, parsers, publication policies and
availability texts stay in their existing filesystem configuration; the scheduler
and delivery results are in PostgreSQL.

`supplier_availability_deliveries` stores one desired semantic context and the
last confirmed context/label **per Hub card and target shop**. A new feed run ID,
timestamp or changed supplier quantity with the same effective availability does
not trigger an Upgates read or write. The context contains effective availability,
exact supplier/target identity, label policy and connection fingerprint. A changed
mapping, policy, or locally refreshed own-stock/availability snapshot causes a new
check. There is no automatic full-catalogue Upgates read for each daily feed.

Multiple eligible supplier policies for one card/shop use the same fresh-source
preference as the product projection: confirmed available first, then confirmed
unavailable, then unknown; primary source, configured priority and source ID break
ties. Exactly one source wins and the winner is checked again before sending.
Competing unchanged suppliers cannot repeatedly overwrite each other's labels.

Expiry is itself a semantic change during healthy collection. A failed collection
holds supplier-driven publication until a successful run or an operator decision.
Subsequent checks make no upstream calls until the effective state changes. Supplier publication preserves
an existing **SKLADOM** label even when its imported quantity is zero/unconfirmed,
as well as positive exact shop quantities. Retiring that pre-inventory promise
belongs to the separately activated central-stock workflow. This publisher never
sends quantities, prices or product content.

The existing `ProductEditorPublication` record remains the audit and uncertain-write
fence. A successful readback or already-matching exact remote label advances the
confirmation. A failed request keeps the previous confirmation and the pending
desired value. Safe pre-write network/rate-limit or changed-preview failures retry
no earlier than one day later; permanent identity/shape failures require corrected
inputs or an explicit recheck. A crash before the send claim leaves a five-minute
safe preview retry. Sending/uncertain intents are never repeated automatically,
even if another feed arrives, another target succeeds, or a recheck is requested.
Explicit settlement through the existing publication recovery is adopted locally.

Availability-only reads validate one complete filtered page and then validate
each exact product/variant separately. A missing target or an invalid quantity,
identity or availability rejects that target without rejecting valid siblings.
Page metadata, duplicate/extra codes and incoherent identities still fail safely;
a truncated page is never accepted. The unrelated `can_add_to_basket_yn` field is
not required by this label-only workflow. No failed batch fans out into individual
GETs, and the stock synchronization reader keeps its stricter stock/ordering
contract. The [Upgates list reference](https://docs.upgates.com/api-reference/produkty-seznamy)
defines response page counts as returned items, not the number of requested codes.

The same per-target isolation applies to the last read before sending and to
readback. A target rejected before any PUT remains safe to recheck. A missing or
invalid readback after the PUT leaves that target uncertain; successful siblings
may complete, but the uncertain target is never automatically repeated.

Local target validation is isolated as well. A card with multiple sales mappings
or an explicit shared-stock mapping is still unsupported by this label publisher:
it records `rejected`, `product_publication_shared_sales`, and
`failure_stage: local_validation`, without an upstream read or PUT for that card.
Other valid cards in the same batch continue. Its delivery context includes the
ordered mapping set, so the individual mappings cannot alternate fresh failures
on each worker tick. Unchanged inputs and ordinary feed refreshes create no new
attempt; a mapping change or an explicit bounded recheck permits a new local
decision. Existing sending/uncertain intents retain their original fence. The
context for ordinary single-mapping cards is unchanged, so deploying this fix
does not queue a catalogue-wide replay. Already-due rechecks and changed contexts
remain eligible; unchanged permanent historical failures are not silently retried.

`GET /supplier-availability/{supplier}/publication/status` provides local diagnostics
for the configured supplier and target shop. Its
`outcome_scope: latest_recorded_supplier_shop` means the latest recorded outcome
per card/channel, including historical targets outside the current brand, active
product or mapping selection. It returns complete `counts` and `errors` for that
history scope, plus `items` paginated by `offset` and `limit` (1–100, default 50).
Optional `state` and exact `error` filters apply to `items` and `total`; aggregate
counts retain the complete scope. As on the overview, an unresolved intent takes
priority over a later rejection for the same card/shop. Each item exposes its
publication ID, safe error code, `retry_at`, `known_prewrite_failure` and
`recheck_eligible`; the latter means its delivery can be queued, not that the
product passes the current publication policy. New attempts also record the
failure stage. Older records may have no stage. This GET performs no upstream calls, prefix-registry writes,
publication claims or retry scheduling.

Operators can queue a bounded recheck after correcting a remote-only problem via
`POST /supplier-availability/{supplier}/publication/recheck`, body
`{"expected_revision": 1, "product_ids": [123]}` (1–100 distinct positive Hub IDs).
It checks the supplier revision and configured target, queues local work only, and
returns a `queued` count. It cannot release an uncertain intent. Ordinary feed
refreshes do not silently reset permanent publication failures. For recovery from
old batch failures, first inspect the diagnostic endpoint and select only the
intended `rejected`, `recheck_eligible` IDs, checking their current brand, active
source and exact native mapping. The recheck starts a fresh validated
attempt; it does not replay or erase an earlier publication.

Migration 034 is replay-safe and leaves all stock authority flags, stock movements
and historical publications untouched. Rollback is a compatible forward fix or
disabling the affected publication policy; keep delivery/audit tables. Reverting
to old publication code would restore run-ID-driven repeated checks. Tests cover
unchanged fresh feeds, changed quantity/boolean, expiry, protected **SKLADOM**,
multiple sources, crash/retry/uncertain states and migration boundaries. These are
code/test claims; deployment and a live delivery pilot are reported separately.
The availability batch tests additionally cover malformed/missing leaves among
valid siblings, incomplete pages, preserved own-stock priority, isolated
pre-write/readback failures and diagnostic selection followed by an explicit
bounded recheck in PostgreSQL.

## Spoločné upozornenia

Dokončené výsledky načítaní sú zdrojom pre [Vyžaduje pozornosť](attention.md).
Pravidelná projekcia používa ID behu na deduplikáciu a dobehne aj po reštarte.
Upozornenie možno ignorovať alebo vypnúť bez vypnutia dodávateľa či logovania.
Pri Husky je pokles pokrytia upozornením; platné riadky sa prijmú, chýbajúce
a chybné riadky si zachovajú pôvodnú platnosť. Explicitný neznámy B2B stav
sa naďalej aktualizuje ako neznámy, nie ako nula.

## Northfinder – dostupnosť jednotlivých variantov

Samostatný profil pre štítky BIKETREK dá prednosť označeniu **SKLADOM**, ak v sklade určenom pravidlami objednávok zostal aspoň jeden voľný vlastný kus s potvrdenou fyzickou evidenciou. Od zásoby odpočíta rezervácie aj karanténu. Profil si pri zápise uloží, či tento štítok vytvoril. Po vyčerpaní voľných kusov ho môže nahradiť práve platným dodávateľským stavom. Kladné množstvo v e-shope alebo predchádzajúci cudzí štítok **SKLADOM** naďalej chráni. Profil neposiela množstvo.

Pri potvrdenom nulovom vlastnom sklade rozhoduje čerstvé množstvo presného dodávateľského variantu. Pre dva a viac kusov sa použije dodávateľov text pre dostupný tovar (predvolene **do 5 dní**), pre jeden kus text na overenie (predvolene **overíme**). Presná nula navrhne vyradenie samostatného produktu alebo vypnutie objednávania konkrétneho variantu. Zmena štítku medzi jedným a dvoma kusmi má vlastné overenie pred odoslaním. Dva, tri či viac kusov pri rovnakom stave nevyvolajú ďalší prenos. Neskorší potvrdený kladný počet umožní obnoviť príznak, ktorý predtým vypol Hub. Chýbajúce číslo, staré pozorovanie ani samotné slovné „dostupné“ nepreukazujú počet kusov. Pri chýbajúcej položke sa uplatnia uložené nastavenia pre neprítomnosť vo feede.

Aktuálny XML adaptér Northfinder číta číselnú zásobu variantu. Pre zobrazenie **Na predobjednanie** by potreboval jednoznačný stav predobjednávky zo zdroja; nula ani chýbajúci variant taký stav nedokazujú. Dodávateľské kusy nevstupujú do vlastného množstva. Odosielanie do každého kanála ďalej podlieha jeho nastaveniam a potvrdeným väzbám.

The reviewed publication profile exposes `allow_unmanaged_stock` in its preview and status. Only the exact Northfinder / BIKETREK / NORTHFINDER profile can opt in. The default is false. A legacy PUT omitting the field preserves the stored choice. Updates require the same admin confirmation, scope and current preview token as activation. The option changes no quantity authority. Existing deliveries keep their scheduling context. Ready writes still validate the current profile before sending.

An operator can read `GET /supplier-availability/northfinder/publication/stock-evidence/{product_id}` for one mapped variant of the enabled profile. The same identity check and remote reader can be used before opting in. The response contains exact codes and verified quantity/availability values or a safe error and field-state markers where identity was established. It does not enqueue a publication.

For reviewed Northfinder rechecks, supply `expected_publication_ids` in the same order as `product_ids` to the existing recheck POST. It atomically rechecks the selected, unchanged rejected variant attempts with stock-reading errors or `supplier_availability_remote_visibility_unknown`, pending no prior retry and with no in-flight claim. A stale selection returns HTTP 409. The existing operator UI reads the latest outcomes before a new manual selection.

For unmanaged variants, both native variant views must explicitly return a null orderability flag to establish inheritance from a Boolean parent flag. The diagnostic reports the raw `can_add_to_basket_yn`, the verified `parent_basket` when available, and `effective_basket`. An exact supplier zero closes an effectively open variant. The receipt records its original inheritance. On restocking, that receipt permits restoring the variant flag to null on the same native identity. Before and after the write, the Hub checks both the raw flag and its parent. A parent already disallowing orders needs no variant override. [Upgates product update and inheritance](https://docs.upgates.com/api-reference/produkty).
