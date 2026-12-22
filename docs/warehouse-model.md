# Jednoduchý dátový model skladu

Rozhodnutie vlastníka z 22. 10. 2026: zachovať potrebné skladové funkcie, používať
interné databázové väzby a odstrániť konkurenčné zdroje rovnakého údaja.
Po kontrole možných kolízií vlastník výslovne ponechal automatické značkové
prefixy pri nových SKU, aby obsluha nemusela riešiť ich jedinečnosť. Tento dokument opisuje kontrakt implementácie v tejto zmene;
úspešné nasadenie a stav konkrétnych živých údajov sa overujú samostatne.

## Identita a prepojenia

```mermaid
erDiagram
    PRODUCTS ||--o{ PRODUCT_IDENTIFIERS : identifikatory
    PRODUCTS ||--o{ PRODUCT_SUPPLY_SOURCES : nakup
    SUPPLIER_PRODUCTS ||--o| PRODUCT_SUPPLY_SOURCES : vlastnik
    SUPPLIERS ||--o{ SUPPLIER_PRODUCTS : ponuky
    PRODUCTS ||--o{ SHOP_PRODUCTS : predaj
    SHOPS ||--o{ SHOP_PRODUCTS : kanal
```

| Tabuľka / pole | Význam a pravidlo |
| --- | --- |
| `products.id` | Nemenné interné ID konkrétnej predajnej alebo servisnej položky. Referencia pre sklad, doklady a väzby. |
| `products.sku` | Jednoznačný kód pre obsluhu; existujúce kódy zostávajú. Nové SKU automaticky skladá Hub zo značkového prefixu a presného kódu konkrétneho výrobku/variantu prideleného výrobcom, nie dodávateľom. |
| `products.item_type` | `stock` alebo `service`. Služba môže mať kód aj e-shopovú väzbu, ale nevytvára fyzickú zásobu. |
| `products.stock_unit` | `pcs`, `pair`, `pack`, `m`. Pár/balenie je jedna kompletná predajná jednotka. |
| `product_identifiers` | `product_id`, typ, presná hodnota a pri dodávateľskom kóde aj `supplier_id`. Úvodné nuly a význam identifikátora zostávajú zachované. |
| `supplier_products.id` | Interné ID konkrétnej dodávateľskej ponuky. Kód ponuky je jednoznačný až spolu s dodávateľom. |
| `product_supply_sources` | Výslovná väzba `product_id` → `supplier_product_id`; jedna ponuka má jedného vlastníka. Produkt môže mať viac dodávateľov a najviac jeden primárny zdroj. |
| `shop_products` | Bežne jeden riadok pre dvojicu `shop_id`, `product_id`. Výslovne overená [skupina predajných násobkov](shared-stock-sales.md) môže mať viac väzieb s faktorom na jednu kusovú kartu; každá natívna predajná položka má jediného vlastníka. |
| `shop_product_content` | Obnoviteľný obsah načítaný z e-shopu. Neurčuje vlastníctvo produktu ani fyzické množstvo. |

Čiarový kód, MPN, dodávateľský kód a SKU nie sú zameniteľné. Podľa spresnenia
z 23. 10. sa nové fyzické SKU skladá z dvojpísmenovej predpony výrobcu a
potvrdeného kódu konkrétneho výrobku u výrobcu. Dodávateľský kód ani GTIN
ho nenahrádzajú. Existujúca karta a overený import produktu už existujúceho
v e-shope zachovávajú pôvodné SKU aj bez nového výrobného kódu. Dva rozporné dôkazy identity sa nesmú vyriešiť
automatickým spojením kariet. Zhodný text kódu u dvoch dodávateľov sám osebe
neznamená rovnaký výrobok. Značkové prefixy rozlišujú rovnaké kódy rôznych
značiek; nenahrádzajú kontrolu identity a kolízie v cieľovom e-shope. Obsluha
nemusí vymýšľať suffixy ani nový číselný rad.

### Natívne ID v e-shope

