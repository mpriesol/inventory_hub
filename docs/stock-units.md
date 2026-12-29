# Typ karty, skladové jednotky a nákupné balenia

Karta v `products` má vlastný typ `item_type`: `stock` je fyzický tovar,
`service` je služba. Typ neurčuje názov, kategória ani prefix SKU. Služba môže
mať identifikátory, dodávateľa a väzbu na e-shop. Po jednoznačnom rozpoznaní
sa v objednávke označí `non_stock` a nevytvorí rezerváciu, pohyb ani FIFO
vrstvu. Neznámy alebo konfliktný kód sa tým nestane službou. Ručné riadky
bez identity naďalej zostávajú mimo skladu podľa existujúcich pravidiel.

`stock_unit` je základná jednotka fyzickej zásoby:

| Hodnota | Význam | Povolené množstvo |
| --- | --- | --- |
| `pcs` | Jeden kus | Celé číslo |
| `pair` | Jeden kompletný predajný pár | Celé číslo |
| `pack` | Jedno kompletné predajné balenie | Celé číslo |
| `m` | Meter | Najviac tri desatinné miesta |

Pár rukavíc predávaný ako jeden pár preto nemusí mať skladový prepočet na
dve rukavice. Balenie evidované a predávané ako celok je jedna skladová
jednotka. Definícia sa nastavuje pri založení karty alebo v detaile produktu.
Po skladovom pohybe, rezervácii, potvrdení evidencie alebo nenulovom zostatku
sa typ a jednotka uzamknú. Zmena jednotky nie je premenovanie starej zásoby.
API aj databázové ochrany odmietnu pokus spätne zmeniť jej význam.

## Nákup v inej jednotke

Príjemka uchováva fakturované množstvo a pôvodnú jednotkovú cenu. Na
konkrétnom priradenom riadku možno nastaviť nákupnú jednotku a výslovný
faktor **nákupná jednotka → skladová jednotka**. Príklad: dva nákupné balíky
po desať kusov, cena 50 EUR za balík, znamenajú príjem 20 kusov a náklad
5 EUR za kus. Faktúrový riadok zostane 2 × 50 EUR.

`POST /suppliers/{supplier_code}/receiving/sessions/{session_id}/lines/{line_index}/unit`
prijíma `purchase_unit` (`pcs`, `pair`, `pack`, `m`) a
`purchase_to_stock_factor` ako kladný desatinný reťazec s najviac tromi
desatinnými miestami. Index riadka je od nuly. Odpoveď má `success`, `line`
a `summary`, rovnako ako zmena množstva. Vyžaduje priradenú fyzickú kartu
a otvorenú príjemku. Dokončený doklad sa nemení.

Riadok ukladá aj cieľovú `conversion_stock_unit`; zmena definície karty pred
dokončením vyžaduje nové overenie prepočtu. DTO vracia `item_type`,
`stock_managed`, `purchase_unit`, `purchase_to_stock_factor`, `stock_unit`,
`stock_quantity`, `stock_unit_cost` a prípadnú `unit_conversion_error`.
Nákupná cena sa delí faktorom a zaokrúhli na existujúcu presnosť FIFO,
štyri desatinné miesta, HALF_UP. Prepočet sa odmietne, ak by zmenil centový
súčet riadka, zaokrúhlil kladný náklad na nulu alebo zaokrúhlil množstvo.
Neznáma cena zostáva neznáma; fyzický faktúrový príjem naďalej vyžaduje
známu cenu. Riadok služby môže byť uzavretý bez skladového nákladu.

Prijaté množstvo a bežný prírastok skenera zostávajú v nákupnej jednotke príjemky. Pri potvrdenom GTIN krabice platia pravidlá nižšie.
Pri faktore 10 znamená jeden prírastok jedno nákupné balenie, teda desať
skladových kusov. Pri počítaní jednotlivých kusov treba zadať zodpovedajúce
nákupné množstvo; samotný EAN nepreukazuje, či bol skenovaný kus alebo balík.
Náhľad ukazuje výsledné skladové množstvo pred dokončením.

Faktor sa nikdy neodvodzuje zo starého `product_supply_sources.pack_size`,
názvu produktu ani PDF jednotky. Predvolený faktor 1 znamená rovnakú
nákupnú a skladovú jednotku. Parsery zachovávajú pôvodné fakturované údaje;
obsluha nastaví rozdielnu nákupnú jednotku pred zaúčtovaním. Opakované
dokončenie vracia pôvodný výsledok a nevytvorí druhý prepočítaný príjem.

## Dodávateľské balenia