| Druh položky | `external_product_id` | `external_variant_id` | `external_code` | `parent_code` |
| --- | --- | --- | --- | --- |
| Samostatný produkt | Natívne ID produktu | `NULL` | Predajný kód produktu | `NULL` |
| Variant | Natívne ID rodiča | Natívne ID variantu | Predajný kód variantu | Kód rodiča |

Číselne rovnaké ID produktu a variantu môžu existovať v odlišných natívnych
priestoroch. Jedno konkrétne natívne ID daného typu však nesmie v rovnakom
obchode vlastniť viac Hub kariet. Kód e-shopu sa môže líšiť od `products.sku`;
prenos používa overenú väzbu, nie domyslenú rovnosť kódov.

V BIKETREK sa nepodporuje súčasné zastúpenie jednej položky samostatným
produktom aj pokladňovým variantom. Konflikt sa vyrieši ponechaním samostatného
produktu a odstránením duplicitného variantu v e-shope. Migrácia samotná živé
produkty neodstraňuje. Neúplné alebo rozporné väzby vyžadujú overenie.

Migrácia 030 pri duplicitných starých nárokoch na rovnaké natívne ID ponechá
všetky riadky a pôvodné identifikátory ako dôkaz. Normalizované ID všetkých
konfliktných vlastníkov zostanú `NULL`; žiadna karta sa nevyberie automaticky.
Unikátne indexy chránia následné overené prepojenie. Bez úplných natívnych ID
sa zastaví publikovanie zásob, cien a produktových úprav aj automatické
viazanie natívneho skladového účinku objednávky. Existujúci postup náhľadu a
potvrdenia prepojenia môže po čerstvom overení doplniť chýbajúce ID do rovnakej
väzby. Konflikt viacerých kariet s rovnakým predajným kódom vyžaduje explicitné
vyriešenie, nie odhad vlastníka.

## Množstvá a nákupné ceny

```mermaid
erDiagram
    PRODUCTS ||--o{ STOCK_BALANCES : mnozstvo
    PRODUCTS ||--o{ STOCK_MOVEMENTS : historia
    STOCK_MOVEMENTS |o--o{ FIFO_LAYERS : prijem
    STOCK_MOVEMENTS ||--o{ FIFO_ALLOCATIONS : vydaj
    FIFO_LAYERS ||--o{ FIFO_ALLOCATIONS : naklady
    SHOP_ORDER_ITEMS ||--o| RESERVATIONS : rezervacia
    PRODUCTS ||--o{ RESERVATIONS : polozka
```

Diagram zobrazuje vybrané cudzie kľúče. Príjemkový doklad je pri pohybe
evidovaný cez `reference_type`, `reference_id` a `reference_source`; nejde
o priamy cudzí kľúč na `receiving_lines`. Vrstvy pri staršom FIFO prechode
môžu mať `cutover_id` namiesto `receipt_movement_id`.

| Údaj | Autoritatívny zdroj |
| --- | --- |
| Potvrdenie, že evidujeme vlastný sklad | `stock_tracking` pre produkt/sklad |
| Aktuálne vlastné množstvo | `stock_balances`, odvodené a menené skladovými operáciami |
| História príjmov, výdajov, opráv | Nemenné `stock_movements` |
| Rezervácie | `reservations` a príslušná objednávková položka |
| Obstarávací náklad | FIFO vrstvy a pôvodné alokácie výdaja; neznáma cena zostáva `NULL` |
| Dodávateľská ponuka | `supplier_products`, cez `product_supply_sources` |
| Čerstvá dodávateľská dostupnosť | `supplier_availability_observations` s časom platnosti |
| Pôvod vytvorenia karty | `created_from_source`, `source_supplier_product_id`; informácia o pôvode, nie náhradná aktívna väzba |

Nákupný prepočet sa zadáva pri príjemke cez `purchase_unit` a
`purchase_to_stock_factor`. Napríklad 2 balenia po 10 kusov za 30 EUR/balenie
vytvoria príjem 20 kusov s nákladom 3 EUR/kus. Pôvodné faktúrové množstvo a cena
zostanú na príjemke. Staré `pack_size` samo nespúšťa prepočet. Opakovanie tej
istej finalizácie nevytvorí druhý príjem.