V detaile dodávateľa na záložke **Balenia** zadajte GTIN krabice alebo presný katalógový kód balenia z B2B, overený EAN kusu a počet kusov. Skontrolujte zobrazené SKU a variant, potom samostatne potvrďte uloženie. Zoznam prepočíta zadaný počet krabíc na kusy. Nesprávnu väzbu vypnite a overte novú. Vypnutie zachová históriu.

- Jeden dodávateľ môže mať viac balení tej istej karty. Aktívny GTIN alebo kód označuje u daného dodávateľa práve jedno balenie. Karta musí byť aktívny tovar meraný v kusoch. Čiarový kód kusu používa existujúce overenie EAN/UPC, krabica podporuje aj GTIN-14. Kolízie a nezhody zostávajú na kontrolu.
- Kód B2B umožňuje vyhľadať balenie aj bez čiarového kódu. Sám nespúšťa násobenie. GTIN krabice ani dodávateľský kód balenia sa pri príjme nepridajú medzi identifikátory kusu. Suma a riadky pôvodného dokladu sa nemenia.
- Na príjemke jednej faktúry upravte riadok s kódom balenia a potvrďte fakturovanú jednotku podľa dokladu. Pri 20 ks po 5 EUR zvoľte ks × 1. Pri 2 krabiciach po 50 EUR zvoľte balenie × 10. Dva skeny GTIN krabice po 10 kusov dajú v oboch prípadoch 20 ks po 5 EUR. Ak má doklad bežný kusový EAN, krabicu možno skenovať priamo na riadok vedený v kusoch.
- Zopakovaný sken s rovnakým UUID vráti pôvodný výsledok. Na riadku účtovanom po baleniach kusový sken nenahrádza krabicu. Pri viacerých cenách rovnakého produktu vyberte riadok. Zmiešaný príjem nemá pred výberom dokladu jednoznačného dodávateľa. Registrované krabice skenujte cez príjem konkrétnej faktúry.
- Uloženie balenia neprepočítava staré doklady, nákupné ceny v katalógu, dostupnosť vo feede ani údaje e-shopov. Zásoba a FIFO vznikajú až pri potvrdení príjmu. Kým GTIN fyzicky neoveríte, nezamieňajte zaň pomocný kód z ISDOC.

Rozhranie pod `/suppliers/{supplier_code}/purchase-packs` podporuje GET zoznamu a POST náhľadu s poľami `box_gtin`, `box_code`, `piece_gtin`, `pieces`. Po kontrole pošlite rovnaké údaje s `confirmed_product_id` z náhľadu. POST na `/{id}/disable` vypne konkrétnu väzbu. Správa vyžaduje administrátora, čítanie operátora. Tabuľka `supplier_packs` v migrácii 085 zaznamenáva autora a čas uloženia aj vypnutia. JSON nastavenia dodávateľa sa nemenia.

## Podporované skladové operácie

Počiatočný stav, príjem, FIFO a fyzický prepočet podporujú všetky uvedené
skladové jednotky. CSV počiatočného stavu používa `ks` pre `pcs`, ďalej
`pair`, `pack` a `m`; jednotka musí súhlasiť s kartou. Zmiešaný súhrn má
`unit: mixed`, `summary.quantity: null` a samostatné `quantity_by_unit`.
Množstvá rôznych jednotiek sa nesčítajú do spoločného počtu kusov.

Aktuálny objednávkový a publikačný kontrakt Upgates naďalej používa celé
predajné jednotky s API jednotkou `ks`. Pre karty `pcs`, `pair`, `pack`
znamená jedna objednaná jednotka jeden konkrétny predajný kus/pár/balenie.
Iné vstupné jednotky sa neprekladajú odhadom. Karty `m` sa na skladové
objednávkové spracovanie a publikovanie množstva do e-shopu výslovne
odmietnu, aj keď je ich aktuálne množstvo celé. Vratky viazané na predajný
výdaj zostávajú v pôvodnom kontrakte celých predajných jednotiek.

## Migrácia a overenie

Migrácia 031 pridáva typ/jednotku karty a údaje prepočtu na príjemkový
riadok. Existujúce karty dostanú `stock`/`pcs`, riadky faktor 1. Žiadne
historické množstvo ani cena sa neprepočíta. Rozšíria sa iba známe kontroly
jednotiek počiatočného stavu. Databázové triggery blokujú fyzické pohyby,
zostatky a rezervácie služieb a zmenu použitej skladovej definície.

Regresie pokrývajú presnosť prepočtu, pôvodné faktúrové hodnoty, opakované
zaúčtovanie, služby s natívnou e-shopovou identitou, konfliktné kódy,
zmenu cieľovej jednotky a desatinný počiatočný stav. Lokálne prešli čisté
testy; databázové scenáre vyžadujú izolovanú PostgreSQL databázu v CI.
Tento text neznamená aktiváciu skladovej autority ani vykonaný živý príjem.