Typ a základná jednotka karty sa po vzniku fyzickej histórie alebo rezervácií
nedajú meniť tak, aby sa spätne preinterpretovali množstvá. Služba sa identifikuje
ako konkrétna karta a v objednávke/príjme sa spracuje bez fyzických pohybov.
Chybný alebo nenájdený kód fyzického tovaru sa nesmie preznačiť na službu.

Metre umožňujú desatinné množstvá v podporovaných lokálnych skladových
operáciách. E-shopové objednávkové a publikačné cesty, ktoré vyžadujú celé
predajné jednotky, musia nepodporovanú jednotku výslovne odmietnuť; nikdy ju
nezaokrúhľujú na kusy. Nasadenie automaticky nerozširuje schopnosti konektora.

## Migrácia a údržba

- `030_shop_identity.sql`: normalizované ID, jednoznačné natívne vlastníctvo,
  jednorazový prenos iba overiteľných pôvodných údajov.
- `031_item_units.sql`: typ karty, základná jednotka, výslovný nákupný faktor
  a ochrana pred fyzickými pohybmi služby či zmenou jednotky s históriou.
- `032_supplier_authority.sql`: jednoznačné dodávateľské vlastníctvo a
  jednorazové doplnenie preukázateľných relačných väzieb.

Pôvodné stĺpce sa deštruktívne nemažú a staré pohyby sa neprepočítavajú.
Aktívny kód používa jednotný nový kontrakt. Uložené výsledky operácií,
prerušených odoslaní, doklady a FIFO alokácie zostávajú potrebnou evidenciou;
nie sú náhradným zdrojom aktuálnej produktovej identity.

Zmena neaktivuje skladovú autoritu, automatické objednávkové spracovanie ani
zápisy do e-shopov. Po zápisoch v novom modeli sa prípadná chyba opravuje
kompatibilným ďalším nasadením; návrat k starým zapisovačom, ktoré ignorujú
jednotky alebo nové ID, nie je bezpečná obnova.

Súvisiace kontrakty: [SKU](sku-policy.md), [e-shopové väzby](product-links.md),
[dodávateľské väzby](supplier-card-links.md), [príjem](receiving-identity.md),
[FIFO](fifo.md), [editor](product-editor.md) [jednotky](stock-units.md) a [spustenie skladu](stock-start-plan.md).

## Warehouse dictionary

`/settings/stock#warehouses` and `GET/POST /api/settings/catalogs/warehouses` manage
existing `warehouses` records. Codes remain stable; name, address, active/default
status are editable with an expected update timestamp and request UUID. Select
another active default before removing the current default. Removal is reversible
deactivation, retaining identities and every ledger/reference. A warehouse with
nonzero balances/reservations/quarantine, active shop assignments or open receipts
cannot be disabled. No shop assignment, authority, stock balance or receiving
movement is created when adding a warehouse. The active default is used by receipt
and stock selectors. Settings recovery: `GET /settings/catalogs/requests/{uuid}`.

### Jednorazová diagnostika rodičov variantov

V prostredí API s aktuálnym kódom spustite `python -m inventory_hub.variant_parent_audit > variants.csv 2> variants.log`. Pri úspechu je posledný riadok logu súhrn JSON. Výstupy obsahujú interné identifikátory a patria mimo Git. Predvolený režim číta PostgreSQL v transakcii REPEATABLE READ, READ ONLY a lokálne snímky readiness. Nespúšťa synchronizáciu a bez výslovnej voľby opravy alebo návratu nezapisuje.

- `cards` zahŕňa aktívne fyzické karty bez vyradených aliasov. `groups` zahŕňa všetky evidované skupiny. CSV obsahuje karty so skupinou alebo indíciou variantu. `orphans` zahŕňa aj prípady na kontrolu.
- `keep` označuje existujúcu väzbu. `attach` navrhuje ID rodiča cez priamo doloženého súrodenca. `create` uvádza dvojicu zdroj a rodič ako návrh, ktorý treba pred zápisom preveriť aj voči starším a prázdnym skupinám. `new_groups` počíta rôzne návrhy. `review` a `conflict` sa vynechávajú. Dôvody sa počítajú po kartách. Rozpis podľa aktívnych dodávateľských väzieb a značiek nemožno sčítať.
- `observations` uvádza dostupné snímky obchodov a pri aktívnych produktových feedoch parser, čas, stav, počet indexovaných a hlásených položiek. Skontrolujte dátumy. Neprítomná snímka alebo už odstránená informácia o jedinom variante môže spôsobiť podhodnotenie. Zmiešaný katalóg XML/B2B sa vyhodnotí raz podľa zdrojového feedu. Chýbajúce zdroje nevylučujú návrhy z iných zdrojov.
- Rozdielne členenie alebo nepriame reťazenie väzieb je dôvod na kontrolu. Diagnostika neurčuje viditeľnosť na webe ani úplnosť pokrytia katalógov.

Stĺpec `reasons` platí pre celý prepojený celok. Stĺpec `direct_issues` obsahuje lokálne zistenia ku karte a zdroju. Jedna pokladňová skupina môže ovplyvniť veľa kariet. Ani kolízia značiek neoprávňuje rušiť pôvodné väzby. Pozri [pokladňový produkt xTrek](central-stock.md).

### Kontrolovaná oprava Lasting

1. V API spustite `python -m inventory_hub.variant_parent_audit --lasting > lasting.csv 2> lasting.log`. Ide o čítanie. Posledný riadok logu obsahuje počet skupín a kariet, odtlačok plánu, pozorovania zdrojov a kontext existujúcich skupín. Overte dátumy a úplnosť snímok. Zmiešané skupiny a skupiny bez aktívnych kariet treba skontrolovať osobitne. Hodnoty `skipped` počítajú rodiny.
2. Vybrané rodiny musia mať aspoň dve karty, iba jeden zdroj rodičovstva, overené pôvodné XML, úplné väzby, zhodné SKU výrobcu a GTIN, spoločný názov a voľný rodičovský kód podľa importu. Existujúce väzby na obchod a ďalšie ponuky kartu z pilotnej opravy vylúčia. Podmienka dvoch kariet sa týka iba tejto dávky. Nemení význam explicitného samostatne doloženého variantu.
3. Až po odsúhlasení konkrétneho náhľadu a overení zálohy možno použiť `--apply-lasting SHA256` s celým odtlačkom. Príkaz prepočíta plán pod zámkom identity. Iný plán, prázdna dávka alebo konflikt znamenajú zastavenie bez čiastočnej opravy. V jednej transakcii založí skupiny a nastaví iba prázdne group_id. Databázový trigger aktualizuje updated_at. V sync_log ostane pôvodný plán, vytvorené ID a odtlačok. Uchovajte číslo log_id a odtlačok. Po zápise zopakujte náhľad.
4. Výslovne schválený návrat cez `--undo-lasting LOG_ID SHA256` kontroluje členstvo aj čas poslednej úpravy. Pri neskoršej úprave skupiny alebo karty sa zastaví. Na krátky čas potrebuje výlučný prístup voči iným zápisom do products a product_groups. Ak ho ihneď nezíska, skončí. Vráti väzby do NULL, odstráni len skupiny tejto dávky a označí záznam ako reverted. Návrat neobnovuje pôvodné updated_at.

Nespúšťajte zápis počas importu alebo publikovania. Súborové snímky obchodov nemajú transakčnú väzbu na PostgreSQL. Operácia nemení e-shopy, uložené riadky inventúr ani fyzickú evidenciu. Nevytvára novú schému.

### Simulácia pokladňového produktu BIKETREK

Voľba `--pos-preview HUB_GROUP BIKETREK_PARENT` prijíma číselné ID internej skupiny s kódom xTrek a natívne ID rodiča v BIKETREK. Vyžaduje spoločnú kartu a funguje len na čítanie. Nezapočítava tieto dve väzby ako dôkaz rodiny a ponechá ich v stĺpci `pos_links`. Rovnaké číslo v xTrek Upgates nemá výnimku. Pôvodný `group_id` ostáva v CSV. `pos_only` znamená chýbajúci ďalší dôkaz o rodine. Samostatnosť takýchto kariet treba ešte preveriť. Konflikt identity zostáva prekážkou. Návrhy zahŕňajú aj hypotetické preradenie členov zbernej skupiny. Simulácia nič nezapisuje, neoveruje funkčnosť skenovania a nemení spracovanie predaja ani ponuku obchodov.

### Kontrola zhody xTrek Atomer a xTrek Upgates

Režim `--xtrek-preview HUB_GROUP BIKETREK_PARENT` číta snímky v rovnakej simulácii ako `--pos-preview`. Vyberá návrhy nových rodín s aspoň dvoma kartami, známou značkou a rovnakými rodičmi v rámci každého zdroja na všetkých kartách. Pokladňové väzby aj existujúce interné skupiny vylúči. Zahrnie iba prípady doložené oboma zdrojmi xTrek a porovná aj nepriradené položky daných rodín v snímkach. Každá karta musí byť zastúpená práve raz v oboch rodinách. Kontroluje uloženú natívnu väzbu Upgates, zhodný overený GTIN v Hube a oboch snímkach xTrek, kód a slovenský názov rodiča Upgates aj kolízie kódov.

CSV obsahuje návrhy a vynechané rodiny z tohto užšieho výberu. Prvý stĺpec obsahuje dvojicu natívne ID Upgates a rodičovský kód Atomeru. V JSON súhrne je `pos_status` rozpis podľa výsledku párovania karty, príznaku problému pri čítaní podkladu BIKETREK a počtu externých položiek. Problém môže pochádzať z celej pokladňovej rodiny. Pred rozhodnutím skontrolujte aj dátumy zdrojov. Tento režim nedokáže zapísať ani publikovať zmeny.

Pre každú kartu vyžaduje kontrola jeden platný GTIN na položke v oboch obchodoch. Používa existujúcu kontrolu súčtu a normalizáciu EAN-8, UPC-A a EAN-13. Rovnaký GTIN musí patriť jedinej kanonickej karte a v každej načítanej snímke jednej predajnej položke vrátane kontroly samostatných položiek. Karta môže mať aj ďalšie overené kódy. Starý kód Atomeru sa môže líšiť od SKU Hubu a kódu Upgates. Ak kód ukazuje na inú kartu, konflikt zostane zablokovaný. GTIN identifikuje variant. Rodiča dokladá členstvo v oboch externých rodinách.

Stĺpec `gtin_matches` uvádza pre každú kartu v poradí ID karty, SKU Hubu, kód Atomeru, kód Upgates a porovnávací GTIN s nulami zľava. V logu je `different_codes` počet prijatých kariet s rozdielnymi kódmi. `rejected_leaves` počíta zistenia zo všetkých variantov príslušnej snímky. `skipped` počíta vynechané rodiny v užšom výbere. Starší odtlačok bez tejto kontroly nemožno použiť.

Po výslovnom schválení nového náhľadu a kontrole zálohy slúži na zápis `--apply-xtrek HUB_GROUP BIKETREK_PARENT SHA256`. Oba identifikátory pokladne aj odtlačok musia zodpovedať kontrolovanému výberu. Rovnako ako pri Lasting sa plán vytvorí znova pod zámkom identity. Kód a slovenský názov skupiny vychádzajú z xTrek Upgates, značka z karty. Uložte výsledok s log_id. Prípadný samostatne schválený návrat cez `--undo-xtrek LOG_ID SHA256` má rovnaké kontroly neskorších úprav a obmedzenia ako pri Lasting. Nepoužívajte počas iného importu alebo publikovania. Všetky zmeny ostávajú v Hube.
